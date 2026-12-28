# Changelog fragments

Each pull request with a user-visible change adds one file here instead of
editing `CHANGES.txt`. Separate files never conflict, so PRs can merge in any
order.

Name the file after the issue it fixes, `NNN.txt`, or a short slug when there
is no issue. Give one user-visible fact, in the form `CHANGES.txt` uses: what
is different for the user now, and what they must do, if anything.

Use `breaking` only when a supported setup that works today stops working after
the upgrade and the user has to change their code or settings. These are not
breaking:

- `build`: raising the minimum Python, redis-py or Celery version. pip keeps
  users on a release that fits.
- `bugfix`: refusing a setting that was never safe to use.

    bugfix, a daily entry no longer runs one hour late on the day the clocks go
    back, fixes #349

Wrap lines however you like. `make release-preview` shows the result.
