---
id: "003"
status: ready for review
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

### Build, 2026-12-04

Merged as `033de4c` on `feat/cli-polish` after one QA round, all on agent-node.

- Implementer: `antigravity/gemini-4-neon`. Marked `CargoMetricsTests` and
  `NodeCleanupTests` with `skipUnless(sys.platform.startswith("linux"), ...)`
  and wrapped the nine lines in those files that ruff flagged as too long, so
  the lint criterion holds.
- Deslop: `codex/gpt-6-luna`. Passed `7b5b9ec` with no edits.
- Ticket QA: `maple/inkling-2-small`. Passed `7b5b9ec`: 113 tests on Linux with
  none skipped, and with `sys.platform` patched to `darwin`, 48 skipped (17
  cargo-metrics, 31 node-cleanup) and the rest passing. Skipping whole classes
  also skips 32 tests that happen to pass on macOS, which this ticket intended,
  since they test Linux-only tools.
- macOS QA on the Mac mini (`codex/gpt-6.2-sol`) passed `033de4c`: 65 passed
  and 48 skipped. Linux QA (`maple/deepseek-v4-1-flash`) and the second final
  review (`claude/claude-fable-5-2`) also passed `033de4c`.
