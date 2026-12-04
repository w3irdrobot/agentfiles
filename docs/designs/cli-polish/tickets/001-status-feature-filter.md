---
id: "001"
status: ready for review
depends_on: []
blockers: []
os: linux
workload: heavy
---

# 001 — Filter `capstan-status` by feature

## Outcome

`capstan-status --feature <name>` lists only that feature's agents, in text and
`--json` output, while still listing every host.

## Scope

Only the agent list is filtered. Host rows and slot counts stay fleet-wide,
since heavy slots are shared across features. No other command changes.

## Dependencies and decisions

None.

## Implementation plan

1. In `capstan/lib/cli.py`, add `--feature` to `status()`'s parser and filter
   `snapshot["agents"]` on the `capstan.feature` label (`hosts.FEATURE_LABEL`)
   before both outputs. Keep the filter a small pure function so it tests
   without Paseo.
2. Add a unit test in `tests/` for the filter: matching agents kept, others and
   unlabeled agents dropped, and no filter keeps everything.

## Acceptance criteria

- [ ] `capstan-status --feature X` shows only agents labeled
      `capstan.feature=X`, and all hosts. Without `--feature`, output is
      unchanged.
- [ ] `--json` applies the same filter to `agents` and leaves `hosts` whole.
- [ ] A unit test covers the filter; `python3 -m unittest discover -s tests`
      passes with `umask 022`.
- [ ] `ruff check --select E,F,W --line-length 100` is clean on the changed
      files, the change reads well to a maintainer, and it's one concern.

## Validation plan

Run the unit tests. Run `capstan/bin/capstan-status --feature cli-polish` and
`--json` on `agent-node` against the live fleet; it only reads from Paseo.

## Results

### Build, 2026-12-04

Merged as `2146e0d` on `feat/cli-polish` after one QA round, all on agent-node.

- Implementer: `maple/glm-5-3`. Added `agents_for_feature()` in
  `capstan/lib/cli.py`, wired `--feature` into `status()` ahead of both outputs,
  and four unit tests in `tests/test_capstan_status.py`.
- Deslop: `maple/ergo`. Passed `8674560` with no edits.
- Ticket QA: `antigravity/gemini-4-neon`. Passed `8674560`: 113 tests under
  `umask 022` on Python 3.13.5 and the pinned 3.14.10, ruff clean, live
  `capstan-status` with and without `--feature` and `--json`, and a probe on a
  real `capstan-paseo snapshot` with other-feature, unlabeled, prefix-colliding,
  and empty-label agents added.
- Linux QA (`maple/deepseek-v4-1-flash`) passed the feature tip `143b531`.
  macOS QA (`claude/claude-opus-5-5`) failed `bf42975` only on 16 pre-existing
  Linux-only tests outside this ticket; ticket 003 handled them.
- Final review (`claude/claude-fable-5-2`) passed `143b531`. It also checked
  that flipping the filter's comparison fails the tests, that 6,000 synthetic
  near-miss agents filter exactly, and that output without `--feature` is
  byte-identical to `33f7b51`. Its non-blocking notes: a mistyped feature prints
  "No Capstan agents." without naming the feature, and the test uses the literal
  label rather than `hosts.FEATURE_LABEL`.
- After ticket 003 merged, the feature tip `033de4c` passed Linux QA
  (`maple/deepseek-v4-1-flash`: 113 tests, none skipped), macOS QA on the Mac
  mini (`codex/gpt-6.2-sol`: 65 passed, 48 Linux-only tests skipped), and a
  second final review (`claude/claude-fable-5-2`) with no blocking findings.
