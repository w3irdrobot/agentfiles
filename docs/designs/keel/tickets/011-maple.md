---
id: "011"
status: planned
depends_on: ["007"]
blockers: []
os: linux
workload: heavy
---

# 011 — Maple Agent on a node

## Outcome

A node whose file selects `maple` has the Maple Agent host installed at a
pinned, verified release, running as a user service, with pairing listed as a
manual step.

## Scope

Included: the `maple` role with checks and manual steps.

Left out: pairing, and upgrades of a running host.

## Dependencies and decisions

Ticket 007. Read
[D-013](../decisions.md#d-013--tools-come-from-nix-where-reasonable) and the
existing `skills/install-maple-agent/SKILL.md`, which records the signed-release
verification and user-service setup done by hand on Debian. Whether the same
release works on Fedora is an open question: confirm from Maple's docs and
record it in Results.

## Implementation plan

1. Install the pinned release with its signature and checksum verified as the
   skill describes.
2. A systemd user service for the execution user, with lingering enabled so it
   runs without a login session.
3. Never replace the binary or restart the service while it's running tasks;
   fail and say so.
4. Checks: version, service active. Manual step: pairing, with a check for
   whether the host is already paired if Maple exposes one.

## Acceptance criteria

- [ ] `run-role maple` passes with a no-change second run, and the user service
      is active in the container.
- [ ] A bad signature or checksum fails the role before the artifact runs.
- [ ] `keel-verify` lists pairing as a manual step.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role maple`, `ansible-lint`. Not covered: a paired host
running a real task.

## Results

Not started.
