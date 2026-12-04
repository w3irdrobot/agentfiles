# Capstan tickets

The build plan for [Capstan](../design.md), in the order agreed in
[D-016](../decisions.md#d-016--five-ticket-build-order). Tickets use
`design-workflow`'s slice metadata contract; each file's frontmatter is canonical
over this list. This is the agreed plan, but planning doesn't authorize
implementation: each ticket starts on Alex's go-ahead.

These tickets are built the old way, with `design-workflow`/`program-pm`, since
Capstan can't run itself until 005.

1. [001 — Paseo fleet spike, host tooling, and handoff](001-fleet-spike-and-handoff.md)
   — ready for review; Codex review passed after three rounds.
2. [002 — Ticket schema, `capstan-plan`, and the model pool](002-ticket-schema-and-models.md)
   — ready for review; Codex review passed after three rounds.
3. [003 — `capstan-dispatch` with the workspace adapter hook](003-dispatch.md)
   — ready for review; Codex review failed three rounds, last two findings fixed
     after the cap.
4. [004 — `capstan-merge` and `capstan-cleanup`](004-merge-and-cleanup.md)
   — ready for review; merge and guard passed Codex review; cleanup failed three
     rounds, last findings handled after the cap.
5. [005 — Architect and Hamster skills, `capstan-sync`, and an end-to-end trial](005-architect-hamster-and-trial.md)
   — checks pending; trial `cli-polish` ran end to end (PR #4); two-host
     tickets and a live `capstan-sync --pull` still unchecked.

003 and 004 can run in parallel once 002 is done.

## Current state

Docs committed on `feat/capstan` in
`/home/w3irdrobot/projects/.paseo-worktrees/1cwu26to/capstan` (local, not
pushed). 001's spike is done; see its Results.
