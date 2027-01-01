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
