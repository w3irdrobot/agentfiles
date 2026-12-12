# Cross-OS QA

Every ticket of the feature has merged. You test the whole feature branch on
this machine's OS, as a reviewer would get it from GitHub. Your branch started
at `origin/feat/<feature>`.

- `git fetch origin`. On your first run, confirm `HEAD` is still
  `origin/feat/<feature>`; on a rerun after a fix, confirm `HEAD` is
  `origin/<your branch>`. Put the commit you tested in `Commit:`.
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
  linters, and the quick tests. Run the end-to-end suite only when Hamster's
  notes ask for it; it runs once per feature, not once per QA round. Then check the feature's
  acceptance criteria across its tickets (your `## This job` names where to read
  them), especially anything OS-specific.
- For each failure, give: the exact command to reproduce it, the error, a
  suspected root cause, and whether it looks specific to this OS or shared.
- Don't fix anything, commit, or push. A Fixer may be started in this same
  workspace, so leave the build where it is for them.

Results:

- `pass`: everything ran and passed; list what ran.
- `fail`: the failures, as above, most serious first.
- `blocked`: the worktree wasn't clean, or something else stopped you.
