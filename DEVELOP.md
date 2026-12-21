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

## Release

The version is a committed field in `pyproject.toml`, managed with
`uv version`. `make release` refuses to run off `main` or with local
changes, pulls, and runs the tests before tagging.

- release the current version to PyPI:

  ```console
  make release-preview   # optional: the CHANGES.txt section it will write
  make release
  ```

  This folds the `changes.d/` fragments into `CHANGES.txt`, strips the
  `.devN` suffix, tags and pushes, then bumps `pyproject.toml` to the next
  patch `.dev0`.

- for a minor/major release, bump the version first -- this is the one
  deliberate human decision in the process. `bump-version` commits and
  pushes:

  ```console
  make bump-version BUMP=minor   # or BUMP=major
  make release
  ```

The pushed tag triggers `publish.yml`, which uploads to PyPI and creates the
GitHub release. Every push to `main` also publishes a dev build to TestPyPI.
