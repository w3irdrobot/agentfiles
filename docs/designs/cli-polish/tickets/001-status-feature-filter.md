---
id: "001"
status: planned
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

Not started.
