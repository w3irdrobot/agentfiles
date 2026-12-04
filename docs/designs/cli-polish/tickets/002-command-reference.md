---
id: "002"
status: ready for review
depends_on: []
blockers: []
os: linux
workload: light
---

# 002 — A Capstan command reference

## Outcome

`capstan/README.md` lists every `capstan-*` command with one line on what it
does, in the order a feature uses them, so nobody has to read `cli.py` to find
one.

## Scope

Docs only: a new `capstan/README.md`, and a link to it from the root
`README.md`'s Capstan section. No code changes.

## Dependencies and decisions

None. The commands are in `capstan/bin/` and `COMMANDS` in
`capstan/lib/cli.py`; `capstan-paseo` and `capstan-sync` are separate (the
TypeScript helper and `link.py`).

## Implementation plan

1. Write `capstan/README.md`: a two-sentence intro linking
   `docs/designs/capstan/design.md`, then the commands grouped as setup
   (`capstan-sync`, `capstan-host-add`), planning (`capstan-plan`,
   `capstan-handoff`), running (`capstan-status`, `capstan-match`,
   `capstan-model`, `capstan-dispatch`, `capstan-gate`, `capstan-guard`,
   `capstan-merge`), and finishing (`capstan-cleanup`), plus `capstan-paseo`.
   Each gets one line, checked against its `--help`.
2. Link it from the root `README.md`'s Capstan section.

## Acceptance criteria

- [ ] Every entry in `capstan/bin/` except `capstan-command`, and
      `capstan-sync`, appears exactly once, and each description matches the
      command's `--help` or its code.
- [ ] The root README links to it, and every link in the new file resolves.
- [ ] It reads like the rest of the repo's docs: short, direct, American
      English.

## Validation plan

Compare the list with `ls capstan/bin` and each command's `--help`
(`capstan/bin/capstan-<name> --help`). Check the links resolve in the checkout.

## Results

### Build, 2026-12-04

Merged as `143b531` on `feat/cli-polish` after one QA round, all on agent-node.

- Implementer: `maple/inkling-2-small`. Wrote `capstan/README.md` and linked it
  from the root `README.md`.
- Deslop: `maple/ergo`. Passed `4a5c197` after tightening the intro and two
  descriptions and restoring a word the Implementer had dropped from the root
  README.
- Ticket QA: `maple/glm-5-3-flash`. Passed `4a5c197`: all 13 commands appear
  once, each line matches `--help` or the code, and both links resolve.
- Linux QA (`maple/deepseek-v4-1-flash`) passed the feature tip `143b531`;
  macOS QA was skipped for this trial. Final review
  (`claude/claude-fable-5-2`) passed `143b531` with no findings on this ticket.
