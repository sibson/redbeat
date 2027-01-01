# Conventions

Tests are stdlib `unittest`, not pytest -- pytest is not installed. Run them
with `make test` (`uv run python -m unittest discover tests`); no live Redis
is needed, `fakeredis` covers it.

`tests/integration/` runs against real servers and skips without them; see
`DEVELOP.md`. It flushes the servers it points at, so never aim its
`REDBEAT_TEST_*` variables at a shared Redis.

Two harness conventions in `tests/basecase.py`:

- Subclasses override `setup()`, not `setUp()` -- `AppCase.setUp` builds the
  celery test app and then calls `self.setup()`. A `RedBeatCase` subclass
  whose `setup()` skips `super().setup()` gets no `FakeRedis`: `get_redis()`
  builds a real client from config and raises `ValueError` on the test app's
  `memory://` broker URL.
- Test classes take a lowercase `test_` prefix (`test_RedBeatEntry`), an old
  celery convention. It is style only: unittest collects any `TestCase`
  subclass.

`make lint` runs `ruff check` and `ruff format --check` (settings in
`pyproject.toml`); quotes are not rewritten, so use single ones. To fix what they report, run `uv run ruff format .`
and `uv run ruff check --fix .`. CI enforces it, so run it before
pushing. It also runs mypy on `redbeat/`. Hints catch bugs internally; there is no
`py.typed` and no typing promise to users.

Every user-visible change gets a changelog fragment in `changes.d/`; name and
format are in `changes.d/README.md`. Don't
edit `CHANGES.txt` in a PR: the release PR folds the fragments into it.

Tests live in topical files -- `test_entry.py`, `test_scheduler.py`,
`test_json.py`, `test_schedules.py`, `test_config.py`, `test_checks.py`,
`test_utils.py`. A `tests/test_issue_NNN.py`
is a triage artifact, not a permanent home: it exists so an open issue has a
runnable reproduction attached to it. When you fix the underlying bug, move the
test into the topical file, drop its `@unittest.expectedFailure` marker, and
rename it for the behaviour it checks rather than the issue number. Organising
tests by issue number ages badly -- the number stops mattering the moment the
bug is fixed.

# Design

Read `docs/architecture.md` before answering a question about how beat
behaves, and before a change that crosses modules or changes the stored
format, keys or locking semantics. Update it in the same commit when
behaviour it describes changes; known bugs go in GitHub issues, not there.

# Comments

Default to no comments. Add one only when the WHY is non-obvious: a hidden
constraint, a subtle invariant, a workaround for a specific bug, behaviour
that would surprise a reader. Don't explain WHAT the code does -- well-named
identifiers already do that. Don't reference the current task, fix, or
callers ("used by X", "added for the Y flow", "handles the case from issue
#123") -- that belongs in the commit message, not the code.

# Code Style

For new and changed code.

- Keep functions short.
- Use Celery's own hooks and names: subclass or override rather than wrap,
  even when its naming isn't PEP 8.
- Call Redis and other libraries directly. No wrapper layer, mode, option or
  private helper until something needs it.
- Group related Redis writes in one `with ... pipeline() as pipe:` block.
- Write short tests: a factory or helper, one action, then a check of the
  result. Prefer `fakeredis` to mocks.
- Use a lookup table rather than a long `if`/`elif` chain.
- Put guard clauses first, then the plain path.
- Raise builtin exceptions before defining custom ones.
- Catch the narrowest exception that fits, and never let a failure pass
  silently.

# Landing Changes

Work lands by pull request: push the branch and open one without asking.
Merging is the maintainer's call.

# Release Process

Release only through the steps in `DEVELOP.md`. Never pick the release
type yourself: point, minor or major is the maintainer's call.
