# Changelog fragments

Each pull request with a user-visible change adds one file here instead of
editing `CHANGES.txt`. Separate files never conflict, so PRs can merge in any
order.

Name the file after the issue it fixes, `NNN.txt`, or a short slug when there
is no issue. Write the entry as it should read in the release notes, in the
same form `CHANGES.txt` uses:

    bugfix, `due_at` adds the remaining time to `last_run_at` in UTC, so a
    daily entry is no longer selected one hour late when the clocks go back,
    fixes #349

Wrap lines however you like; indentation and a leading `- ` are added for
you. `make release-preview` shows every fragment as the release notes will
have it. `make release` writes them into `CHANGES.txt` under the new
version, sorted by file name, and deletes them in the release commit.
