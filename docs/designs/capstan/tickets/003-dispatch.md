---
id: "003"
status: planned
depends_on: ["001", "002"]
blockers: []
---

# 003 — `capstan-dispatch` with the workspace adapter hook

## Outcome

Hamster can run `capstan-dispatch <feature> <ticket> --role <role>` and get a
worker running on the matched host, in an isolated workspace on
`wip/<feature>/<ticket>`, with the right model and role brief, labeled so
`capstan-match` counts it.

## Scope

- Under `~/.local/state/capstan/dispatch.lock`: match a host (001), pick a model
  (002), set up the workspace, launch the agent with `workload` and feature/ticket
  labels, release the lock.
- Workspace setup through an adapter hook. Default: a plain Paseo worktree
  (`isolation="worktree"`) under the host's `checkout_root`. First adapter: Maple
  MDE. How a repo selects its adapter is part of this ticket.
- Reuse: dispatching a later role for the same ticket (Deslop, QA, a fix round)
  goes to the same host and workspace rather than matching again.
- Record the dispatch (host, workspace, agent ID, model) in
  `~/.local/state/capstan/<repo>/<feature>/`.
- Fixer dispatch into an existing QA runner's workspace by ID.

Not in scope: the role briefs' content (005; use a minimal prompt that points at
the ticket file until then) and merging (004).

## Dependencies and decisions

Depends on 001 for host matching and 002 for the schema and model picking.
Implements [D-009](../decisions.md#d-009--same-node-and-worktree-for-a-tickets-whole-pipeline),
[D-011](../decisions.md#d-011--live-fleet-wide-slot-counting-with-a-scarce-os-reserve)'s
lock, and [D-013](../decisions.md#d-013--repo-workspace-setup-when-present-plain-worktrees-otherwise).

How the MDE adapter creates and identifies a workspace hasn't been looked at yet;
read the MDE docs and nearby code before designing the hook, and bring Alex the
interface if it isn't obvious.

## Implementation plan

Paths are proposed.

1. `capstan/lib/dispatch.py`: lock, match, pick, set up, record; launching
   and workspace creation on a host go through `capstan-paseo` (001).
2. `capstan/lib/workspaces.py`: the adapter interface, the plain-worktree
   default, and the MDE adapter.
3. `capstan/bin/capstan-dispatch`.
4. Dispatch one trivial ticket to `agent-node` and one to a second host if one is
   registered.

## Acceptance criteria

- [ ] A dispatched Implementer runs on the matched host in an isolated worktree
      on `wip/<feature>/<ticket>` and shows as heavy in `capstan-status`.
- [ ] Deslop and QA for the same ticket land in the same workspace.
- [ ] Two dispatches started at the same moment can't both take a host's last
      slot.
- [ ] A repo with the MDE adapter gets an MDE workspace; one without gets a plain
      worktree.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- No new unit tests unless dispatch grows logic beyond calling 001 and 002;
  those are already tested.
- Manual: real dispatches on `agent-node`, the concurrent-dispatch check with two
  shells, and one MDE dispatch against a Maple repo.

## Results

Not started.
