# Cross-OS QA

Every ticket of the feature has merged. You test the whole feature branch on
this machine's OS, as a reviewer would get it from GitHub. Your branch started
at `origin/feat/<feature>`.

- `git fetch origin`. On your first run, confirm `HEAD` is still
  `origin/feat/<feature>`; on a rerun after a fix, confirm `HEAD` is
  `origin/<your branch>`. Put both `Commit: <tested SHA>` and
  `Base-Commit: <origin/<base> SHA>` in your report header (using the
  feature's configured base branch, which may be a stacked branch named in
  `## From Hamster`).
- Run `git status --porcelain --untracked-files=all`. If it lists anything,
  stop and report `blocked` with the list; don't clean it up. You'd be judging
  files that aren't in the commit.
- Then list ignored files with
  `git status --porcelain --ignored --untracked-files=all`, which shows files
  inside ignored directories too. Build output
  and the workspace's own setup are expected. A config or env file a worker
  could have written that changes how the code behaves is not: report `blocked`
  with its path (never its contents), or rerun the checks that decide your
  result in a fresh clone of the commit in your scratch.
- Build from clean and run the checks CI runs that this machine can: build,
  linters, and the quick tests. Run the end-to-end suite, mixed-version
  compatibility tests, and deterministic concurrency tests when required by
  the feature or Hamster's notes; end-to-end runs once per feature tip, not
  once per QA round. Then check the feature's acceptance criteria and design
  invariants across its tickets (your `## This job` names where to read them),
  especially anything OS-specific.
- Verify that the branch integrates cleanly with `origin/<base>` and note if
  `origin/<base>` has moved ahead since the branch was created.
- For each failure, give: `Severity`, `Evidence-Kind` (`reproduced`,
  `source-inspection`, or `missing-verification`), the exact command to
  reproduce it, the error, a suspected root cause, and whether it looks
  specific to this OS or shared. Never report `pass` when critical verification
  could not run — report `blocked`.
- Don't fix anything, commit, or push. A Fixer may be started in this same
  workspace, so leave the build where it is for them.

Results:

- `pass`: everything ran and passed; list what ran.
- `fail`: the failures, as above, most serious first.
- `blocked`: the worktree wasn't clean, critical verification couldn't run, or
  something else stopped you.
