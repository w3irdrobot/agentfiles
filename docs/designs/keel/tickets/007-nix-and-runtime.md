---
id: "007"
status: planned
depends_on: ["006"]
blockers: []
os: linux
workload: heavy
---

# 007 — Nix, Podman, and Kache on a node

## Outcome

A configured node has Nix with flakes, rootless Podman, the build limits
`agent-node` uses, and Kache as the Rust compiler wrapper, pointed at the
node's S3 bucket when the node file names one.

## Scope

Included: the `nix` and `runtime` roles with their checks.

Left out: creating the S3 bucket, and the virtual desktop from the old
`configure-node-runtime` skill.

## Dependencies and decisions

Ticket 006. Read the design's "Configuring a node" section and
[D-013](../decisions.md#d-013--tools-come-from-nix-where-reasonable). The
existing `skills/configure-node-runtime/SKILL.md` and
`~/.config/agent-config/node.md` on `agent-node` describe the current runtime:
two Nix builds of four cores, Cargo at four jobs, Kache 2.4.0 with a 50 GiB
local store at `~/.cache/kache`. How Kache is configured for an S3 store, and
whether it uses an instance profile, is an open question: answer it from Kache's
own docs and record what you found in Results.

## Implementation plan

1. `nix` role: install Nix with the daemon and flakes enabled, store on the
   `/nix` subvolume, the execution user allowed to use it but not trusted.
2. `runtime` role: rootless Podman and `podman-compose` with storage on the
   containers subvolume; Nix and Cargo limits as variables defaulting to
   `agent-node`'s; Kache at a pinned version with a verified checksum, set as
   the wrapper in `~/.cargo/config.toml`, local store under `~/.cache/kache`.
3. With `kache.bucket` set, configure the S3 store. On EC2 it uses the instance
   profile; elsewhere it uses credentials from the named Bitwarden secrets,
   written to a file only the execution user can read.
4. `verify.yml` for both roles, including a real `nix build` of a trivial
   derivation and `kache` reporting its configured store.

## Acceptance criteria

- [ ] `run-role nix` and `run-role runtime` pass with a no-change second run.
- [ ] In the container, the execution user builds a trivial flake output and
      runs a rootless container, or Results says exactly why the container
      can't and what was checked instead.
- [ ] Kache's download is pinned and checksum-verified, and a wrong checksum
      fails the role.
- [ ] With a bucket set and no instance profile, the credentials file is mode
      600 and its content is in no task output.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role nix`, `run-role runtime`, `ansible-lint`. Not
covered, and to be listed in Results: a real S3 bucket, an instance profile,
and reflinks on a real Btrfs volume.

## Results

Not started.
