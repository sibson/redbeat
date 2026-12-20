# Conventions

Tests are stdlib `unittest`, not pytest -- pytest is not installed. Run them
with `make test` (`uv run python -m unittest discover tests`); no live Redis
is needed, `fakeredis` covers it.

`tests/integration/` runs the same scheduler paths against a real Redis, a
Sentinel watching it, and a 3-node Redis Cluster, going through `get_redis()`
from config instead of an injected `FakeRedis`. It skips unless
`REDBEAT_TEST_REDIS_URL` / `REDBEAT_TEST_SENTINEL` / `REDBEAT_TEST_CLUSTER_NODE`
are set; `make integration-up`, `make integration`,
`make integration-down` drive it with Docker, and CI runs it as its own job.
It flushes the servers it points at, so never aim those variables at a shared
Redis.

Two harness conventions in `tests/basecase.py` are easy to get wrong, and both
fail silently rather than loudly:

- Test classes take a lowercase `test_` prefix (`test_RedBeatEntry`), an old
  celery convention. A `TestThing` class is not collected.
- Subclasses override `setup()`, not `setUp()` -- `AppCase.setUp` builds the
  celery test app and then calls `self.setup()`.

`make lint` runs flake8 with the black and isort plugins: line length 100,
single quotes (`skip-string-normalization`), isort `profile = hug`. CI enforces
it, so run it before pushing.

Every user-visible fix gets a changelog fragment, `changes.d/NNN.txt`, in the
form `bugfix, <description>, fixes #NNN` (see `changes.d/README.md`). Don't
edit `CHANGES.txt` in a PR: `make release` folds the fragments into it.

Tests live in topical files -- `test_entry.py`, `test_scheduler.py`,
`test_json.py`, `test_schedules.py`, `test_config.py`. A `tests/test_issue_NNN.py`
is a triage artifact, not a permanent home: it exists so an open issue has a
runnable reproduction attached to it. When you fix the underlying bug, move the
test into the topical file, drop its `@unittest.expectedFailure` marker, and
rename it for the behaviour it checks rather than the issue number. Organising
tests by issue number ages badly -- the number stops mattering the moment the
bug is fixed.

# Comments

Default to no comments. Add one only when the WHY is non-obvious: a hidden
constraint, a subtle invariant, a workaround for a specific bug, behaviour
that would surprise a reader. Don't explain WHAT the code does -- well-named
identifiers already do that. Don't reference the current task, fix, or
callers ("used by X", "added for the Y flow", "handles the case from issue
#123") -- that belongs in the commit message, not the code.

# Release Process

Version is a committed field in `pyproject.toml`, managed with `uv version`.
Always release from the `main` branch using the make target, which ensures
tests pass before tagging:

    make release

This writes the `changes.d/` fragments into `CHANGES.txt` (preview with
`make changes-preview`), releases the current version (stripping its `.devN`
suffix) and bumps
`pyproject.toml` to the next patch `.dev0` for further development. For a
minor/major release, bump the version first -- this is the one deliberate
human decision in the process:

    make bump-version BUMP=minor   # or BUMP=major
    make release
