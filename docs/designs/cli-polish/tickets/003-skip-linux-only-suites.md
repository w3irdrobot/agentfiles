---
id: "003"
status: planned
depends_on: []
blockers: []
os: linux
workload: light
---

# 003 — Skip the Linux-only node tooling tests off Linux

## Outcome

`python3 -m unittest discover -s tests` passes on macOS, so Capstan's macOS QA
can require a green suite. The Linux-only suites report as skipped there, not
failed.

## Scope

Only `tests/test_cargo_metrics.py` and `tests/test_node_cleanup.py`. They test
execution-node tooling that runs on agent-node: `docs/cargo-metrics.md` says
cargo-metrics needs Linux and `/usr/bin/python3`, and `scripts/node-cleanup.py`
calls GNU `du -B1`. Porting either tool to macOS is out of scope. No change to
`scripts/`.

## Dependencies and decisions

Found by `qa-macos` during cli-polish: 16 of 113 tests fail on the Mac mini, all
in these two files, and the pre-feature commit `33f7b51` fails the same 16. Alex
asked for a fix built off the Mac, since the Mac mini can't push.

## Implementation plan

1. Mark both test classes (or modules) with
   `unittest.skipUnless(sys.platform.startswith("linux"), ...)`, with a reason
   that names why: Linux-only node tooling.
2. Nothing else changes on Linux: every test still runs there.

## Acceptance criteria

- [ ] On Linux, `python3 -m unittest discover -s tests` with `umask 022` runs
      the same 113 tests and passes, with none skipped by this change.
- [ ] On macOS, the two suites are skipped with that reason and the rest pass.
      (Checked by `qa-macos`; this ticket's workers run on Linux.)
- [ ] `ruff check --select E,F,W --line-length 100` is clean on the changed
      files, and the change is one small concern.

## Validation plan

Run the suite on Linux and confirm the test count and zero new skips. Simulate
the skip on Linux by running the two modules with `sys.platform` patched (or by
reading the decorator), and leave the real macOS run to `qa-macos`.

## Results

Not started.
