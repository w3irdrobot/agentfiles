---
id: "004"
status: planned
depends_on: ["002"]
blockers: []
---

# 004 — `capstan-merge` and `capstan-cleanup`

## Outcome

Hamster can land an accepted ticket on `feat/<feature>` with one command that
enforces the gates and never leaves the merge checkout half-merged, and can tear
a feature down after its PR merges.

## Scope

- `capstan-merge <feature> <ticket>`, on `agent-node` under a file lock:
  1. Refuse unless Hamster's state for the ticket has `deslop_passed` and
     `qa_passed`.
  2. Fetch `wip/<feature>/<ticket>`, squash to one commit (or keep its commits
     with `preserve_commits: true`) onto `feat/<feature>`.
  3. On conflict, `git merge --abort` and print `{"result": "conflict", ...}`
     with the conflicting paths.
  4. Run the pre-push guard, push `feat/<feature>`, delete the remote `wip/`
     branch, print `{"result": "merged", "commit": ...}`.
- The pre-push guard as its own command so workers run it before pushing
  `wip/` branches too: runs gitleaks over the outgoing commits and refuses the
  push on any finding, or if gitleaks is missing.
- `capstan-cleanup <feature>`: after the PR is merged, archive the feature's
  agents, remove its worktrees across hosts, and delete leftover remote `wip/`
  branches. It reports anything dirty, unpushed, or unknown and leaves it alone.

Not in scope: opening the PR (Alex) and how Hamster decides a ticket passed
(005's role briefs).

## Dependencies and decisions

Depends on 002 for `preserve_commits`. Secrets detection is gitleaks from the
agentfiles flake
([D-018](../decisions.md#d-018--an-agentfiles-flake-supplies-capstans-tools));
this ticket adds it to `capstan-tools`. Secret files are kept out by the global
gitignore ([D-019](../decisions.md#d-019--a-global-gitignore-from-agentfiles)),
which 005 installs. Implements
[D-007](../decisions.md#d-007--one-feature-branch-per-ticket-wip-branches-auto-push-allowed)
and [D-008](../decisions.md#d-008--hamster-is-the-only-writer-to-featfeature).

## Implementation plan

Paths are proposed.

1. `capstan/lib/gitops.py`: squash-merge, abort on conflict, push, delete branch.
2. Add gitleaks to `capstan-tools`; `capstan/bin/capstan-guard` runs it over
   the outgoing range.
3. `capstan/bin/capstan-merge` and `capstan/bin/capstan-cleanup`.
4. `tests/test_capstan_merge.py` against throwaway Git repos with a local bare
   remote, created in the system temp directory.

## Acceptance criteria

- [ ] A conflicting ticket returns `conflict`, and afterward the merge checkout
      has the same `HEAD` and a clean status.
- [ ] A ticket missing either gate flag is refused before any Git change.
- [ ] Checked by hand once: a commit adding a fake secret is refused and
      nothing is pushed.
- [ ] A clean ticket becomes one commit on `feat/<feature>` by default, keeps its
      commits with `preserve_commits: true`, and its remote `wip/` branch is gone.
- [ ] `capstan-cleanup` leaves dirty or unpushed worktrees in place and says so.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- One unit test with real `git` on a throwaway repo: a conflict aborts and
  leaves the checkout clean at the same `HEAD`. Nothing for the guard; that
  would only test gitleaks.
- Manual: merge one real ticket from 003's trial dispatch, then run cleanup on
  that feature.

## Results

Not started.
