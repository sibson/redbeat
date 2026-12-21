# Development

## Environment

- mise is used to pin the Python version (see `.mise.toml`)
- Install mise: https://mise.jdx.dev/getting-started.html
- Then install the pinned Python and activate mise in your shell:

  ```console
  mise install
  eval "$(mise activate zsh)"   # or bash/fish; usually in your shell rc
  ```

## Testing

- uv (https://astral.sh/uv) manages the virtualenv and dependencies. Install
  it, then use make for setup and running tests:

  ```console
  make setup
  make test
  ```

- Or use uv manually:

  ```console
  uv sync
  uv run python -m unittest discover tests
  ```

## Integration tests

`tests/integration/` runs the scheduler paths against a real Redis, a
Sentinel watching it, and a 3-node Redis Cluster, connecting through
`get_redis()` from config. Each test class skips unless its variable is set:
`REDBEAT_TEST_REDIS_URL`, `REDBEAT_TEST_SENTINEL` or
`REDBEAT_TEST_CLUSTER_NODE`. `make integration` sets all three for the Docker
servers:

```console
make integration-up
make integration
make integration-down
```

The suite flushes the servers it points at: never set those variables to a
shared Redis.

## Linting

```console
make lint
```

## Docs

```console
make docs
```

## CI

- `ci.yml`: on push to `main` and on PRs, unit tests across the Python
  version matrix, the integration suite against Dockerised Redis, and lint
- `publish.yml`: on every push to `main` or a version tag (or a manual run),
  publishes to TestPyPI; on a version tag, also publishes to PyPI and creates
  the GitHub release

## Release

The version is a committed field in `pyproject.toml`, managed with
`uv version`. `make release` refuses to run off `main` or with local
changes, pulls, and runs the tests before tagging.

- release the current version to PyPI:

  ```console
  make changes-preview   # optional: the CHANGES.txt section it will write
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
GitHub release.
