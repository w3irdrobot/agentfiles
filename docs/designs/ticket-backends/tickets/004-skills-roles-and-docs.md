---
id: "004"
status: planned
depends_on: ["003"]
blockers: []
os: any
workload: light
---

# 004 — Update Capstan skills, worker role briefs, and docs for ticket backends

## Outcome

Architect, Hamster, worker role briefs, and Capstan's reference docs reflect
the backend-agnostic workflow (`capstan-ticket`, `~/.config/capstan/backends.yaml`,
`~/.config/capstan/anytype.yaml`, Space-scoped worker setup, and skipping
in-repo ticket retirement when `retires_in_repo` is false).

## Scope

Included:

- Update `skills/capstan-architect/SKILL.md`:
  - Support writing designs, decisions, and tickets through `capstan-ticket`
    for configured external backends (`anytype`) as well as in-repo files for
    the `repo-files` default.
  - Clarify that for external backends, handoff doesn't commit tickets to the
    target code repo.
- Update `skills/capstan-hamster/SKILL.md`:
  - Use `capstan-ticket status` instead of hand-editing uncommitted files.
  - Use `--feature` + `--repo` backend resolution for `capstan-plan`,
    `capstan-dispatch`, and `capstan-merge`.
  - Branch close-out on `retires_in_repo`: keep the retirement commit for
    `repo-files`; for external backends (`anytype`), update open gaps and
    build decisions via `capstan-ticket doc-set` and close out with
    `capstan-ticket close`, leaving `feat/<feature>` without a retirement
    commit.
- Update `capstan/roles/*.md` (`common.md`, `implementer.md`, `ticket-qa.md`,
  `deslop.md`, `cross-os-qa.md`, `fixer.md`, `final-reviewer.md`) where they
  assume ticket and design docs are always local files beside the code
  checkout, pointing them to whatever `## This job` provides (repo paths or
  `capstan-ticket` commands).
- Update `capstan/README.md` and `capstan/tickets.md`:
  - Document `capstan-ticket`, `~/.config/capstan/backends.yaml`,
    `~/.config/capstan/anytype.yaml`, Space-scoped bot/key setup for worker
    nodes, and relaxed ticket IDs.

Out of scope:

- Changing Capstan Python code or adding new backends.
- Retiring `docs/designs/ticket-backends/` (Hamster handles retirement on close-out).

## Dependencies and decisions

- Depends on `003` (so CLI flags and `anytype.yaml` format match the verified
  implementation).
- [design.md](../design.md)
- [decisions.md](../decisions.md)

## Implementation plan

1. Inspect `capstan/lib/cli.py` and `capstan/lib/backends/anytype.py` from
   tickets 002–003 to confirm exact command names, flags, and config keys.
2. Update `skills/capstan-architect/SKILL.md` and
   `skills/capstan-hamster/SKILL.md`.
3. Update `capstan/roles/*.md` where file-only assumptions exist, keeping the
   no-editing-tickets rule intact across all backends.
4. Update `capstan/README.md` and `capstan/tickets.md` with concise docs for
   `capstan-ticket`, `backends.yaml`, `anytype.yaml`, and relaxed ticket IDs.
5. Run the test suite and link rehearsal to ensure no broken symlinks or
   regressions.

## Acceptance criteria

- [ ] `skills/capstan-architect/SKILL.md` and `skills/capstan-hamster/SKILL.md`
      document `capstan-ticket` commands, backend-agnostic `capstan-plan` /
      `dispatch` / `merge` usage, and the `retires_in_repo` close-out split,
      matching the exact CLI flags implemented in tickets 002 and 003.
- [ ] Every worker role brief in `capstan/roles/*.md` works cleanly whether
      `## This job` names repo-relative file paths (`repo-files`) or
      `capstan-ticket` commands (`anytype`), and preserves the rule against
      workers mutating tickets or designs.
- [ ] `capstan/README.md` and `capstan/tickets.md` accurately document
      `capstan-ticket`, `backends.yaml`, `anytype.yaml` (including Space-scoped
      `--read-only` worker keys), and relaxed ticket IDs.
- [ ] `python3 -m unittest discover -s tests -v` and the CI link rehearsal pass.

## Validation plan

```bash
python3 -m unittest discover -s tests -v
link_home="$(mktemp -d)"
./link.py --home "$link_home" --tools maple,codex,claude,opencode,antigravity --capstan
rm -rf "$link_home"
```

## Results

Not started.
