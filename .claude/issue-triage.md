# issue-triage: redbeat

Project facts for the shared `issue-triage` skill, from the `agent-skills`
plugin (sibson/agent-skills). The skill reads this file first. Edit the
process in that repo; edit this file here.

## Repository

- Slug: `sibson/redbeat` — `OWNER` = `sibson`, `NAME` = `redbeat`.
- Maintainer login (`MAINTAINER`): `sibson`.
- Overdue threshold: **30 days**.
- Evals: `.claude/issue-triage-evals/` (fixtures in `fixtures/`). See its
  `README.md`.

The backlog runs back to 2017. What makes it worth automating is that redbeat
is unusually cheap to reproduce against: `tests/basecase.py` gives you a
`RedBeatCase` backed by `fakeredis`, so confirming a scheduling bug takes a
file and no infrastructure.

## Step 1: versions to pull out

redbeat, celery, python and redis versions.

## Step 2: code map

Most of it lands in `redbeat/schedulers.py`; JSON round-tripping is
`redbeat/decoder.py`, rrule is `redbeat/schedules.py`.

## Step 3: history

Package directory `redbeat/`. Changelog: `CHANGES.txt` and `changes.d/*.txt`.

```
git log -S'<symbol>' --oneline -- redbeat/
git log -L<start>,<end>:redbeat/schedulers.py
grep -n '#<NNN>' CHANGES.txt changes.d/*.txt
```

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

Search wording: `due_at` finds #210; `due_at remaining_estimate` does not,
because the 2021 report never used the second word.

## Step 6: open PRs

```
search_pull_requests   repo:sibson/redbeat is:open <NNN>
list_pull_requests     state=open              # under a dozen
```

A contributor who titled theirs `fix #285` or `Fix/due at calculation 307` is
found by the number, not by the words in your symptom. Several of these PRs
name their issue only in the title or a one-line body, and #286
(`fix #284 fix #199`) addresses two issues at once. #287 re-acquires the lock
inside `tick`, where `docs/design.rst:55` says a node that has lost the lock
exits instead — the case for checking a PR against documented design.

New contributors are limited to one open pull request, a GitHub setting the
interaction-limits API does not report. A second fix from the same person
arrives as an issue linking a branch on their fork, as #373 did while #372 was
open. Review that branch like a PR, but leave it for them to open once the
first merges: carrying their commits in a `sibson` PR keeps their commit
authorship but takes the PR credit from them.

## Step 7: design docs

`docs/design.rst`. Beat exiting when it loses the lock, rather than
re-acquiring, is the documented choice that catches people. Exiting on lock
loss can be deliberate while dying with an unhandled traceback instead of a
clean logged exit is still a defect, and "we chose not to re-acquire" invites
the question of whether that choice holds for a single-beat deployment. A
design note in `docs/design.rst` doesn't help someone reading the setting's
reference entry in `docs/config.rst`.

## Repro harness

The suite has conventions that differ from what you'd write by instinct.
Getting them wrong produces a test that silently never runs.

**stdlib `unittest`, not pytest.** Runner is `python -m unittest discover
tests` (or `uv run python -m unittest discover tests`). Use `self.assertEqual`
and friends, not bare `assert`.

**Override `setup()`, not `setUp()`.** `AppCase.setUp` builds the celery test
app and then calls `self.setup()`. Define `setUp` instead and you silently skip
app construction; call `setup` without chaining `super().setup()` and you lose
the fakeredis wiring.

**Classes are named `test_Thing`** — lowercase `test_` prefix, an old celery
convention (`test_RedBeatEntry`, `test_RedBeatScheduler_schedule`). A
`TestThing` class won't be collected.

**No registration, no Redis.** Drop the file in `tests/`, discovery finds it.
`RedBeatCase` hands you `self.app` and a `fakeredis`-backed
`self.app.redbeat_redis`, flushed per test.

### Shape

```python
import unittest
from datetime import datetime, timezone

from celery.schedules import crontab

from tests.basecase import RedBeatCase


class test_Issue_307(RedBeatCase):
    """due_at adds remaining_estimate to last_run_at instead of now.

    https://github.com/sibson/redbeat/issues/307

    Expected: the next 06:00 UTC occurrence after now.
    Actual:   last_run_at + (time from now until that occurrence).

    TRIAGE ARTIFACT -- this file is temporary. When the fix lands, move this
    test into tests/test_entry.py::test_RedBeatEntry, drop the
    expectedFailure marker, rename it for the behaviour it checks rather
    than the issue number, and delete this file.
    """

    @unittest.expectedFailure
    def test_due_at_uses_now_not_last_run_at(self):
        now = datetime(2026, 1, 21, 21, 32, tzinfo=timezone.utc)
        entry = self.create_entry(
            s=crontab(hour=6, minute=0, nowfun=lambda: now),
            last_run_at=datetime(2026, 1, 21, 6, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(
            entry.due_at, datetime(2026, 1, 22, 6, 0, tzinfo=timezone.utc)
        )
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
failover, connection loss and retry, a DST transition, a suspended host.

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

**The logger is `celery.beat`, not `redbeat`** (`redbeat/schedulers.py:27` —
`get_logger('celery.beat')`). `assertLogs('redbeat')` fails with "no logs
triggered". Use `assertLogs('celery.beat')`.

**Construct the scheduler with `lazy=True`** when your test depends on state
you set up in Redis by hand. A non-lazy `RedBeatScheduler(app=...)` runs
`setup_schedule()` during construction, which re-saves every static entry — so
the orphaned or deleted entry you just arranged is quietly restored before your
assertion runs.

**Lua needs `fakeredis[lua]`.** Without it anything routed through `EVALSHA`
fails with `ResponseError: unknown command 'evalsha'`, including
`lock.extend()` and `lock.release()`. That is a missing dev dependency, not a
fact about the bug. `pyproject.toml`'s `dev` group pins `fakeredis[lua]`, so
`uv sync` picks it up.

### Commands

```
python -m unittest tests.test_issue_NNN -v   # must report expected failure
python -m unittest discover tests            # everything else still green
make lint                                    # flake8 + black + isort
```

Lint is enforced in CI: line length 100, single quotes
(`skip-string-normalization`), isort `profile = hug`.

## Repro evidence beyond the unit test

No first-party harness for a live Redis, cluster or sentinel exists here; an
end-to-end repro means standing one up outside the repo, and its evidence goes
in the issue thread per the decision table.

## Fix PRs

`CHANGES.txt` entry under the `(unreleased)` heading:
`- bugfix, <description>, fixes #NNN`.

## Cases behind the rules

- #270: "does this still occur with 2.3.2?" unanswered since early 2025, with
  no label at all — the overdue check's second rule.
- #285 is confirmed with an open PR; #307 is both confirmed and a duplicate of
  #210 with an open PR — classification unchanged by a PR in review.
