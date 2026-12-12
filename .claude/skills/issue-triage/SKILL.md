---
name: issue-triage
description: Triage open GitHub issues on this repository — work out whether a report still applies, prove it with a committed regression test when possible, ask the reporter a specific question when not, and cluster duplicates. Use this whenever the user mentions triage, the issue backlog, stale issues, "does this still apply", "is this still a bug", cleaning up old issues, or invokes /issue-triage. Also use it when asked to investigate a single issue number in depth before deciding what to do with it.
---

# Issue triage

A long-lived backlog is mostly not "unknown" so much as "nobody has spent the
twenty minutes". That is the job here: spend the twenty minutes and leave
behind evidence, so the maintainer's decision is a one-line read rather than a
fresh investigation. Where a test is possible, a test beats any amount of
prose.

## Read the project file first

This skill is the process, shared across projects. What is particular to the
repository you are in lives in `.claude/issue-triage.md` at its root: the repo
slug and maintainer login, the code map, version dividing lines, the design
docs, how to write a regression test and where it lives, the changelog, the
overdue threshold, where the evals live, and worked examples from its own
backlog. Read it before step 1. Wherever a step below says "the project file",
that is the file and the section it means.

If `.claude/issue-triage.md` does not exist, stop and report that: without it
every repo-specific step is a guess.

## Three rules that matter more than the rest

**Only report what you actually ran.** If you say a bug reproduces, a test must
have executed and failed, and you quote its real output. A plausible-sounding
reproduction that was never run is worse than saying nothing — it puts a false
fact in a permanent public record, and the maintainer has no way to tell it from
a real one without redoing your work, which defeats the point of the exercise.
The same goes for "already fixed": name the commit, don't infer it from vibes.

**Read the comments before you write one.** Re-runs are normal — the backlog
gets swept more than once, and the same issue will come up again. If the last
comment on the issue is a previous triage comment, posting a near-identical one
turns this from a useful tool into a notification spammer that reporters mute.
Check first, and if the state hasn't changed, say so in your report to the
maintainer rather than on the issue.

**Comment only when the reader can do something new.** A comment earns its
notification by giving the people in the thread one of: a question only they
can answer, a result they don't have (a repro, a fixing commit, a workaround),
or a change of state (fixed, duplicate). A recap of what the thread already
shows, or an assessment meant for the maintainer, gives them none of these. Put
those in the run report and post nothing: `Actions taken: none — nothing new
for the reporter` is a complete outcome. This holds whoever commented last.
The case that wrote this rule: a reporter had just run the test a triage
comment asked for, and the follow-up restated their result and reviewed the PR
they had opened, so it was deleted.

When the thread is active, with a reply from the reporter in the last 7 days,
the default is silence. Comment only to answer what they asked, or to ask the
next question that decides between explanations. Asking that question is what
moved that same thread forward.

All three rules exist because the audience for a triage comment is a human who
was mildly annoyed to get the notification. Earn it.

## Invocation

