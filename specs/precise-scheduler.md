# PreciseRedBeatScheduler

Status: draft, under discussion. Tracks #351; alternative to PR #352.

## Problem

Beat can sleep past an entry's due time. Two causes, both in `RedBeatScheduler.tick()`:

1. **Unloaded next entry (#351).** `schedule` loads the due entries plus one lookahead
   entry within `max_interval`. If a slow publish lets the lookahead fall due and run in
   the same tick, every loaded entry reports a long remaining time. The entry after the
   lookahead was never loaded, so `tick()` returns `max_interval`. Reporter's case: an entry
   due at t=2 runs at t=61.
2. **Stale remaining times.** `maybe_due()` returns time remaining *at the moment the entry
   was checked*. `tick()` takes the minimum at the end of the loop, after later publishes
   have consumed time. Example: `fast` (every 2s) and `slow` (every 120s), both due at t=0;
   publishing `slow` takes 3s. `fast` reports 2s at t=0, the tick ends at t=3, beat sleeps
   2s and runs `fast` at t=5 instead of t=3. Lateness equals the tick's duration, and
   interval schedules keep the shift.

PR #352 fixes (1) by peeking a second scored member and capping the sleep at it. It does
not fix (2): in the example above nothing is in the future at tick start, so the peek finds
nothing and the PR behaves as `main`.

## Why not just drop the lookahead today

The lookahead exists to size the sleep. A zset score could do that without loading a hash,
but scores are whole seconds: `to_timestamp()` uses `calendar.timegm`, which drops
microseconds. Interval schedules store `last_run_at` with microseconds, so their due times
are almost never whole seconds. Sleeping to a floored score wakes beat up to 1s early, the
entry is loaded but not yet due, and beat ticks again. That is one wasted tick per run,
worse than `main`. Dropping the lookahead requires fractional scores.

## Design

A new opt-in scheduler, selected with `-S redbeat.PreciseRedBeatScheduler`.
`RedBeatScheduler` keeps its behaviour, so switching back is a one-word config change.

### `PreciseRedBeatSchedulerEntry(RedBeatSchedulerEntry)`

Overrides `score` only: seconds since the epoch including the fractional part of `due_at`.
`save()`, `next()` and `reschedule()` already write `self.score`, so every write path
follows. Redis scores are doubles; at today's epoch the spacing is about 0.24 µs.

Fractional timestamps come from `to_timestamp(dt) + dt.microsecond / 1e6`, not
`dt.timestamp()`: `app.now()` can return a naive UTC datetime, which `timestamp()` would
read as local time.

### `PreciseRedBeatScheduler(RedBeatScheduler)`

`Entry = PreciseRedBeatSchedulerEntry`.

`schedule` runs one pipeline:

```
ZRANGEBYSCORE key 0 now                          -> due keys, loaded
ZRANGEBYSCORE key (now +inf LIMIT 0 1 WITHSCORES -> next due score, not loaded
```

It returns a plain dict of due entries only and stores the next due score on the
scheduler. `now` is fractional.

`tick()` works in absolute time:

- before each `maybe_due()`, record `checked_at`; keep `checked_at + remaining`
- add the stored next due score
- sleep `min(max(0, deadline - now_at_end))`, capped at `max_interval`

`checked_at` is read before `maybe_due()` because `is_due()` runs before the publish;
reading after would add the publish time back.

### `LegacyRedBeatScheduler`

`LegacyRedBeatScheduler = RedBeatScheduler` and
`LegacyRedBeatSchedulerEntry = RedBeatSchedulerEntry`, exported from `redbeat`. Today they
are aliases. When the precise scheduler becomes the default, `RedBeatScheduler` points at
it and the `Legacy` names keep the current behaviour, so users who pin
`-S redbeat.LegacyRedBeatScheduler` now are unaffected by the flip.

### Change to `RedBeatScheduler`

Its due query uses fractional `now` instead of `floor(now)`. With whole-second scores the
selection is identical. It matters only when fractional scores are present, i.e. after
switching back from the precise scheduler: with `floor(now)`, two entries due within the
same second leave one unloaded, which is #351 again.

## Compatibility

| transition | effect |
|---|---|
| `RedBeatScheduler` → precise | whole-second scores still select correctly; each entry wakes beat early once, then is rewritten fractional when it next runs |
| precise → `RedBeatScheduler`, same release | correct, via the fractional due query |
| precise → older redbeat release | older code floors `now`: entries sharing a second may run up to `max_interval` late, once each, until rescored. Changelog note. |
| app code saving via `RedBeatSchedulerEntry` | writes whole-second scores; one early wake per save under the precise scheduler |

`PreciseRedBeatScheduler.schedule` no longer contains the not-yet-due lookahead entry.
`docs/tasks.rst` already says `schedule` is not an accessor for the stored schedule; its
note is updated for the precise scheduler.

## Cost per tick

Baseline on `main`: lock extend 1 RTT, selection pipeline 1 RTT, `from_key` 1 RTT per loaded
entry, `reserve()` 1 RTT per dispatched entry, plus publishes.

| | Redis | Python |
|---|---|---|
| `RedBeatScheduler` | baseline | baseline |
| `PreciseRedBeatScheduler` | 1 RTT fewer on every tick with a future entry (no lookahead load) | about 2 µs per due entry (measured: `to_timestamp(app.now()) + 2.0` = 1.93 µs) |

Both selection queries are O(log N + k); the `+inf` bound does not scan.

## Not addressed

- An entry added by another process during a tick waits up to `max_interval`, the same
  as one added while beat sleeps. Closing it needs a wakeup signal.
- A disabled entry whose score has passed keeps beat waking every 5s
  (`is_due()` returns `(False, 5.0)`). Existing behaviour; separate issue.

## Alternatives considered

- **PR #352 as written.** Zero extra cost, fixes (1) only. Carries state on a dict
  subclass.
- **Query the next score after the loop.** Fixes (1) and (2) and mid-tick additions, but
  adds 1 RTT per tick (an idle tick goes from 3 to 4) and needs a `(tick_start` bound so a
  past-due entry that `is_due()` rejects cannot make beat spin.
- **Absolute deadlines in `RedBeatScheduler`, keep the lookahead.** Fixes (1) and (2) at no
  Redis cost and leaves `schedule` unchanged, but keeps the lookahead load every tick.
  Smallest change; candidate if the precise scheduler is rejected.
- **Make fractional scores the default for everyone.** One code path, but every upgrade
  rewrites stored scores without opting in.

## Testing

In `tests/test_scheduler.py`, for `PreciseRedBeatScheduler`:

- reporter's #351 case: dispatches at t=0, 1, 2 (co-authored by the reporter)
- stale remaining times: `fast` runs at t=3, not t=5
- a fractional due time wakes beat once, not early
- naive-UTC `app.now()` on a non-UTC host gives the right fractional sleep
- `RedBeatScheduler` selects fractional scores due within the current second

## Open questions

- When does the precise scheduler become the default?

## Relation to the timezone policy

The timezone audit (PR #350 review) proposes: instants stored unambiguously, arithmetic in
UTC, app timezone only at the celery schedule boundary; naive datetimes mean UTC. This
design follows it: scores and deadlines are UTC epoch floats, and the timestamp helper
reads naive values as UTC. The audit's open fixes (encoder `fold`, rrule zone key,
`from_key` normalising `last_run_at`) change which instant `due_at` names, not how the
score stores it, so they compose with this change in either order.

One audit note changes meaning here: it rates `to_timestamp` flooring sub-seconds as
harmless because `is_due()` rechecks. That holds while the lookahead is loaded; the
precise scheduler sleeps to the score itself, which is why it stores fractions.
