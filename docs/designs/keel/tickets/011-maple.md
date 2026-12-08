---
id: "011"
status: ready for review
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

**Build:** agent-node. Implementer claude/claude-opus-5-5; Deslop maple/inkling-2-small twice, both fresh (the second after a rebase onto 009); Ticket QA maple/glm-5-3-flash. 1 QA round plus a post-rebase recheck. QA passed 41c8455, then afeab86 after the rebase; squash-merged as a7a1794.

**Checked:** `run-role maple`: an untrusted key, a tampered manifest, and a wrong tarball each fail at their own check with nothing installed; rerun and verify at changed=0; the service is active right after install. The two keys match `release-profiles.json` at cde5fe4; the published `latest.json` matches every pin; the tarball's sha256 and size match. The idle exit showed as inactive/success 5 of 5 times; a crashed unit fails verify; the busy-host refusals keep MainPID with NRestarts=0. `maple-paired` only queries while the service is active, prints one line, and its output never reaches the JSON result or an `ANSIBLE_LOG_PATH` log. Unit suite (344, then 346), ansible-lint, `run-role base`.

**QA findings fixed:** none; the second QA run only rechecked the rebase.

**Choices:** Fedora: Maple's bundle README lists x86_64, glibc 2.31 or newer, and Fedora 32+; it ran in a Fedora 43 container, and other arches are refused. The bundle README and that run are the only evidence; no other Maple doc is cited. Maple 0.0.27's signed manifest is checked with minisign (from dnf) against two production keys. `MAPLE_DISABLE_UPDATE_CHECK=1` per Maple's `docs/updates.md`; no other telemetry was found. Hamster ruled that Maple's host exiting about 15 seconds after start, when idle and not signed in, is vendor behavior: verify accepts "active" or "stopped cleanly while idle", and the scenario still asserts active right after start. No `Restart=always`, since it would loop.

**Not covered:** a paired host running a real task; an adversarial symlink-in-home probe; round 1's container probes weren't rerun after the rebase.
