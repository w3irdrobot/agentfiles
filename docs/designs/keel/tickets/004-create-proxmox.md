---
id: "004"
status: planned
depends_on: ["003"]
blockers: []
os: linux
workload: heavy
---

# 004 — `keel-create` handles Proxmox nodes

## Outcome

A `proxmox` node file goes through `keel-create` the same way an `aws` one does,
and a fleet can hold both.

## Scope

Included: a Proxmox node module with the same outputs as the AWS one, and the
rendering and root changes to use it.

Left out: any change to the Proxmox host itself, and LUKS.

## Dependencies and decisions

Ticket 003. Read the design's "Creating a node" and "Disks and the operating
system" sections. Which OpenTofu provider to use and the narrowest API token it
works with is an open question: pick from the providers' current docs, prefer
the one that creates a VM from a cloud image with cloud-init over the API alone,
and record the choice, the token privileges it needs, and why in Results so the
design can take it.

## Implementation plan

1. `keel/tofu/modules/proxmox-node` (proposed): a VM from a Fedora cloud image,
   a root disk and a separate data disk, CPU, memory, bridge, and cloud-init
   that installs the fleet's SSH public keys. Same outputs as `aws-node`.
2. Extend the node schema's `proxmox` block with what the module needs: target
   node, storage, bridge, cores, memory, disk sizes, and VM ID or "next free".
3. The Proxmox API endpoint is a fleet setting; the API token is a named
   Bitwarden secret passed to the provider through the environment.
4. Rendering emits both providers' nodes, and the root only configures a
   provider that some node uses.

## Acceptance criteria

- [ ] Rendering tests cover a Proxmox-only fleet, an AWS-only fleet, and a mixed
      one.
- [ ] `tofu validate` passes for the module and for each of those three roots.
- [ ] A fleet with no AWS nodes needs no AWS credentials to validate.
- [ ] The API token appears in no file or argv.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Same commands as ticket 003. Not covered, and to be listed in Results: any call
to a real Proxmox API, image upload, and cloud-init on a booted VM.

## Results

Not started.
