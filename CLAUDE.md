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

`make lint` runs flake8 with the black and isort plugins: line length 100,
single quotes (`skip-string-normalization`), isort `profile = hug`. CI enforces
it, so run it before pushing.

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

# Style

For new code; don't restyle existing code to match.

- Extend Celery through its own hooks and names; don't wrap it.
- Call Redis from the method that needs it, with no storage layer. Group
  related writes in one `with ... pipeline() as pipe:` block.
- Derived values on an entry are properties, like `due_at` and `score`.
- Guard clauses first, then the plain path. Raise a builtin or Celery
  exception before inventing one: a missing entry is a `KeyError`.
- Add a helper, mode or setting only for a second caller or a real user need.
- Catch the narrowest exception that fits, and never let a failure pass
  silently.
- Routine log lines are short: `beat: Acquired lock`. Only warnings and errors
  explain the cause and the fix.
- Tests build entries with `create_entry()`, act, then assert on what is stored
  in Redis; mock only what `fakeredis` can't do. Name the case in 3-5 words:
  `test_due_at_overdue`.

# Comments

Default to no comments. Add one only when the WHY is non-obvious: a hidden
constraint, a subtle invariant, a workaround for a specific bug, behaviour
that would surprise a reader. Don't explain WHAT the code does -- well-named
identifiers already do that. Don't reference the current task, fix, or
callers ("used by X", "added for the Y flow", "handles the case from issue
#123") -- that belongs in the commit message, not the code.

When a comment is warranted, state the rule in one line, like
`# never run => due now` in `due_at`.

# Release Process

Release only through the steps in `DEVELOP.md`. Never pick the release
type yourself: point, minor or major is the maintainer's call.
