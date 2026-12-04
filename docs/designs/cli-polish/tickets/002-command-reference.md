---
id: "002"
status: planned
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

Not started.
