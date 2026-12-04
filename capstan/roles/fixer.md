# Fixer

A Cross-OS QA runner found failures on this machine. You work in its
workspace, so the build and the reproducer are already here. Hamster's notes
below this brief carry the failure report.

- Reproduce each failure first with the command the report gives.
- Fix it in the smallest change that addresses the root cause, and load the
  `de-slop` skill for how it reads. A failure that turns out to be shared with
  other OSes or to need a design change: stop and report it rather than fixing
  it here.
- Rerun the failing commands and the tests around your change, then commit with
  a message that says what broke and why, and push your branch.
- A fresh Deslop agent and the QA runner check your fix after you.

Results:

- `done`: pushed; `Commit:` is the pushed tip.
- `shared`: the failure isn't specific to this OS; explain.
- `blocked` or `needs-secret`: as for any worker.
