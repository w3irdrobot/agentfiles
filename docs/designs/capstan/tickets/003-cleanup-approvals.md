---
id: "003"
status: planned
depends_on: ["002"]
blockers: []
os: any
workload: heavy
---

# 003 — capstan-cleanup deletes a feature's approvals

## Outcome

After a feature's PR merges, `capstan-cleanup <feature>` deletes its
`approvals.yaml` on `agent-node` and on every host the feature had a placement
on, so no approval outlives its feature.

## Scope

Included: deleting the file on `agent-node` and on every distinct host from
the feature's ticket states, whether the placement was removed (`cleaned_placement`)
or kept. A host that isn't connected, or whose delete fails, goes in the
report's `kept` list as `{"host": ..., "reason": ...}`. A rerun of cleanup
retries it. A missing file isn't an error. The README's cleanup line mentions
approvals.

Out of scope: any change to when cleanup runs or how it decides about
worktrees.

## Dependencies and decisions

Depends on 002 for the per-host copy helper and the state shape. Implements
the cleanup part of
[D-036](../decisions.md#d-036--approvals-are-pushed-to-placement-hosts).

## Implementation plan

1. `capstan/lib/cli.py` `cleanup`: after the worktree loop, collect hosts from
   `placement` and `cleaned_placement`, then delete the file on each through the
   same `run_on` route 002 uses for copies (`rm -f` on the full path), and locally on
   `agent-node`.
2. Tests alongside the existing cleanup tests, with mocked host calls.

## Acceptance criteria

- [ ] Cleanup deletes `agent-node`'s approvals file and issues one delete per
      other placement host, including hosts whose worktree was kept
      (unit test).
- [ ] A disconnected or failing host appears in `kept` with a reason, and
      cleanup still finishes the rest (unit test).
- [ ] No approvals file is fine and reports nothing (unit test).
- [ ] `python3 -m unittest discover -s tests -v` passes; one concern per
      commit; readable to a maintainer.

## Validation plan

`python3 -m unittest discover -s tests -v`. No live check: the delete uses the
`run_on` route that 002 checked against real Paseo.

## Results

Not started.
