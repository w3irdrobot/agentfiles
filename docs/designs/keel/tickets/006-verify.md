---
id: "006"
status: ready for review
depends_on: ["005"]
blockers: []
os: linux
workload: heavy
---

# 006 — `keel-verify` checks a node and prints what's left for me

## Outcome

`keel-verify <fleet directory> <node>` reports, per role, whether the node is in
the state Keel set up, whether a reboot is pending, and the manual steps that
are still mine. Each role carries its own checks and manual steps, so later
roles plug in without touching `keel-verify`.

## Scope

Included: the role contract for checks and manual steps, `keel-verify`, and the
`base` role's checks.

Left out: checks for roles that don't exist yet.

## Dependencies and decisions

Ticket 005. Read the design's "What using it looks like" step 5 and
[D-011](../decisions.md#d-011--os-updates-install-automatically-and-never-reboot).

## Implementation plan

1. Role contract (proposed): `tasks/verify.yml` holds read-only checks that
   fail with a clear message, and `keel.yml` at the role's root lists
   `manual_steps`, each with a description and, when it can be detected, a
   check that tells whether it's already done. Document the contract in
   `keel/ansible/README.md`.
2. `keel-verify` runs every selected role's `verify.yml`, changes nothing on the
   node, and prints a per-role result: verified, failed with the reason, or
   awaiting a named manual step.
3. `base` checks: user, mounts and subvolumes, update timer, Tailscale service,
   and "reboot pending". Its manual step is the Tailscale login.
4. `run-role` also runs the role's `verify.yml` after applying it.

## Acceptance criteria

- [ ] `run-role base` runs the checks and they pass on a freshly configured
      container, apart from mounts, which the container can't have.
- [ ] Breaking one thing in the container (for example disabling the update
      timer) makes `keel-verify`'s output name that check, with a non-zero exit.
- [ ] A verify run reports zero changed tasks.
- [ ] Manual steps print with the node's name and the exact command or page to
      use, and a step whose check passes is shown as done.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role base` and unit tests for the report formatting.
Not covered: a real node.

## Results

**Build:** agent-node. Implementer antigravity/gemini-4-neon; Deslop maple/ergo (fresh); Ticket QA maple/inkling-2-small. 1 QA round. QA passed ff220df; squash-merged as 4871471.

**Checked:** `run-role base` with verify at changed=0; a disabled update timer makes `keel-verify` name the check and exit 1; zero-changed is enforced at three layers; manual steps print with the node's name; 266 unit tests under umask 022; ansible-lint, shellcheck, shfmt. Probes: `dnf needs-restarting -r` works offline on dnf5, and a forced pending reboot (rc 1) is reported without failing; created nodes get the same refusal as `keel-configure`; nothing unlocks Bitwarden; `ssh root@<host> tailscale up` is the right login command.

**QA findings fixed:** none; passed on the first round.

**Choices:** The role contract is `tasks/verify.yml` (read-only checks) plus an optional `keel.yml` with `manual_steps` and the `{node}`, `{host}`, `{user}`, `{execution_user}` placeholders. QA's doc gaps (the `keel_*` variables passed to roles, checks running as root, a missing `verify.yml` making `keel-verify` refuse) went to the later role tickets through Hamster's role-ticket notes.

**Not covered:** a real node, real SSH, real Btrfs mounts (stubbed), an authenticated Tailscale, a real pending reboot.
