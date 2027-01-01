# Architecture

This page covers high level design choices including: invariants a change
must keep, rules that span modules, and constraints Celery and redis-py
impose. User-facing behaviour can be found in [Configuration](config.md),
and [Creating Tasks](tasks.md).

At its core RedBeat uses a Sorted Set to store the schedule as a priority
queue. Task details are stored within a hash key mapping to the task
definition and metadata.

## Invariants

- **Keys.** The double colon in `redbeat::schedule`, `redbeat::statics` and
  `redbeat::lock` is stored data in every deployment. Do not "fix" it. Key
  format: [`redbeat_key_prefix`](config.md#redbeat_key_prefix).
- **The sorted-set member is the full entry key**, not the task name, and
  the definition's `name` must match it
  ([direct insert](tasks.md#creating-tasks)): `next()` writes meta and score
  to `prefix + name`.
- **The score is an index, not the truth.** `is_due()` on the loaded hash
  decides whether an entry runs; the score only decides when beat looks at
  it. A wrong score costs reloads or delay, never a wrong decision.
- **Reserve happens before publish** (Celery's `apply_async` calls
  `reserve()` first). That gives at-most-once delivery per period while one
  beat ticks. A publish failure is logged and leaves the entry advanced and
  counted. Publishing first would make it at-least-once: a crash between
  publish and reserve sends the entry again.
- **`definition` and `meta` are separate hash fields** so that editing an
  entry and running it never overwrite each other: `save()` creates `meta`
  only if absent (`HSETNX`), and only `next()` and `reschedule()` overwrite
  it.
- **Keep every write pipeline idempotent.** redis-py can re-send a
  pipeline after a connection error (see [Connections](#connections)).
- **Stored JSON is a wire format.** Other languages write these hashes.
  Field names, `__type__` tags and the decoder's required fields (`every` and
  `relative` for an interval) cannot change without a migration. Adding a
  field to `definition` or `meta` breaks older beats: they pass it to the entry
  constructor, which raises `TypeError`, and beat exits.
- **Do not add an expiry to any key but the lock.** The eviction check
  accepts `volatile-*` policies on that basis
  ([Redis requirements](config.md#redis-requirements)).
- **Only `setup_schedule` writes the statics set.** It deletes only names
  recorded there, so entries saved through the API survive restarts unless
  they share a `beat_schedule` name.
- **Config and connections are cached on the app** (`app.redbeat_conf`,
  `app.redbeat_redis`, `app.redbeat_sentinel`) and never invalidated. That
  holds for Sentinel too: the client's pool asks Sentinel for the master on
  every reconnect, which is how it follows a failover. Tests rely on assigning
  `app.redbeat_redis` directly (`tests/basecase.py`).

## Redis data model

| Key | Type | Contents |
| --- | --- | --- |
| `redbeat::schedule` | sorted set | Member: entry key. Score: when beat should next look at it, whole epoch seconds (UTC), or `-1` when the schedule has no further runs. |
| `redbeat:<name>` | hash | `definition` and `meta`, both JSON. Shapes: [Creating Tasks](tasks.md), [Metadata](tasks.md#metadata). |
| `redbeat::statics` | set | Names of entries that came from `beat_schedule` at the last startup. |
| `redbeat::lock` | string | Lock token, TTL `redbeat_lock_timeout`. |

A bad hash another program wrote fails by exception type:

- A `KeyError` anywhere in loading, including a missing hash or a decoder
  missing a required field such as an interval without `relative`, is
  treated as an evicted hash: logged at ERROR, the member is removed from
  the sorted set, and any hash stays. Only a tick that loads the member does
  this, so a `-1` member is never removed.
- Any other exception (a definition field the constructor rejects, invalid
  JSON) propagates out of `tick()`, which catches only `RuntimeError`. Celery's
  `Service.start` catches only `SystemExit` and `KeyboardInterrupt`, so beat
  exits, and exits again on every restart until the hash is fixed.

## Due time and score

Due times come from the beat host's clock (`app.now()`), never Redis
`TIME`, so clock skew between beat hosts shifts every due time on failover.

Celery's entry constructor sets `last_run_at = now`, so a fresh entry's
score is its schedule's next occurrence after now; see [Updating tasks](tasks.md#updating-tasks) for
what that does to a save over an existing entry. Writing `meta` directly
leaves the score stale ([Metadata](tasks.md#metadata)).

A disabled entry is never advanced: once its score passes, beat wakes every
5 s to reload it. An exhausted schedule's `-1` score keeps it out of every
tick.

## Time zones

Not everything is UTC. Each value has one rule:

- **Every datetime is aware.** A naive one is read as UTC, by the encoder
  and by `to_timestamp()`, as Celery's `maybe_make_aware` does.
- **The score is UTC epoch seconds**, whatever the app timezone.
- **`last_run_at` is UTC, in Redis and on the entry.** The entry's setter
  converts, whatever zone was stored or passed. Celery before 5.7.0 cannot
  take that: its `crontab` compares the value's own day and hour with now in
  the app timezone.
- **A `relative` interval gets `last_run_at` in the app timezone.** Celery
  rounds its due time in the zone of the value it is given, so a UTC value
  would run a daily one at UTC midnight instead of local midnight.
- **Add and subtract in UTC.** A `timedelta` added to a `ZoneInfo` datetime
  moves the wall clock, not elapsed time, and drops `fold`. `due_at`
  converts first.
- **A stored datetime is wall-clock fields plus `timezone`**: a zone name,
  or an offset in seconds when the tzinfo has no name. A `fold=1` datetime,
  the second pass of a repeated hour, is also written with its offset: the
  zone name alone decodes that hour 3600 s early.

## Startup

```mermaid
sequenceDiagram
    participant B as celery beat
    participant S as RedBeatScheduler
    participant R as Redis
    opt banner (not with --quiet or worker -B)
        B->>S: lazy instance, no setup_schedule()
        S->>S: when locking, lock_timeout > max_interval, else ImproperlyConfigured
        S->>R: eviction check (CONFIG GET maxmemory*)
    end
    B->>S: Service.start builds the ticking instance
    S->>R: setup_schedule(): reconcile beat_schedule, write entries
    S->>S: lock_timeout check
    S->>R: eviction check
    B->>S: beat_init signal
    S->>R: lock.acquire(), standbys block here, polling every max_interval
    loop every tick
        B->>S: tick()
    end
```

Only the banner's instance checks before anything is written. Without a
banner, a `lock_timeout` that is too small or an evicting policy under
`redbeat_key_expiry_check = 'raise'` aborts after `beat_schedule` has been
written.

When `result_expires` is set and the result backend cannot expire results
itself, Celery adds a `celery.backend_cleanup` entry through a separate call
that never records it in the statics set, so `setup_schedule` never removes
it; only `clear_schedule()` or a manual delete does.

## Tick

RedBeat replaces Celery's `tick()` and `schedule` wholesale: Celery's heap
is unused and `Scheduler.sync()` is the inherited no-op. Every tick re-reads
Redis, so the sorted set, not process memory, is the schedule.

```mermaid
sequenceDiagram
    participant B as Celery Service.start
    participant S as RedBeatScheduler
    participant R as Redis
    participant Q as broker
    B->>S: tick()
    opt lock enabled
        S->>R: extend lock to lock_timeout
        alt LockNotOwnedError
            S-->>B: exit_code = 1, raise SystemExit
            B->>S: swallows it, finally sync() calls close()
            S->>R: release lock only if still owned
            S-->>B: close() raises SystemExit(exit_code), beat exits 1
        end
    end
    S->>R: one pipeline: members scored 0..now, plus the next within max_interval
    S->>R: load each member's hash, KeyError → ZREM
    loop each loaded entry that is_due()
        S->>R: reserve(): next() writes meta and score
        S->>Q: publish, a failure is logged and the entry stays advanced
    end
    S-->>B: min(next wait, max_interval)
    B->>B: sleep
```

Set `exit_code` for any new reason to stop; leaving it `None` keeps a
SIGTERM exit at 0.

`RedBeatScheduler.schedule` is the per-tick query, with side effects
(`ZREM` of missing hashes), not the schedule
([Listing Tasks](tasks.md#listing-tasks)).

`reserve` is overridden because Celery's version runs
`self.schedule[name] = entry`; here that would run the whole per-tick query
for every task sent, then throw the result away.

## Lock

The lock is checked once per tick and is not a fencing token. The holder
keeps it only while each tick plus the following sleep stays under
`lock_timeout` ([`redbeat_lock_timeout`](config.md#redbeat_lock_timeout)).
The startup check `lock_timeout > max_interval` covers the sleep, not the
tick. A beat that stalls mid-tick past `lock_timeout` finishes that tick:

```mermaid
sequenceDiagram
    participant A as beat A, holder
    participant R as Redis
    participant B as beat B, standby
    B->>R: lock.acquire(), retried every max_interval
    A->>R: tick: extend lock, load due entries
    Note over A: stalls mid-tick for longer than lock_timeout
    R->>R: lock key expires
    B->>R: next retry acquires the lock
    B->>R: tick: reserve and publish due entries
    Note over A: resumes the same tick
    A->>R: reserve and publish the entries it had already loaded
    Note over A,B: entries both beats handled are sent twice
    A->>R: next tick: extend fails with LockNotOwnedError
    Note over A: exits 1 through the lost-lock path in Tick
```

Celery logs and swallows exceptions raised by `beat_init` receivers, which
would leave beat ticking with no lock. So when the acquire fails, at startup or
while a standby is waiting, `acquire_distributed_beat_lock` logs one error, sets
`exit_code` and calls `Service.stop()`: beat never ticks, and `close()` exits 1.

## Connections

Backend choice is in `get_redis()`; user setup is in
[Sentinel support](config.md#sentinel-support) and
[Redis Cluster support](config.md#redis-cluster-support).

- Sentinel and `redis-cluster://` URLs do not say whether to use TLS, so
  `get_redis()` raises `ImproperlyConfigured` unless `redbeat_redis_use_ssl` is
  set. There is no TLS default because trying TLS on a server without it can hang
  rather than fail.
- Every client `get_redis()` builds must set `decode_responses=True`:
  members and statics are compared as `str` with `beat_schedule` names.
- `retry_period` wraps only direct method calls in `RetryingConnection`.
  `pipeline()`, `lock()` and `register_script()` return real redis-py
  objects, so their commands get only redis-py's own retry. How
  often that retries depends on the redis-py version and on how the client was
  built. Nearly every RedBeat call is a pipeline.
- Pipelines are `MULTI`/`EXEC` on standalone and sentinel clients (redis-py's
  default). On `RedisCluster` they are not transactional, so the hash and
  sorted-set writes of one pipeline can land separately.