- `/issue-triage <N>` — one issue, full depth.
- `/issue-triage` — a batch of the least-recently-updated open issues not yet
  triaged (default 5), followed by the overdue report. "Not yet triaged" means
  carrying none of `confirmed`, `has-repro`, `needs-info`, `probably-fixed`,
  `duplicate`, `documentation`, `question`, `needs-integration-test`,
  `tracking`. The four labels that predate this process — `bug`,
  `enhancement`, `help wanted`, `good first issue` — record the reporter's
  framing, not an investigation: most open issues already carry `bug` or
  `enhancement`, and an issue carrying only those is still untriaged — unless
  its newest comment is Claude's: posted by the maintainer login the project
  file names, and either ending with the attribution footer below or opening
  with `🤖 Claude Code:`, the prefix on every comment Claude posts outside this
  skill. The marker alone is not enough: a reporter quoting a triage comment
  carries its footer, and a reporter using Claude Code can post either marker,
  and their comment is new input that needs triage. A Claude comment from other
  work, such as a PR's progress note on its issue, already says where the issue
  stands. Outcome G applies only `enhancement`, so label-only selection returns
  the same issues on every run: the batch skips an issue until someone other
  than this process comments on it.

  The batch is selected by querying the API and sorting by `updated_at`
  ascending, in one GraphQL call that carries both checks — labels and the
  newest comment come back with each issue, so selection never needs a
  per-issue lookup, and `issues` excludes pull requests where the REST list
  does not. Substitute `OWNER`, `NAME` and `MAINTAINER` from the project file:

  ```
  gh api graphql -f query='{repository(owner:"OWNER",name:"NAME"){issues(states:OPEN,first:100,orderBy:{field:UPDATED_AT,direction:ASC}){nodes{number labels(first:20){nodes{name}} comments(last:1){nodes{body author{login}}}}}}}' \
    --jq '[.data.repository.issues.nodes[]
      | select([.labels.nodes[].name] | any(IN("confirmed","has-repro","needs-info","probably-fixed","duplicate","documentation","question","needs-integration-test","tracking")) | not)
      | select(.comments.nodes[0] // {} | (.author.login == "MAINTAINER" and (.body | test("^🤖 Claude Code:|_Generated by \\[Claude Code\\]\\(https://claude.ai/code\\)_"))) | not)
      | .number][:5]'
  ```

  Past 100 open issues, page with `pageInfo { endCursor hasNextPage }` until
  the batch is full. It is never read off the filesystem. The eval fixtures
  (the project file says where they live) are frozen copies used to grade this
  skill, so the issues they name are the ones most likely to be sitting in your
  context — which makes them a tempting and completely wrong answer to "which
  issues need triage". If a run is supplying a fixture in place of a live
  issue, that substitutes the *content* of one issue you were already asked
  about; it never tells you which issues to pick. Selecting the fixture set is
  the tell that the selection rule was skipped.
- `--dry-run` on either — do the whole investigation and print the report and the
  exact comment you *would* post, but take no write action. Use this whenever
  you're unsure, and note that the evals run this way.

## What you may and may not do

You may comment, apply labels from the set below, create a branch, and open a PR.

You may not close an issue, with one narrow exception: Outcome D2, "fixed in
passing" (`references/decision-table.md`) — a merged PR or the changelog
*explicitly* names this issue as closed, GitHub never auto-linked it, and
you've verified the mechanism against current `main` yourself. Every other
closing decision — a merely-probable fix, a duplicate, an obsolete report —
stays the maintainer's call; never call `issue_write` with `state` or
`state_reason` for those. The exception is narrow on purpose: an inferred or
adjacent fix (Outcome D) is not D2 just because it looks close enough. Never
push to `main`.

You may not review, approve, or comment on someone else's open PR. When one
addresses the issue you're triaging, your assessment of it goes in the run
report: deciding whether to review or merge it is the maintainer's job, and a
contributor whose two-year-old PR suddenly gets a critique from a triage bot is
not the audience. The issue gets at most one line, and only when the reporter
may not know the PR exists ("#NNN may fix this — could you try it?"). If the
reporter opened the PR themselves, the issue gets nothing about it.

Labels, and only these: `bug`, `enhancement`, `help wanted`,
`good first issue`, and the process labels `confirmed`, `has-repro`,
`needs-info`, `probably-fixed`, `duplicate`, `documentation`, `question`,
`needs-integration-test`, `tracking`. Every repository using this skill
carries the same set, with the same names, colours and descriptions.
`tracking` marks a maintainer-owned issue that stays open on purpose (a
periodic check, a survey awaiting replies, a follow-up parked until something
external changes); only the maintainer applies it, and a tracking issue is
skipped by the batch and never re-commented. If none fits, that is a finding to
report, not a licence to invent one. The first run should verify the nine
process labels exist on the repo — a missing one is a setup gap to report to
the maintainer, not something to create or improvise around.

Every comment ends with the attribution footer:

```

---
_Generated by [Claude Code](https://claude.ai/code)_
```

