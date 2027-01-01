# Development

## Environment

Install [uv](https://astral.sh/uv). It manages the virtualenv, the
dependencies and the Python version pinned in `.python-version`:

```console
make setup
make test
```

GitHub's blame view skips the bulk formatting commits listed in
`.git-blame-ignore-revs`. For `git blame` to skip them too:

```console
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

The setting covers every worktree, and `git blame` then fails on checkouts
older than the file. `git config --unset blame.ignoreRevsFile` turns it off.

## Integration tests

`tests/integration/` runs the scheduler paths against a real Redis, a
Sentinel watching it, and a 3-node Redis Cluster in Docker:

```console
make integration
```

The suite flushes the servers it points at: never point its
`REDBEAT_TEST_*` variables at a shared Redis.

## Benchmarks

`benchmarks/bench.py` times beat against one Redis for the schedule and a
second one for the broker, with a delay added to every round trip to both:

```console
make bench
make bench ARGS="due lock --entries 5000 --rtt-ms 20"
```

Name benchmarks to run only those; `--help` lists them and the options.

- `due`: one tick with every entry due.
- `steady`: entries falling due evenly over time. Lateness includes entries
  still waiting at the end.
- `startup`: installing, reinstalling and removing a static `beat_schedule`.
- `rrule`: one tick of minutely rules that started 30 days ago. This is CPU
  time, so the delay hardly matters.
- `lock`: a tick longer than the lock timeout, with a standby waiting. More
  messages sent than entries means tasks were sent twice.

For before and after numbers, run the same benchmarks against another
checkout of RedBeat:

```console
git worktree add ../redbeat-before main
PYTHONPATH=../redbeat-before make bench
```

The first line of the output names the checkout that was measured. Run both on
the same machine, one after the other. CI does not run these, because timings
on shared runners vary too much to compare.

To use servers you started yourself on ports 6401 and 6402, run
`make bench-run`. It flushes both.

## Preparing a Release

From an up-to-date, clean `main`:

1. `make release` releases the version `main` is heading to: `2.5.0.dev0`
   becomes 2.5.0. It opens a pull request with two commits. The first sets the
   version in `pyproject.toml` and folds `changes.d/` into `CHANGES.txt`
   (preview with `make release-preview`); the second moves on to the next
   `.dev0`. The pull request lands as a merge commit once CI passes. Do not
   squash it: the first commit is the one that gets tagged. The command waits
   for the merge, then tags that commit, and the tag makes `publish.yml` upload
   to PyPI and create the GitHub release. If the wait is interrupted or a check
   fails, run `make release-tag` once the pull request has merged.
1. Rename the `Next release` milestone to the version, close it, and create a
   new `Next release`.

Between releases `main` carries `X.Y.Z.dev0`, where `X.Y.Z` is the lowest
version the next release can have. `make release-minor` and
`make release-major` bump past that version: from `2.5.1.dev0` they release
2.6.0 and 3.0.0.

What must land first is in the
[`Next release` milestone](https://github.com/sibson/redbeat/milestones);
`Later` holds what was decided against for that release.
