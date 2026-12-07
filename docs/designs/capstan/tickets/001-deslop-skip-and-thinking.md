---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — Skip Deslop on small diffs, and run it with low thinking

## Outcome

Hamster can skip Deslop on a ticket whose whole change is under 35 lines,
and `capstan-merge` accepts that in place of a Deslop pass. Deslop agents
launch with a low thinking level, while the same models keep their normal
level in other roles.

## Scope

Included:

- A `--skip-small` option on `capstan-gate <feature> <id> deslop`.
- A per-role thinking level in `capstan/models.yaml`, used for Deslop.
- The Hamster skill and the decision log describe both.

Left out: changing which roles exist, the QA gate, or the Deslop role's
instructions (already updated on `capstan/test-tiers`).

## Dependencies and decisions

- [D-024](../decisions.md#d-024--small-fix-rounds-carry-deslops-pass): Deslop
  passes name an exact commit and can be carried across small fix rounds.
  Skipping is the same idea for a ticket that was small from the start.
- [D-012](../decisions.md#d-012--model-pool-per-role): the model pool per role.
- Alex decided the skip threshold: fewer than 35 changed lines.

## Implementation plan

Likely files: `capstan/lib/cli.py` (`gate`), `capstan/lib/gitops.py`,
`capstan/lib/models.py`, `capstan/models.yaml`, `capstan-status` output if
it shows gates, `skills/capstan-hamster/SKILL.md`,
`docs/designs/capstan/decisions.md`, and tests under `tests/test_capstan_*.py`.

1. `capstan-gate <feature> <id> deslop --commit <tip> --skip-small`:
   - Checks `--commit` is origin's `wip/<feature>/<id>` tip, as the gate does
     today.
   - Measures the change against the merge base with `origin/feat/<feature>`
     (the default branch if no feature branch exists): added plus deleted lines
     from `git diff --numstat`, counting a binary file as over the limit.
   - Accepts only when that total is under 35 and the diff adds no files
     (`--diff-filter=A` is empty). Otherwise it refuses and prints the count
     and any added paths.
   - On success records `deslop_passed: <tip>` plus
     `deslop_skipped: {commit, lines}` in the ticket state, so the record shows
     it was a skip. `--skip-small` can't be combined with `--carried-from` or
     used on the QA gate.
2. `capstan-merge` needs no change if it keeps reading `deslop_passed`; check
   that and leave it alone if so.
3. Per-role thinking in `capstan/models.yaml`, for example:

   ```yaml
   role_thinking:
     deslop: low
   ```

   `pick_model` uses the role's level when the chosen model has thinking
   options, and the model's own level otherwise. `pool_problems` rejects a
   role name that isn't in `roles`. Check which option IDs each Deslop model
   actually offers (Paseo MCP `list_models`, or `paseo` CLI) before picking the
   value; if one model has no `low`, say so in the report rather than guessing.
4. Hamster skill, ticket pipeline step 2: when the Implementer reports `done`
   and the change is under 35 lines with no new files, run the
   `--skip-small` gate and go straight to Ticket QA; otherwise dispatch Deslop.
   Note the choice in the record.
5. Add a decision to `docs/designs/capstan/decisions.md` for both changes.

## Acceptance criteria

- [ ] `capstan-gate ... deslop --skip-small` records a pass for a 34-line
      change with no added files, and refuses a 35-line change and a 3-line
      change that adds a file, printing the count or the paths.
- [ ] It refuses when `--commit` isn't origin's wip tip, when combined with
      `--carried-from`, and on the `qa` gate.
- [ ] `capstan-merge` merges a ticket whose Deslop gate was skipped and QA
      passed at the same commit.
- [ ] `pick_model` for `deslop` returns the role's thinking level, and for
      `ticket-qa` the same model returns its own level. A model without
      thinking options still launches with no `thinkingOptionId`.
- [ ] `pool_problems` reports a `role_thinking` entry for an unknown role.
- [ ] The Hamster skill and the decision log describe the skip and the
      per-role level.
- [ ] Unit tests cover the above; formatter and linter clean, readable to a
      maintainer, one concern per commit.

## Validation plan

Quick tests only: `python3 -m unittest discover -s tests -p 'test_capstan_*.py'`
(about a second today). Gate and merge tests use a throwaway Git repository
with a bare "origin" in scratch, the way `tests/test_capstan_merge.py` already
does. No fleet hosts, Paseo daemons, or end-to-end runs are needed. Run
`capstan-gate --help` once to show the new option reads well.

## Results

- `python3 -m unittest discover -s tests -p 'test_capstan_*.py'` passed
  61 tests in 3.052s. The pinned Capstan Python passed the same 61 tests
  in 2.647s. Local bare Git tests covered skip boundaries, rejected inputs,
  and merge with QA approval at the skipped tip.
- `capstan/bin/capstan-gate --help` showed `--skip-small` and its mutual
  exclusion with `--carried-from`. `git diff --check` passed.
- Paseo's local model catalog listed these thinking option IDs for Deslop:

  | Model | Thinking option IDs |
  | --- | --- |
  | `codex/gpt-6-luna` | `low`, `medium`, `high`, `xhigh`, `max` |
  | `maple/ergo` | None |
  | `maple/glm-5-3-flash` | `low`, `high`, `max` |
  | `maple/deepseek-v4-1-flash` | `off`, `low`, `high`, `xhigh`, `max` |

Validation was local. Fleet launches and end-to-end runs were outside scope.