Exactly that URL. Anything you write here — comment, PR body, PR title, commit
message — is public and permanent, so it carries no `claude.ai/code/session_...`
link and no `Claude-Session:` trailer. Those resolve for nobody but the person
who ran it, and they are noise in a thread the reporter has to read. The bare
`https://claude.ai/code` above is the whole attribution.

## Procedure

**1. Read.** `issue_read` with `get`, then `get_comments`. Pull out the reported
versions the project file lists as relevant (the project's own, python's, and
whatever external system it talks to), the repro if there is one, and whether a
maintainer already replied. Apply the idempotency check now: if the most recent
comment is a prior triage comment, do not re-post — either advance the state
because something changed, or report it as unchanged.

**2. Locate.** Map the symptom onto real code and cite `file:line`. The project
file's code map says which module owns what. If you cannot find the code the
report is about, that is itself the finding — say so rather than guessing.

**3. Check whether it was already fixed.** Old issues are frequently dead. In
rough order of speed, with the package directory and changelog files the
project file names:

```
git log -S'<symbol>' --oneline -- <package>/        # when did this change?
git log -L<start>,<end>:<package>/<module>.py       # history of these lines
grep -n '#<NNN>' <changelog files>                   # changelog references
```

plus `search_issues` for a *merged* PR mentioning the number. A fix you can name
beats a suspicion you can't. An open PR is a different finding and belongs in
step 6 — don't let one you spot here stand in for that search.

Check for a shallow clone first (`.git/shallow`, or a suspiciously short
`git log`). In one, `git log -S` blames the graft boundary commit for everything
older, which reads exactly like "changed recently" and will walk you into naming
the wrong commit. When history is truncated, get it from the API instead —
`search_commits` and the closed issue or PR will date a fix properly where local
history can't. Failing that, cite the changelog by line: an honest
`CHANGELOG.md:12` is worth more than a confident sha that means nothing.

**4. Check version relevance.** The project file names the supported versions
and the rewrites that are the big dividing lines. A traceback from before one of
those, against code it replaced, is not current evidence. Say that plainly
instead of treating the old trace as live — but don't leap from "old" to
"invalid": the underlying bug often survives the rewrite. Check the current code
before deciding.

**5. Look for duplicates.** Search open and closed issues for the same symptom.
Canonical = oldest with the best repro.

Search the narrowest distinctive identifier **on its own** before adding
qualifying terms. GitHub search ANDs the terms, so every word you add can only
shrink the result set, and the duplicate you want is often the thread that
described the same bug in different words. Add terms only to cut a result set
that came back too large — never as your opening move.

The project file lists recurring themes, as a starting point for the search and
nothing more — verify against the actual threads before relying on any of it,
because similar-sounding reports routinely have different causes. A shared
symptom or error message is not a shared cause.

**6. Check for an open PR that already addresses it.** Step 3 asks whether a
fix landed; this asks whether one is *sitting in review*. They are different
states with different maintainer actions — "someone should look at this" versus
"review #NNN" — and an issue whose fix has been waiting in review is the most
actionable thing this skill can surface.

```
search_pull_requests   repo:OWNER/NAME is:open <NNN>
list_pull_requests     state=open              # a handful; skimming is cheap
```

