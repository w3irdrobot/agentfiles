---
id: "009"
status: planned
depends_on: ["007"]
blockers: []
os: linux
workload: heavy
---

# 009 — Codex and Claude Code on a node

## Outcome

A node whose file selects `codex` or `claude` has that CLI installed at a
pinned version for the execution user, and `keel-verify` lists its login as a
manual step.

## Scope

Included: the `codex` and `claude` roles with checks and manual steps.

Left out: logging in, and shared instructions and skills (ticket 013).

## Dependencies and decisions

Ticket 007. Read
[D-013](../decisions.md#d-013--tools-come-from-nix-where-reasonable) and the
existing `skills/install-codex/SKILL.md` and
`skills/install-claude-code/SKILL.md`, which record what a complete install of
each needs. Check each vendor's current install docs before choosing.

## Implementation plan

1. For each tool, use Nix if nixpkgs carries a current enough release;
   otherwise a pinned vendor release with its checksum, and signature where the
   vendor publishes one, verified before anything runs. Record the choice and
   what was verified in Results.
2. The version is a role variable with a default, so an upgrade is a one-line
   change and a rerun.
3. Turn off self-updating where the tool allows it, so the pin holds.
4. Checks: the binary runs and reports the pinned version, and Codex's helper
   binaries are present. Manual step per tool: the login command, with a check
   for whether it's already logged in.

## Acceptance criteria

- [ ] `run-role codex` and `run-role claude` pass with a no-change second run,
      and each binary reports the pinned version as the execution user.
- [ ] A wrong checksum fails the role before the artifact is executed.
- [ ] Nothing is installed by piping a download into a shell.
- [ ] `keel-verify` lists each login as a manual step until it's done.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role codex`, `run-role claude`, `ansible-lint`. Not
covered: an authenticated session doing real tool use.

## Results

Not started.
