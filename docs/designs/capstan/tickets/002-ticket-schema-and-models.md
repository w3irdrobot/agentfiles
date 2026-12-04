---
id: "002"
status: planned
depends_on: ["001"]
blockers: []
---

# 002 — Ticket schema, `capstan-plan`, and the model pool

## Outcome

`capstan-plan <tickets-dir>` validates a ticket plan and tells Hamster which
tickets are available, and Capstan can pick a model for any role on a given host
that respects the pool, the host's providers, and family diversity.

## Scope

- The ticket schema: `design-workflow`'s four slice fields (`id`, `status`, `depends_on`, `blockers`) unchanged, plus
  optional Capstan fields. Proposed:
  `os` (`any`, `linux`, `macos`; default `any`), `workload` (`heavy` or `light`;
  default `heavy`), and `preserve_commits` (default `false`). Documented in
  `capstan/tickets.md` or the `capstan-hamster` skill's references.
- `capstan-plan <dir> [--json]`: report plan errors (missing references,
  duplicate IDs, cycles, invalid fields) and list available tickets using the
  existing rule: `planned`, no blockers, every dependency `done`.
- `capstan/models.yaml` with the pool from
  [D-012](../decisions.md#d-012--model-pool-per-role) and the exclusions.
- A `pick_model(role, host_providers, avoid_families)` function and a small CLI
  for Hamster to call. It drops `thinkingOptionId` for models flagged as not
  supporting it.

Not in scope: storing gate flags such as `qa_passed` (Hamster's runtime state,
004 reads it) and dispatching anything (003).

## Dependencies and decisions

Depends on 001 for the flake's Python with PyYAML. Implements
[D-012](../decisions.md#d-012--model-pool-per-role),
[D-018](../decisions.md#d-018--an-agentfiles-flake-supplies-capstans-tools), and the ticket side of
[D-001](../decisions.md#d-001--name-it-capstan-with-hamster-as-coordinator).

## Implementation plan

Paths are proposed.

1. `capstan/lib/tickets.py`: load frontmatter, validate, resolve dependencies,
   list available tickets.
2. `capstan/models.yaml` and `capstan/lib/models.py` with `pick_model`.
3. `capstan/bin/capstan-plan` and a model-picking CLI.
4. `tests/test_capstan_tickets.py`, `tests/test_capstan_models.py`.
5. Run `capstan-plan` against this directory, the Capstan tickets themselves.

## Acceptance criteria

- [ ] `capstan-plan docs/designs/capstan/tickets` validates and lists the right
      available tickets for the current statuses.
- [ ] A cycle, a missing dependency, or a duplicate ID is a plan error, and no
      ticket is reported available.
- [ ] A ticket with an unfinished dependency or a non-empty `blockers` is never
      available.
- [ ] `pick_model` never returns an excluded model, a model whose provider the
      host lacks, or a model from an avoided family; it fails clearly when the
      intersection is empty.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- Unit tests for dependency resolution (cycle, missing reference, unfinished
  dependency, blocker) and model selection (excluded, missing provider, avoided
  family, empty result).
- Manual: `capstan-plan` on this ticket directory.

## Results

Not started.
