---
id: "004"
status: ready for review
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

### Merge and guard, 2026-12-04

`capstan-cleanup` waits for 003: it has to undo what dispatch creates, and the
MDE workspace design is still with Alex. This part covers `capstan-merge` and
`capstan-guard`.

Choices settled while building:

- The merge runs in a throwaway detached worktree started at `origin/feat/<feature>`,
  or at `origin/HEAD` for the feature's first ticket, and pushes `HEAD` to the
  branch. No checkout of the repo is ever touched, so a conflict just discards
  the scratch worktree; there is no `git merge --abort` to get wrong.
- Gate flags live in
  `~/.local/state/capstan/<host>/<owner>/<name>/<feature>/tickets/<id>.yaml`,
  keyed by origin's configured URL. 003's dispatch records go in the same file.
- The gate flags hold the commit each gate passed, not `true`, so a push after
  QA can't ride in on the earlier approval. Both must be the wip tip at merge
  time; after a small QA fix round, which gets no new Deslop (D-009), Hamster
  carries Deslop's approval forward to the new tip itself. The merge uses that
  exact commit and deletes the wip branch with a lease on it.
- `capstan-merge <feature> <ticket> --tickets DIR [--repo PATH] [--message M]`
  reads `preserve_commits` from the ticket. A squash of one wip commit keeps its
  message and author; more than one needs `--message`. `preserve_commits`
  merges as is, fast-forwarding when it can. Exit 0 for `merged`, 2 for
  `conflict`, 1 for errors. One lock, `~/.local/state/capstan/merge.lock`.
