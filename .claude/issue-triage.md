# issue-triage: redbeat

Project facts for the shared `issue-triage` skill, from the `sibson-skills`
plugin (sibson/sibson-skills). The skill reads this file first. Edit the
process in that repo; edit this file here.

## Repository

- Slug: `sibson/redbeat` — `OWNER` = `sibson`, `NAME` = `redbeat`.
- Maintainer login (`MAINTAINER`): `sibson`.
- Overdue threshold: **30 days**.
- Evals: `.claude/issue-triage-evals/` (fixtures in `fixtures/`). See its
  `README.md`.

## Release

Blockers: issues and PRs in milestone `Next release`. Milestone `Later` means
the maintainer decided it is not in the next release; no milestone means not
decided. Put the reason on the issue or PR.

## Step 1: versions to pull out

redbeat, celery, python and redis versions.

## Step 2: code map

Most of it lands in `redbeat/schedulers.py`; JSON round-tripping is
`redbeat/decoder.py`, rrule is `redbeat/schedules.py`.

## Step 3: history

Package directory `redbeat/`. Changelog: `CHANGES.txt` and `changes.d/*.txt`.

Cite it by line when history is shallow: `CHANGES.txt:67`.

## Step 4: version dividing lines

The tree supports python >= 3.11 and celery >= 5. A traceback from a version
below those floors, or against code that has since been rewritten, is not
current evidence.

## Step 5: recurring themes

`due_at` / `remaining_estimate` arithmetic; lock ownership, extension and
re-election; lock release on shutdown; entries disappearing from the schedule.

`LockNotOwnedError` alone spans a documented design exit, a stale lock after
restart, and a null lock after a dropped connection.

Search wording: older reports describe the behaviour, not the internals, so a
bare `due_at` search reaches threads that `due_at remaining_estimate` misses.

## Step 6: open PRs

New contributors are limited to one open pull request, a GitHub setting the
interaction-limits API does not report. A second fix from the same person
arrives as an issue linking a branch on their fork, as #373 did while #372 was
open. Review that branch like a PR, but leave it for them to open once the
first merges: carrying their commits in a `sibson` PR keeps their commit
authorship but takes the PR credit from them.

## Step 7: design docs

`docs/architecture.md` and the "High Availability" section of
`docs/config.md`. Beat exits when it loses the lock rather than re-acquiring
it; that is deliberate, so a PR that re-acquires inside `tick` contradicts the
design.

## Repro harness

Conventions are in `AGENTS.md`. `RedBeatCase` hands you `self.app` and a
`fakeredis`-backed `self.app.redbeat_redis`, new for each test.

### Shape

```python
import unittest
from datetime import datetime, timezone

from celery.schedules import crontab

from tests.basecase import RedBeatCase


class test_Issue_NNN(RedBeatCase):
    """<the defect, in one line>.

    https://github.com/sibson/redbeat/issues/NNN

    Expected: <what should happen>.
    Actual:   <what main does instead>.

    TRIAGE ARTIFACT -- this file is temporary. When the fix lands, move this
    test into its topical file (table below), drop the expectedFailure
    marker, rename it for the behaviour it checks rather than the issue
    number, and delete this file.
    """

    @unittest.expectedFailure
    def test_<behaviour>(self):
        now = datetime(2026, 1, 21, 21, 32, tzinfo=timezone.utc)
        entry = self.create_entry(
            s=crontab(hour=6, minute=0, nowfun=lambda: now),
        )

        self.assertEqual(<observed>, <expected>)
```

`self.create_entry(name=, task=, s=, run_every=, **kwargs)` builds a
`RedBeatSchedulerEntry`; extra kwargs pass straight through, so `last_run_at`,
`args`, `kwargs` and `options` all work.

The docstring's issue URL and expected-vs-actual are load-bearing: six months
from now they are the only context anyone has.

### What is and isn't testable here

Usually testable, because the trigger is arithmetic and the clock is
injectable via `nowfun`: `due_at` and `remaining_estimate` errors, first-run
timing after `save()` with `last_run_at` unset, rrule start handling, JSON
round-tripping in `redbeat/decoder.py`.

Often testable even when the *cause* isn't reproducible, because the state the
cause produces is reachable directly through `self.app.redbeat_redis`. A key
evicted by Redis and a key you deleted are indistinguishable to the client, so
"entry vanished from the ZSET" or "the lock is gone" are reachable states even
though eviction and host suspend are not reachable events. If the defect is
what the code does *on discovering* that state, you can test it.

Genuinely out of reach — outcome B — is behaviour that depends on machinery
fakeredis doesn't model: a live Redis, cluster key-slot routing, sentinel
failover, connection loss and retry, a suspended host.

### Where the test lives

Triage file: `tests/test_issue_NNN.py`. Homes, by what it touches:

| Subject | Home |
|---|---|
| `RedBeatSchedulerEntry` — `due_at`, `score`, `save`, `reschedule` | `tests/test_entry.py` |
| `RedBeatScheduler` — ticks, locking, schedule loading | `tests/test_scheduler.py` |
| JSON encode/decode round-trips | `tests/test_json.py` |
| `rrule` and schedule types | `tests/test_schedules.py` |
| `RedBeatConfig` and settings | `tests/test_config.py` |

If nothing fits, say so in the PR rather than defaulting to a new file — it
usually means the test is aimed at something the suite doesn't cover yet.

### Known harness limits

**The logger is `celery.beat`, not `redbeat`**. `assertLogs('redbeat')` fails
with "no logs triggered". Use `assertLogs('celery.beat')`.

**Construct the scheduler with `lazy=True`** when your test depends on state
you set up in Redis by hand. A non-lazy `RedBeatScheduler(app=...)` runs
`setup_schedule()` during construction, which re-saves every static entry — so
the orphaned or deleted entry you just arranged is quietly restored before your
assertion runs.

### Commands

```
python -m unittest tests.test_issue_NNN -v   # must report expected failure
python -m unittest discover tests            # everything else still green
make lint                                    # ruff + mypy
```

## Repro evidence beyond the unit test

`make integration` runs `tests/integration/` against a real Redis, Sentinel and
Redis Cluster in Docker; see `DEVELOP.md`.

## Fix PRs

Add a `changes.d/NNN.txt` fragment; see `changes.d/README.md`.
