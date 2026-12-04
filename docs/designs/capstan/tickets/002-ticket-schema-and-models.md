---
id: "002"
status: ready for review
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

### Build, 2026-12-04

Choices settled while building:

- The schema lives in `capstan/tickets.md`. `os`, `workload`, and
  `preserve_commits` default to `any`, `heavy`, and `false`.
- `blocked` with no `depends_on` or `blockers` is a plan error, per the
  `design-workflow` template.
- Pool entries name the `family` that trained the model, not the provider, since
  Antigravity also serves Claude. Maple doesn't say who trained `ergo` or
  `inkling-2-small`, so each is its own family. Every pool model ID was checked
  against `list_models` on `agent-node` on 2026-12-04.
- Thinking levels in the pool are my picks, not from D-012 except Hamster's
  Opus at medium: Codex `gpt-6.2-sol` at high (its default, low, is light for
  coding), Gemini Neon, GLM, DeepSeek, and Inkling at high, `gpt-6-luna` and
  Claude models at medium, and none for `maple/ergo`.
- `pick_model` picks at random among what fits, as `program-pm` did, so no single
  provider becomes the default. Fixer and Cross-OS QA reuse the Implementer and
  Ticket QA lists through YAML anchors.
- Commands: `capstan-plan <dir> [--json]` and
  `capstan-model <role> [--host LABEL] [--avoid-family F ...]`, which reads the
  host's providers live through `capstan-paseo`.

Checks run:

- `capstan-plan docs/designs/capstan/tickets`: no errors, nothing available,
  which is right while 001 is `ready for review` rather than `done`.
- `capstan-model`: `ticket-qa --avoid-family anthropic` on `agent-node` gave
  `codex/gpt-6.2-sol`; `implementer --host mac-mini` gave a Claude model;
  `security-review --host mac-mini` failed clearly because the Mac has no Maple
  provider; on `agent-node` it gave `maple/ergo` without `thinkingOptionId`; an
  unknown role lists the known ones.
- The real `models.yaml` has no pool problems.
- 7 ticket tests and 6 model tests pass, and all 71 under `umask 022`. With the
  plan-error gate removed the cycle and duplicate tests fail; with the family
  check removed the diversity tests fail. ruff clean.

### Review round 1, 2026-12-04

A fresh Codex `gpt-6.2-sol` reviewer failed it with six findings. Fixed:

- Repeated frontmatter keys are an error. PyYAML kept the last value, so a
  second `blockers: []` could erase a real blocker.
- Only a `---` at column zero closes the frontmatter, so an indented `---` in a
  multiline blocker no longer cuts it short.
- A dependency listed twice is a plan error.
- `pick_model` takes the `provider/model` IDs the host offers, from a new
  `capstan-paseo models --provider P [--server ID]`, not just its providers.
  On 2026-12-04 the Mac offered every pool model except the Maple ones.
- The model tests record the candidate list instead of sampling seeded draws.

Declined: requiring quotes on the YAML node for `id` and `depends_on`. Bare
`008` parses to the string `"008"`, the intended value, and bare `001` or `18`
still fail as integers, so nothing wrong gets through.

Checks run: 72 tests under `umask 022`, ruff and `tsc` clean. With the flake's
PyYAML, a repeated `blockers` key failed the plan naming the file and line, and
a multiline blocker holding `---` kept its whole text. `capstan-model` on both
hosts still picks and fails as before, taking about 3–4 seconds each.

### Review round 2, 2026-12-04

Failed with two findings, both fixed: a model listing the daemon answers with
an error instead of `models` now fails naming the provider and the daemon's
reason, not with a `KeyError`; and the empty-result message says no role model
met both filters instead of claiming the host offers none, with the test
asserting it. 72 tests and ruff pass; `capstan-model` on the Mac still picks and
fails as expected. The daemon-error path was read, not triggered live.

### Review round 3, 2026-12-04

Passed. One nonblocking note, left as is: the empty-result test matches the
message's filter clause but not the role-model list after it, which is detail
rather than the contract. Reviewer archived.
