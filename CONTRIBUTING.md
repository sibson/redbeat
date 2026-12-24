# Contributing to redbeat

Contributions are welcome. Start with an
[issue](https://github.com/sibson/redbeat/issues).

- **Bugs.** Open an issue with a way to reproduce it. Once you've filed it, a
  pull request fixing it is welcome.
- **Features.** Open an issue describing what you need and why, and agree on
  the design there first. Pull requests for features are reviewed once the
  issue is labelled `accepted`, rather than working backwards from a pull
  request and redesigning it.
- **Issues the maintainer filed** take pull requests only when labelled
  `help wanted` or `good first issue`.
- **AI tools.** If you used them, say which ones in the pull request. You must
  understand the change and be able to answer review questions yourself.
- **Every pull request** needs a `Fixes #N` line, a test that fails without
  the change, and a `changes.d/` fragment (see
  [changes.d/README.md](https://github.com/sibson/redbeat/blob/main/changes.d/README.md)).

[DEVELOP.md](https://github.com/sibson/redbeat/blob/main/DEVELOP.md) covers
setting up the environment and running the tests. Run `make lint` before
pushing.