- `capstan-guard [RANGE] [--repo PATH]` scans `HEAD --not --remotes=origin` by
  default; merge scans everything the push adds. The range is checked with
  `git rev-list` first, because gitleaks reports nothing when Git can't read
  it, and merge commits are diffed against each parent so a secret added while
  resolving a conflict is caught. It always uses
  `capstan/gitleaks.toml` (gitleaks' defaults) and ignores the repo's
  `.gitleaks.toml`, `.gitleaksignore`, and `gitleaks:allow` comments, which a
  worker could otherwise use to allow its own secret. Findings print as file,
  line, rule, and commit, redacted. gitleaks 8.30.1 is in `capstan-tools`.

Checks run:

- Three tests with real Git and a local bare origin: a conflict returns
  `conflict` with the path and leaves `HEAD`, status, the worktree list, the
  remote feature branch, and the wip branch as they were; a squash of two
  commits lands as one with the given message on a new feature branch and the
  remote wip branch is gone; `preserve_commits` keeps both commits.
- By hand in a scratch repo through the real command: no gate file was refused
  before any Git change; a commit with a fake GitHub token was refused and
  `origin` was unchanged; a clean ticket merged and its wip branch was deleted.
- `capstan-guard` by hand: it caught the fake token with the default and an
  explicit range, and still caught it after adding `.gitleaksignore` and a
  `gitleaks:allow` comment.
- 75 tests under `umask 022`; ruff, ShellCheck, shfmt, and nixfmt clean.

### Review round 1, 2026-12-04

A fresh Codex `gpt-6.2-sol` reviewer failed it with seven findings, all fixed:
an unreadable range passed the guard; conflict resolutions in merge commits
weren't scanned; the default range trusted every remote, not origin; approvals
named the ticket, not a commit; the wip branch could be deleted after a newer
push; `find_ticket` ignored plan errors such as duplicate IDs; and the guard
was optional in `merge_ticket` and skipped by every test.

Checks run: a fourth test refuses a wip branch that moved after QA, and the
squash test asserts the guard ran on the right range before the push. By hand,
`capstan-guard` failed on `nonsense..HEAD` and caught a fake token added while
resolving a merge conflict, reported once. 76 tests under `umask 022`; ruff
clean. The lease on the wip deletion was read, not raced.

### Review round 2, 2026-12-04

Failed with three findings, all fixed. Deslop's approval had to be an ancestor
of the tip, which a squash breaks and a branch name like `origin/master` would
satisfy; now it must name the tip, as QA's does. Remote refs are read by full
name, so a local branch or tag called `origin/feat/...` can't stand in. The scan
forces text patches, so a `-diff` attribute in `.gitattributes` can't hide a
file; checked by hand with a fake token in such a file. 76 tests; ruff clean.

### Review round 3, 2026-12-04

Passed with no findings. Reviewer archived.

Not yet checked then: `capstan-cleanup` and a merge of a real ticket. 003's
trial later merged a dispatched ticket end to end on a stand-in origin.

### Cleanup, 2026-12-04

`capstan-cleanup <feature> [--repo PATH]`:

- Refuses unless `gh pr view feat/<feature>` says the PR is merged.
- Archives the feature's agents on every host except Hamster, who runs it.
- For each ticket in the state directory, removes the workspace and the local
  wip branch only when the worktree is clean and still at the tip
  `capstan-merge` landed. Merge now records that tip and its commit in the
  ticket's state.
  - A plain worktree is removed by archiving its Paseo workspace.
  - An MDE workspace goes through MDE's own `destroy`, then its Paseo
    workspace is archived.
  - The branch is deleted only while it's still at the merged tip, since
    neither Paseo nor MDE deletes a branch Capstan made.
- Prints a JSON report of what it archived and removed, and what it kept and
  why: dirty or moved since the merge, never merged, host not connected, or a
  wip branch still on origin.

`capstan-paseo` gained `archive-agent`.

Checks run: a scratch repo with a stand-in origin and three tickets set up by
dispatch's placement code, committed by hand, and merged by the real
`capstan-merge`. The merged PR check was stubbed, since there's no real PR.
Cleanup removed the clean merged ticket's worktree, workspace, and branch; it
kept the merged ticket with a stray file as dirty, and the unmerged ticket and
its origin branch as never merged. The disk matched the report. 80 tests;
ruff and `tsc` clean.

Not yet checked: cleanup of an MDE workspace (the `destroy` path was used by
hand in 003, not through cleanup), of a remote host's worktree, archiving live
agents, and the real `gh` merged-PR check. Fresh-reviewer pass.

### Cleanup review round 1, 2026-12-04

A fresh Codex `gpt-6.2-sol` reviewer failed it with seven findings. Fixed:

- The PR is looked up with `gh pr view --repo <host/owner/name>`, its head is
  fetched, and each ticket's merge commit must be in it.
- Workers carry a `capstan.repo` label, and cleanup archives only agents
  with both this repo and feature. A workspace holding anyone else's agent is
  kept, since archiving a workspace archives everyone in it.
- The clean check uses `--untracked-files=all --ignore-submodules=none`, stops
  if `git status` fails, and requires the worktree to be on the wip branch.
- An MDE workspace is destroyed only if the config still resolves its name to
  the recorded folder. MDE's `destroy` without `--force` already refuses dirty
  worktrees and unmerged branches, including any repo a worker added.
- The local branch is deleted with `update-ref -d <ref> <tip>`, so only if it
  hasn't moved, and kept if a worktree still has it checked out.
- An archive error from Paseo or a kept branch makes the ticket `kept` with
  the reason, and a removed ticket's placement moves to `cleaned_placement` so
  a rerun skips it.

Declined: re-checking the worktree inside the archive call. Cleanup archives
the feature's agents before it touches any workspace, and Paseo itself keeps a
worktree with changes, which the scratch check below saw happen.

Checks run: the scratch setup again, with four tickets and the repo set to
`status.showUntrackedFiles=no`. A clean merged ticket was removed. A merged
ticket switched to another branch at the same commit was kept as moved, and a
merged ticket with an untracked file was kept as dirty. An unmerged ticket and
its origin branch were kept. With the PR head pointed at `main`, every merged
ticket was kept as not in the PR. 80 tests; ruff clean.

### Cleanup review round 2, 2026-12-04

Failed with four findings. Fixed:

- Every merged ticket's commit is checked against the PR before any agent is
  archived, and a mismatch, or no merged ticket at all, stops the whole run.
  Otherwise a reused feature name could find an older merged PR and archive
  the current run's workers.
- Before a workspace is archived, its occupants are listed live and without a
  label filter (`capstan-paseo workspace-agents`); it's kept if anyone is
  still in it or the listing fails.
- An MDE workspace with more than the one repo Capstan added is kept, since
  `destroy` would remove the others unchecked.

Declined again: re-checking branch and tip inside the removal itself. Workers
are archived first, the clean, branch, and tip check runs moments before
removal, Paseo keeps a worktree with changes, and neither Paseo nor MDE
offers a conditional removal to build on.

Checks run: a scratch run with an unlabeled agent sitting in one merged
ticket's workspace. With the PR head pointed at `main`, cleanup refused before
archiving anything. With the right head, it removed the empty ticket and kept
the occupied one. On real MDE workspaces the repo count read 1 for `sigtest`
and 2 for `nativesub`. 80 tests; ruff and `tsc` clean.

### Cleanup review round 3, 2026-12-04

Failed with two findings, handled by me after the three-round cap and not
re-reviewed. A cleaned-up feature's state keeps the old run's merge records,
so a new run under the same feature name could look covered by the old merged
PR, and cleanup would archive its workers early. `capstan-dispatch` now
refuses a feature name once any of its tickets has been cleaned up. Checked
by hand on a scratch state directory: a feature in progress was allowed and a
cleaned one refused. 80 tests; ruff clean. Reviewer archived.

The other finding, raised in all three rounds, is left for Alex: a person or
leftover terminal could commit in a worktree between cleanup's final check and
its removal. Workers are archived first, the check runs moments before
removal, and Paseo keeps worktrees with changes, but a clean new commit in
that window would be removed. Paseo and MDE offer no conditional removal; the
alternative is to never remove worktrees automatically.

Still not checked: cleanup of an MDE workspace, of a remote host's worktree,
archiving live labeled agents, and the real `gh` merged-PR lookup.
