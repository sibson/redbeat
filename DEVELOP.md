# Development

## Environment

Install [uv](https://astral.sh/uv). It manages the virtualenv, the
dependencies and the Python version pinned in `.python-version`:

```console
make setup
make test
```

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

1. `make release-point` for the version `main` is heading to, or
   `make release-minor` or `make release-major` for a larger one. It opens a pull
   request with two commits. The first sets the version in `pyproject.toml`
   and folds `changes.d/` into `CHANGES.txt` (preview with
   `make release-preview`); the second moves on to the next `.dev0`. The pull
   request lands as a merge commit once CI passes. Do not squash it: the first
   commit is the one that gets tagged.
1. `make release-tag` after that merge. It tags the release commit, and the
   tag makes `publish.yml` upload to PyPI and create the GitHub release.

Between releases `main` carries `X.Y.Z.dev0`, where `X.Y.Z` is the lowest
version the next release can have.
