---
id: "005"
status: planned
depends_on: ["001", "002", "003", "004"]
blockers: []
---

# 005 — Architect and Hamster skills, `capstan-sync`, and an end-to-end trial

## Outcome

On a freshly synced node I can design a real feature with the Architect, hand it
off, and get back a `feat/<feature>` branch that passed per-ticket QA, Linux and
macOS QA, and a cold final review, without babysitting it. After that,
`design-workflow` and `program-pm` can retire.

## Scope

- `skills/capstan-architect/`: design with Alex, write design, decisions, and
  tickets in the target repo's expected location using the 002 schema, run
  `capstan-plan`, and `capstan-handoff` on approval. Carries over what still holds
  from `design-workflow` and its writing guide.
- `skills/capstan-hamster/`: the coordinator loop. Create `feat/<feature>`,
  dispatch available tickets, run each ticket's Implementer, Deslop, QA pipeline
  with the three-round cap, merge, keep the heartbeat while busy, run cross-OS QA
  with in-place Fixers and the Final Reviewer, and bring Alex only the things
  [D-006](../decisions.md#d-006--hamster-runs-unblocked-tickets-on-its-own) lists.
  Carries over what still holds from `program-pm` and its orchestration notes.
- `capstan/roles/*.md`: briefs for Implementer, Deslop, Ticket QA, Cross-OS QA,
  Fixer, and Final Reviewer, including the structured report each returns.
- `capstan-sync`: extend `link.py` to link `~/.local/bin/capstan-*` and
  optionally export Paseo profiles, with `--pull`, `--rev <sha>`, and
  `--all-hosts` per [D-003](../decisions.md#d-003--sync-never-pulls-over-a-dirty-checkout).
  Also link agentfiles' global gitignore to `~/.config/git/ignore`
  ([D-019](../decisions.md#d-019--a-global-gitignore-from-agentfiles)), reporting
  a conflict if that file exists or `core.excludesFile` is set. Update
  `README.md`, `SETUP.md`, and CI's link rehearsal to match.
- An end-to-end trial on a small real feature picked with Alex.
- After a passing trial and Alex's go-ahead, retire `design-workflow` and
  `program-pm` in a separate change.

## Dependencies and decisions

Depends on 001 through 004; 001 registers the Mac mini the trial's macOS QA
runs on. Implements
[D-002](../decisions.md#d-002--live-in-agentfiles-installed-by-capstan-sync),
[D-003](../decisions.md#d-003--sync-never-pulls-over-a-dirty-checkout),
[D-006](../decisions.md#d-006--hamster-runs-unblocked-tickets-on-its-own),
[D-010](../decisions.md#d-010--cross-os-qa-from-github-in-place-fixers-cold-final-review),
and [D-014](../decisions.md#d-014--runtime-state-on-the-pm-node-a-heartbeat-only-while-busy).

## Implementation plan

Paths are proposed.

1. Role briefs, written against the working 001–004 scripts.
2. The Hamster skill, then the Architect skill.
3. `link.py` changes for `~/.local/bin` and `capstan-sync`, keeping its current
   conflict behavior: it never replaces a file or a foreign link.
4. README, SETUP, and CI updates.
5. Sync `agent-node` and the Mac mini, then run the trial and record it here.

## Acceptance criteria

- [ ] `capstan-sync --pull` refuses a dirty checkout and reports it; on a clean
      one it fast-forwards and links. `--all-hosts` does the same per host.
- [ ] Rerunning `link.py` or `capstan-sync` changes nothing, and CI's rehearsal
      covers the new links.
- [ ] In the trial, the Architect detaches after handoff, Hamster runs unblocked
      tickets in parallel across at least two hosts, every ticket gets a Deslop
      pass, and every merged ticket is one commit on `feat/<feature>`.
- [ ] Cross-OS QA runs on Linux and macOS from the pushed branch, and the Final
      Reviewer is on a family other than the dominant ticket family.
- [ ] Hamster interrupted Alex only for the D-006 cases and asked before opening
      the PR.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- Existing tests plus a `link.py` test or CI rehearsal for the `~/.local/bin`
  links and the dirty-checkout refusal.
- The trial is the real validation. Record the feature, hosts, models per role,
  QA rounds, interrupts, and evidence paths under
  `~/.local/state/capstan/<repo>/<feature>/`.

## Results

Not started.
