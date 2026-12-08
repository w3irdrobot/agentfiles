---
id: "009"
status: ready for review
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

**Build:** agent-node. Implementer codex/gpt-6.2-sol; Ticket QA maple/deepseek-v4-1-flash; Deslop maple/ergo (r1) and maple/inkling-2-small (r2), both fresh (r2 followed a rebase onto 010). 2 QA rounds. QA passed bc9790f; squash-merged as d8ba58d.

**Checked:** `run-role codex`, `claude`, `base`, and `agy` idempotent and verified; a wrong checksum fails before anything runs, with nothing installed; a tampered manifest, wrong key, and empty signature are rejected; nothing is piped into a shell; the pinned nixpkgs revision gives Codex 0.172.0 with its helpers; manual steps render; ansible-lint; 343 unit tests in r1. In r2, a sentinel leak probe with `ANSIBLE_LOG_PATH`, `LOG_VERBOSITY=4`, `VERBOSITY=4`, and `DEBUG=1` found 0 hits.

**QA findings fixed:**
- r1: verify.yml's "Record manual step check results" kept the no_log'd check output, so with `ANSIBLE_LOG_PATH` set, `claude auth status` and `gh auth status` account details landed in the log (shared verify path, fixed here); the Claude signing key fingerprint wasn't pinned in-tree; a vague signature failure message; an oversized polish commit.

**Choices:** Codex 0.172.0 and its helper binaries come from pinned nixpkgs (478c831). Claude Code 2.1.332 comes from Anthropic's signed native release: checksum plus GPG signature against a pinned key fingerprint, which matches Anthropic's docs; the key is byte-identical to the published `claude-code.asc`. Updates and telemetry are off with Claude's `DISABLE_UPDATES`/telemetry/error-reporting settings and Codex's `check_for_update_on_startup=false` and `analytics.enabled=false`. The fingerprint is stored grouped because capstan-guard flagged the ungrouped hex as an API key (a false positive). Codex's status command creates temporary helper aliases in the execution user's home during verify; QA judged that harmless.

**Not covered:** authenticated tool use, aarch64, a CI run.
