# Changelog fragments

Each pull request with a user-visible change adds one file here instead of
editing `CHANGES.txt`. Separate files never conflict, so PRs can merge in any
order.

Name the file after the issue it fixes, `NNN.txt`, or a short slug when there
is no issue. Give one user-visible fact, in the form `CHANGES.txt` uses: what
is different for the user now. For a breaking change, add what they must do.

    bugfix, a daily entry no longer runs one hour late on the day the clocks go
    back, fixes #349

Wrap lines however you like. `make release-preview` shows the result.
