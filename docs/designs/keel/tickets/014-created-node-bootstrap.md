---
id: "014"
status: planned
depends_on: ["004", "006"]
blockers: []
os: linux
workload: heavy
---

# 014 — A created node goes from first boot to tailnet-only

## Outcome

`keel-configure` works on a node `keel-create` made: it finds the node's
address from OpenTofu, waits while I log the node in to Tailscale, and once the
node answers over the tailnet, removes the port 22 rule after I confirm.
`keel/README.md` documents the whole flow.

## Scope

Included: the inventory for created nodes, the Tailscale login pause, the
tailnet check, closing the bootstrap rule, and the README.

Left out: Tailscale auth keys, and an EC2 Instance Connect Endpoint.

## Dependencies and decisions

Tickets 004 and 006. Read the design's "Reaching the node" section and
[D-009](../decisions.md#d-009--bootstrap-over-ssh-then-close-the-port).

## Implementation plan

1. `keel-configure` reads a created node's address and admin user from the
   fleet root's outputs, and passes the data device to the `base` role. A
   created node with no state entry gets "run keel-create first".
2. In the `base` role, when the node isn't on a tailnet, run `tailscale up`,
   print its login link, and wait for the node to come online with a timeout
   and a clear message when it runs out.
3. After the playbook, check SSH to the node's tailnet address from this
   machine. Only if that works, render the node with the bootstrap rule off,
   show the plan, and apply on confirmation. From then on Keel uses the tailnet
   address.
4. A later `keel-create` run for that node must not reopen the port.
   `--reopen-ssh` (proposed) is the deliberate way back in.
5. Complete `keel/README.md`: every command in the order a new node uses them,
   the fleet repository layout, and the manual steps.

## Acceptance criteria

- [ ] Inventory tests: a created node's address comes from recorded OpenTofu
      output, and a missing state entry gives the "run keel-create first"
      message.
- [ ] Rendering tests: bootstrap on emits the port 22 rule for one CIDR,
      bootstrap off emits none, and a rerun after closing keeps it off.
- [ ] The rule is never removed when the tailnet check fails; a test drives the
      check to fail and asserts no apply.
- [ ] The Tailscale wait times out with a message instead of hanging.
- [ ] `keel/README.md` matches the commands as built.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Unit tests on recorded `tofu output -json` from a real local apply of a
stand-in root, `tofu validate`, and `run-role base`. Not covered, and to be
listed in Results: a real Tailscale login, and the security group change
against AWS.

## Results

Not started.
