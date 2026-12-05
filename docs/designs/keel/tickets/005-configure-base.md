---
id: "005"
status: planned
depends_on: ["002"]
blockers: []
os: linux
workload: heavy
---

# 005 — `keel-configure` sets up the base of an adopted node

## Outcome

`keel-configure <fleet directory> <node>` runs Ansible against an adopted node
and leaves it with the execution user, the Btrfs data layout, automatic OS
updates, and Tailscale installed. Roles can be tested against a Fedora
container with one command.

## Scope

Included: `keel-configure`, the inventory for adopted nodes, the playbook, the
`base` role, and the role test harness.

Left out: created nodes' addresses and the tailnet gate (ticket 014), and every
other role.

## Dependencies and decisions

Tickets 001 and 002. Read the design's "Configuring a node", "Disks and the
operating system", and "Reaching the node" sections,
[D-008](../decisions.md#d-008--the-data-volume-is-always-btrfs-the-root-is-whatever-ships),
[D-011](../decisions.md#d-011--os-updates-install-automatically-and-never-reboot).

## Implementation plan

1. `keel/ansible/site.yml` (proposed) applies roles in a fixed order (`base`,
   `nix`, `runtime`, `git`, `codex`, `claude`, `agy`, `maple`, `paseo`,
   `agentfiles`), including each only when the node selects it. `base`, `nix`,
   `runtime`, `git`, and `agentfiles` are always selected; the rest come from
   the node's `tools`. Later tickets add a role directory and nothing else.
2. `keel-configure`: validate, refuse to start if a selected role has no
   directory under `keel/ansible/roles/`, build an inventory and per-node
   variables from the fleet and node files, unlock, and run `ansible-playbook`
   with secrets in the environment. `--role <name>` limits a run to one role.
3. `base` role for Fedora: the execution user with no sudo and the fleet's SSH
   keys; format the data device as Btrfs only if it has no filesystem, create
   subvolumes for `projects`, `.cache`, `.cargo`, `/nix`, and container storage,
   and mount them as on `agent-node`; `dnf-automatic` set to install and never
   reboot; Tailscale installed and enabled but not logged in.
4. `keel/ansible/tests/run-role <role>` (proposed): start a Fedora container
   with systemd under rootless Podman, apply the role to it twice, and fail if
   the second run changes anything. Add a CI job that runs it for every role
   that has a test scenario.

## Acceptance criteria

- [ ] `run-role base` passes, including the no-change second run, with the user,
      `dnf-automatic` configuration, and Tailscale package present in the
      container.
- [ ] The role never formats a device that already has a filesystem; a test or
      a check-mode run shows it.
- [ ] `keel-configure` on a node that selects a role with no directory stops
      before running Ansible and names the role.
- [ ] Secrets passed to Ansible don't appear in argv or in task output.
- [ ] `ansible-lint` is clean.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role base`, `ansible-lint keel/ansible`, and the unit
tests. A rootless container can't format or mount a block device, so the data
volume tasks are covered by lint and check mode only. Not covered, and to be
listed in Results: those tasks on a real disk, and a real SSH run from
`keel-configure`.

## Results

Not started.
