# Configuration

You can add any of the following parameters to your Celery configuration:

## `redbeat_redis_url`

URL to redis server used to store the schedule, defaults to value of
[`broker_url`][broker_url]. Both Redis and Valkey servers are supported.

!!! warning "Deprecated since 2.4.2"
    The fallback to [`broker_url`][broker_url] is deprecated and will be removed in
    the first RedBeat release after 2027-01-27; set `redbeat_redis_url` explicitly.

## `redbeat_redis_options`

Options for the redis connection used to store the schedule. RedBeat
consumes its own keys from this dict (`retry_period`, `cluster`,
`sentinels`, `service_name`, `master_name`, `sentinel_kwargs`, `startup_nodes`)
and passes everything else through to the redis client, so any option
accepted by redis-py (`password`, `socket_timeout`,
`credential_provider`, ...) can be given here. Unknown options are
rejected by redis-py itself. Sentinel connections are the exception: they use
only the options listed under [Sentinel support](#sentinel-support) and
silently ignore the rest.

If not set, RedBeat falls back to [`broker_transport_options`][broker_transport_options].
Inherited broker options are not forwarded to the redis client on `redis://` and
`rediss://` URLs (the behavior before 2.4.0); RedBeat only reads its own
keys from them, and the sentinel and cluster backends keep reading the
options documented below. Set `redbeat_redis_options` explicitly to pass
connection options through to the client.

`retry_period` retries a single Redis command for that many seconds after a
connection error or timeout, or forever if set to `-1`. It does not cover
pipelines or the lock, which beat uses on every tick. Those get only redis-py's
own retries. If `retry_period` is not set, RedBeat adds no retries.

!!! warning "Deprecated since 2.4.2"
    The fallback to [`broker_transport_options`][broker_transport_options] is deprecated and
    will be removed in the first RedBeat release after 2027-01-27; set
    `redbeat_redis_options` explicitly.

## `redbeat_redis_use_ssl`

Whether to use TLS: `True`, `False`, or a dict of redis-py's SSL options, which also
turns TLS on. Sentinel and `redis-cluster://` URLs do not say whether to use TLS, so they
require this setting, and RedBeat raises `ImproperlyConfigured` without it.

| URL | Not set | `True` or a dict | `False` |
| --- | --- | --- | --- |
| Sentinel URLs | Error | TLS, for the Redis master and the Sentinel servers | No TLS |
| `redis-cluster://` | Error | TLS | No TLS |
| `rediss://` | TLS | TLS | TLS |
| `redis://` | No TLS | No TLS | No TLS |

The server's certificate must be signed by a trusted CA. For a private CA, give a dict
instead of `True`:

```python
redbeat_redis_url = 'rediss://redis.internal:6379/1'
redbeat_redis_use_ssl = {'ssl_ca_certs': '/etc/ssl/redis-ca.pem'}
```

With `'cluster': True` in `redbeat_redis_options`, put the SSL options there instead.

!!! note "Changed in 2.5.0"
    Before 2.5.0, Sentinel and `redis-cluster://` URLs connected without TLS when this
    was not set. `redis-cluster://` also ignored any value, and Sentinel ignored `True`.

!!! warning "Deprecated since 2.5.0"
    When this is not set, RedBeat uses the SSL options in
    [`broker_use_ssl`][broker_use_ssl]. That fallback will be removed in the first
    RedBeat release after 2027-01-27; set `redbeat_redis_use_ssl` explicitly.
    `broker_use_ssl = False` counts as not set.

## `redbeat_key_prefix`

A prefix for all keys created by RedBeat, defaults to `'redbeat:'`.
Keys are the prefix joined directly to a name, so the defaults give
`redbeat:<task-name>` and `redbeat::schedule`.

## `redbeat_lock_key`

Key used to ensure only a single beat instance runs at a time,
defaults to `'<redbeat_key_prefix>:lock'`. A value that does not start
with the prefix has it prepended.

Set it to `False` to disable the lock. Do that only if something else already
guarantees a single running beat, because two beats running at once can send
the same task twice.

!!! warning "Deprecated since 2.5.0"
    `None` also disables the lock, but a later release will treat it as not set
    and use the default lock. Set `False` instead.

## `redbeat_key_expiry_check`

What RedBeat does at startup when it finds Redis configured to evict its
keys, see [requirements](#redis-requirements) below. One of:

- `'ignore'`: Skip the check, and the one command it costs.
- `'warn'`: Log any finding at `WARNING`.
- `'error'`: Log any finding at `ERROR`. The default.
- `'raise'`: Log any finding at `ERROR`, then refuse to start. Also refuses to start
  when the policy cannot be read at all, see [requirements](#redis-requirements) below.

!!! note "New in 2.5.0"

## `redbeat_lock_timeout`

Unless refreshed the lock will expire after this time, in seconds.

Defaults to five times [`beat_max_loop_interval`][beat_max_loop_interval], so `1500` seconds
(`25` minutes) with Celery's default loop interval of `300` seconds.

!!! warning
    `redbeat_lock_timeout` must be comfortably greater than
    [`beat_max_loop_interval`][beat_max_loop_interval].

Beat extends the lock at the start of every tick, and again during a tick
once a third of the timeout has passed, then sleeps for up to
`beat_max_loop_interval` seconds before the next tick. The longest time between
two extensions is therefore that sleep plus up to a third of the timeout,
plus any network or process stall. If the lock expires in that gap,
the next extension fails and beat exits; see
[High Availability](#high-availability).
A timeout equal to, or smaller than, the loop interval leaves no room for
any of that, so beat refuses to start with `ImproperlyConfigured` when the
lock is enabled. The startup banner reports the margin between the two.

**Tuning.** The difference between `redbeat_lock_timeout` and
`beat_max_loop_interval` is your margin: how late a tick can run before the
active beat loses its lock. The timeout itself bounds your failover window:
when the active beat dies without releasing the lock, standby instances
cannot take over until it expires, and they retry acquiring it only once every
`beat_max_loop_interval` seconds. A larger timeout tolerates slow ticks and
stalls; a smaller one fails over sooner.

Keep the margin well above your slowest tick. A deployment with only `15`
seconds of margin (timeout `45`, loop interval `30`) reported beat exiting
with `LockNotOwnedError` roughly every 46 minutes, see [issue #230][issue-230].

## `redbeat_send_threads`

How many threads beat uses to send due tasks. Defaults to `1`: beat sends them one
after another, and each waits for Redis and then for the broker. With thousands of
tasks due together on a slow network, a tick can then take minutes.

```python
redbeat_send_threads = 10
broker_pool_limit = 10  # Celery's default; threads beyond it wait for a connection
```

Before you raise it:

- **A crash can lose more runs.** Beat records a run before it sends the task, so
  a beat that is killed, or loses its broker connection, loses the runs it was
  sending: at most one with one thread, and up to one per thread with more. A
  normal stop (`SIGTERM`) finishes the sends in progress.
- Tasks that are due together are sent in no particular order.
- Handlers for signals such as `before_task_publish`, and any scheduler or entry
  methods you override, run in several threads at once.

## High Availability

Redbeat use a lock in redis to prevent multiple node running.
You can safely start multiple nodes as backup, when the running node fails or
experience network problems, within `redbeat_lock_timeout` plus
`beat_max_loop_interval` seconds another node will acquire the lock and start
running (see [Tuning](#redbeat_lock_timeout)).

When the previous holder resumes, it notices at its next extension that it
no longer holds the lock, logs an error naming the lock key, and exits with
status 1. Run beat under systemd, supervisord or similar so it is restarted as
a backup node.

[broker_url]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_url
[broker_use_ssl]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_use_ssl
[broker_transport_options]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_transport_options
[beat_max_loop_interval]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-beat_max_loop_interval
[issue-230]: https://github.com/sibson/redbeat/issues/230

## Sentinel support

The redis connection can use a Redis/Sentinel cluster. The
configuration syntax is inspired from
[celery-redis-sentinel](https://github.com/dealertrack/celery-redis-sentinel):

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'redis-sentinel://redis-sentinel:26379/0'
REDBEAT_REDIS_OPTIONS = {
    'sentinels': [
        ('192.168.1.1', 26379),
        ('192.168.1.2', 26379),
        ('192.168.1.3', 26379),
    ],
    'password': '123',
    'db': 0,
    'service_name': 'master',
    'socket_timeout': 0.1,
    'sentinel_kwargs': {'password': 'sentinel_password'},
    'retry_period': 60,
}
REDBEAT_REDIS_USE_SSL = True
```

Some notes about the configuration:

- note the use of `redis-sentinel` schema within the URL.
- the `sentinels` setting is used to create a `Sentinel()` and, when it is
  given, everything in the URL but the scheme is ignored.
- `db` is optional and defaults to `0`.
- `sentinel_kwargs` is optional and is passed to `redis.Sentinel()`.
  For example, if sentinel has set a password, `sentinel_kwargs` can be
  set to `{'password': 'sentinel_password'}`
- [`redbeat_redis_use_ssl`](#redbeat_redis_use_ssl) is required. It applies to
  the master and to the Sentinel servers. If only the Sentinel servers have no
  TLS, set `'ssl': False` in `sentinel_kwargs`; its password is then sent in
  clear text.
- `username`, `password`, `socket_timeout` and `credential_provider` are passed
  to the connection. Other redis-py options are ignored.
- `socket_timeout` also applies to the Sentinel servers, unless `sentinel_kwargs`
  has its own.
- `socket_timeout` defaults to redis-py's own default: 5 seconds from redis-py
  8.0, none before that. Set it on older versions, where RedBeat logs a
  warning if it is missing; `None` means no timeout and silences the warning.
  Without a timeout, a master that stops answering but leaves its connections
  open blocks beat for good, even after Sentinel has promoted another one. Set
  `retry_period` as well, so that beat retries after a timeout instead of
  failing.

RedBeat also accepts celery's native sentinel URL, so the broker settings
can be reused as they are:

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'sentinel://:123@192.168.1.1:26379/0;sentinel://:123@192.168.1.2:26379/0'
REDBEAT_REDIS_OPTIONS = {
    'master_name': 'master',
    'sentinel_kwargs': {'password': 'sentinel_password'},
}
REDBEAT_REDIS_USE_SSL = True
```

Without a `sentinels` setting, whichever of the `sentinel://`,
`redis+sentinel://` and `redis-sentinel://` schemes the URL uses, the
sentinel hosts come from the `;`-separated URLs, and the password,
username and `db` from the first one; a port defaults to `26379`. Settings
in `REDBEAT_REDIS_OPTIONS` take precedence over the URL. `master_name` is
accepted as a synonym for `service_name`.

Until the first release after 2027-01-27 RedBeat will still fall back to `BROKER_URL`,
`BROKER_TRANSPORT_OPTIONS` and `BROKER_USE_SSL` when the `REDBEAT_*` settings are not
given, but that fallback is deprecated: `BROKER_TRANSPORT_OPTIONS`
belongs to the broker and mixes in settings (`visibility_timeout`, ...)
that have no meaning for RedBeat's redis connection. If you rely on
`BROKER_USE_SSL`, copy it to `REDBEAT_REDIS_USE_SSL` before then.

## Redis Cluster support

The redis connection can use a Redis cluster:

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'redis-cluster://redis-cluster:30001/0'
REDBEAT_REDIS_OPTIONS = {
    'startup_nodes': [
        {"host": "192.168.1.1", "port": "30001"},
        {"host": "192.168.1.2", "port": "30002"},
        {"host": "192.168.1.3", "port": "30003"},
        {"host": "192.168.1.4", "port": "30004"},
    ],
    'password': '123',
}
REDBEAT_REDIS_USE_SSL = True
```

Some notes about the configuration:

- note the use of `redis-cluster` schema within the URL.
- [`redbeat_redis_use_ssl`](#redbeat_redis_use_ssl) is required. Older redis-py
  versions ignore some SSL options for clusters without an error, such as
  `ssl_check_hostname` in 5.3 and `ssl_min_version` in 8.0.
- `startup_nodes` replaces the hostname and port in the URL. Without it, RedBeat
  connects to the URL's host, on port 30001 if the URL has no port. Everything
  else in the URL is ignored, so set a password in the options. The remaining
  options are sent as keyword arguments to `RedisCluster()`.
- to keep the URL as given, for example a `rediss://` configuration
  endpoint, set `'cluster': True` in `REDBEAT_REDIS_OPTIONS` instead.
  RedBeat then connects with `RedisCluster.from_url()`.
- a cluster needs one of these two forms. Managed services that run in
  cluster mode, such as Amazon MemoryDB or ElastiCache with cluster mode
  enabled, count as a cluster even behind a single endpoint. With a plain
  `redis://` or `rediss://` URL, saving an entry fails with
  `Keys in request don't hash to the same slot` (`CROSSSLOT`) or a
  `MovedError`.

## Redis requirements

RedBeat's keys are the schedule, not a cache of it. Nothing recreates them:
an entry whose hash disappears stops running, and RedBeat notices only when
beat next loads the entry, at or shortly before its due time, and logs

```text
beat: Failed to load redbeat:some-task, removing; its hash is gone, which
usually means Redis evicted or expired it
```

Entries defined in `beat_schedule` come back at the next beat restart;
entries created through the API are gone for good. So RedBeat's keys must
never expire, and the Redis holding them must never evict them.

With `maxmemory` set and a `maxmemory-policy` in the `allkeys-*` family,
Redis may drop any key once memory runs short, the schedule included. Use the
`noeviction` policy, on a Redis instance of RedBeat's own if the shared one
has to evict. A separate database on the same instance does not help, because
`maxmemory` and its policy apply to the whole instance. The `volatile-*`
policies only drop keys carrying an expiry, and the only expiry RedBeat sets
is on `redbeat::lock`, which is supposed to expire, that is what releases the
lock when a beat process dies.

At startup RedBeat reads `maxmemory-policy` and reports an evicting one,
in the log and in the beat banner, under the control of
`redbeat_key_expiry_check` above. That single `CONFIG GET` is the whole
check: RedBeat does not read back the expiry on its own keys, which would
mean a round trip per entry on every start. If something in your deployment
applies expiries to `redbeat:*`, look for them yourself:

```bash
redis-cli --scan --pattern 'redbeat:*' | while read key; do
    ttl=$(redis-cli ttl "$key")
    test "$ttl" -ge 0 && echo "$key expires in ${ttl}s"
done
```

Several managed Redis offerings disable or rename `CONFIG`. RedBeat logs a
warning that it could not read the policy and starts anyway, since a server
it cannot ask is not a server it calls unsafe. Under `'raise'` it refuses
to start instead: asking RedBeat to be strict about eviction is asking it to
be strict about not knowing. Check `maxmemory-policy` through the provider
console, and use one of the other modes if it cannot be read from RedBeat.

Programs that create entries through the API without running beat never reach
the check, since it runs when the scheduler is built.
