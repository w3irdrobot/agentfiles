---
id: "004"
status: ready for review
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

**Build:** agent-node. Implementer codex/gpt-6.2-sol; Ticket QA maple/ergo; Deslop maple/inkling-2-small at 1a6dff5, carried forward to b56daf8 for r2 (two small commits on top, no history rewrite). 2 QA rounds. QA passed b56daf8; squash-merged as a227b01.

**Checked:** 217 unit tests under umask 022; real `tofu validate` of the module and of Proxmox-only, AWS-only, and mixed roots; `tofu init`/`validate` of a Proxmox-only root with AWS credentials unset; a token canary absent from argv, output, files, plan, and state; the temporary NoCloud ISO holds only public keys; 003's guarantees hold on mixed fleets; an existing 003-era root keeps working; the Fedora 45 image checksum matches upstream.

**QA findings fixed:**
- r1 (docs only): the PVE 9 token privilege list was missing from the README. Round 2 also restored the "not verified live" notes for AWS and Proxmox and added `data_gb >= 1` validation to the proxmox module.

**Choices:** Provider: BPG `bpg/proxmox` `>= 0.125.1, < 0.126` over Telmate, because it's maintained and creates a VM from a cloud image with cloud-init (NoCloud) over the API. The token reaches the provider only through `PROXMOX_VE_API_TOKEN`. Image: Fedora Cloud Base 45 with a pinned, verified checksum. Data disk on virtio1 with serial `keel-data` (`/dev/disk/by-id/virtio-keel-data`). Candidate PVE 9 token privileges, unverified and documented as such in the README: Sys.Audit; Sys.AccessNetwork on the node; SDN.Use on the bridge; Datastore.Audit on both stores; AllocateSpace on the disk store; AllocateTemplate and Allocate on the image store; VM.Allocate, VM.Audit, VM.PowerMgmt, VM.Config.{CDROM,CPU,Disk,HWType,Memory,Network,Options}, VM.GuestAgent.{Audit,FileRead}. Hamster skipped one note: removing a provider's last node leaves its provider file and required vars, so plan fails (fails closed).

**Not covered:** any real Proxmox API call, the privilege list itself, image upload, cloud-init on a booted VM, the guest's disk path.
