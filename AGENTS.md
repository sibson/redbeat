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

Run `make lint` before pushing; CI enforces it. Use single quotes, which it does
not check.

Every user-visible change gets a changelog fragment; see
`changes.d/README.md`. Don't edit `CHANGES.txt` in a PR.

Tests live in topical files. A `tests/test_issue_NNN.py` is a temporary
reproduction for an open issue. When you fix the bug, move the test into the
topical file, drop its `@unittest.expectedFailure` marker, and rename it for
the behaviour it checks.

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

# Release Process

Release only through the steps in `DEVELOP.md`. Never pick the release
type yourself: point, minor or major is the maintainer's call.