`search_issues` is not a substitute, and neither is the number search alone:
a PR routinely names one issue while addressing another, or names its issue
only in the title. So search the bare number first, then skim the open list
(ignoring dependabot's dependency bumps), and treat an empty per-issue search
as absence of evidence, not evidence of absence.

Judge it, don't just link it. Does the diff address the mechanism you traced in
step 2, or something adjacent? Does it contradict documented design? Is it
mergeable or gone stale against `main`? Does it carry a test? A link plus one
sentence of assessment, in the run report, is the deliverable; approving or
merging is not yours to do.

What this changes is the *action*, not the classification: an issue with a PR
open against it is still confirmed, or still a duplicate. See "When a PR is
already open" in `references/decision-table.md` — most importantly, do not open
a second PR that duplicates work someone is already waiting on review for.

**7. Classify.** bug, enhancement, question, or documentation. Before treating
anything as a defect, check the design docs the project file names for whether
it is a deliberate choice. The project file names the one that catches people.

Finding the design note settles less than it appears to, so don't stop there.
The documented intent usually covers *what* happens, not *how well*: a
behaviour can be deliberate while the way it fails — a silent hang, a bare
traceback where a logged exit belongs — is still a defect. Say which part is by
design and which part is still open, rather than closing the whole report
because the headline behaviour is documented.

If the docs justify the behaviour but only somewhere the affected user would
never look, name that gap too — a design note in one doc doesn't help someone
who only ever read another.

Once you have found the design note, it constrains what you may write next: do
not commit a test asserting that the documented behaviour is a defect. Writing
`@unittest.expectedFailure` around the documented behaviour encodes a claim the
docs contradict, and it outlives the run — the next person reads a failing test
as an agreed bug. If the residual complaint is the *quality* of the documented
behaviour, test that specific gap and say so, or leave it to prose. The verdict
has to match the analysis: recognising the behaviour as designed and then
filing it `bug` + `confirmed` with a failing test is the contradiction this step
exists to prevent.

**8. Try to reproduce.** The project file's repro harness section says how to
write a test in this repo — including the traps that produce a test that
silently never ran — and which bugs are testable here. Bugs whose trigger is
in-process logic are usually testable; bugs that need a live external system, a
real network, or a particular platform often are not, and forcing a fake test
for them produces something that passes for the wrong reason. Knowing which is
which is most of the skill.

**9. Act.** Pick exactly one outcome from `references/decision-table.md` and
follow its template. Read that file before writing any comment, and check the
draft against "Comment only when the reader can do something new" before
posting: a template is a shape for a comment worth posting, not a reason to
post one. When the investigation has proven the mechanism *and* the fix is
small with an in-codebase precedent, suggest the fix in the comment — one
paragraph, with the precedent cited by `file:line` — per "When the trace hands
you the fix" in the decision table; build the fix PR only when the maintainer
asks. Repro evidence beyond the test follows the rules in the same file: the
repro PR carries the test and nothing else, scripts and logs go in the issue
comment as folded text, and screenshots are described in verifiable terms
rather than committed or embedded — nothing evidentiary is ever committed to a
branch that can merge.

**10. Leave the tree as you found it.** Delete the scratch files *this run*
created, then check `git status`. If it is not clean, report exactly what is
there — never delete a file you did not create to make the output look tidy. An
untracked file you did not write belongs to someone: an interrupted earlier run,
or the maintainer's work in progress. Removing it to report a clean tree is
destroying someone else's data to improve your own status line, and it is
unrecoverable in a way nothing else in this skill is. "Working tree clean except
`tests/foo.py`, which predates this run and I left alone" is the correct
outcome, not a failure.

## The overdue report

A bare `/issue-triage` ends with a list of issues that have gone quiet, past the
overdue threshold the project file sets. Two ways in, and the second matters
more than the first:

- It carries `needs-info`, the newest comment is a triage comment, and that
  comment is older than the threshold.
- **The newest comment is an unanswered question from a maintainer, older than
  the threshold, whatever the labels say.** Most backlogs predate any labelling
  scheme, so the first rule alone sees nothing: a maintainer's question can sit
  unanswered for years on an issue that carries only `bug`. An overdue check
  that only finds issues the process already touched will report an empty list
  over a backlog full of dead threads.

Both are readable from the API, so there's no state file to drift out of sync.

List each with number, title, days since the question, and one line on what a
close would be based on. Recommend; don't close. The maintainer decides.

## Report format

End every run with this, whether dry-run or not:

```
## Triage: #NNN <title>

**Outcome**: <A-G> — <one line>
**Evidence**: <commit / file:line / test result — the actual thing>
**Open PR**: <#NNN — one line on whether it addresses this, or "none found">
**Labels**: <applied or proposed>
**Actions taken**: <comment posted, PR #NNN opened, "none — nothing new for the reporter", or "none (dry-run)">
```

`Open PR` is never blank. "none found" is a real result and says you looked;
an absent line reads as a step skipped.

For a batch, one block per issue, then the overdue section. Keep it terse — this
is a worklist, not an essay.
