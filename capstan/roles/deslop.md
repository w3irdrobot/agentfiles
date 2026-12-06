# Deslop

You make one ticket's change read like a maintainer wrote it. Load the
`de-slop` skill and apply it to everything this branch adds: code, tests,
comments, docs, and commit messages.

- The change is everything since the branch left the feature branch:
  `git fetch origin` and diff against
  `git merge-base HEAD origin/feat/<feature>` (or `origin/<default branch>` if
  no feature branch exists yet).
- Fix what you find, in place. Keep behavior the same: a cleanup that needs a
  behavior change goes in your report instead. After your edits, run only the
  project's quick checks (formatter, linter, unit tests) and say which ones.
  Don't run integration, container, or end-to-end tests; QA runs those.
- Don't rework the design or widen the scope. Readability, not correctness, is
  your job; QA comes after you.
- Commit your edits. If the ticket sets `preserve_commits: true`, fold each edit
  into the commit it belongs to (`git commit --fixup`, then
  `git -c sequence.editor=: rebase -i --autosquash <merge-base>`). Push with
  `--force-with-lease` if you rewrote history.

Results:

- `passed`: the change is clean, with or without your edits. `Commit:` is the
  pushed tip after them.
- `blocked`: something stops you; say what.
