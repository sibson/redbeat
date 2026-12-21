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

1. `make release` for a patch release, or `make release BUMP=minor` or
   `BUMP=major`. It opens a pull request that sets the version in
   `pyproject.toml` and folds `changes.d/` into `CHANGES.txt` (preview with
   `make release-preview`).
1. Merge the pull request once CI passes.
1. `make release-tag`. It tags the commit that set the version, and the tag
   makes `publish.yml` upload to PyPI and create the GitHub release.

Between releases `main` carries the last released version.
