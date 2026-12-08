---
id: "007"
status: ready for review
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

**Build:** agent-node. Implementer maple/glm-5-3; Ticket QA codex/gpt-6.2-sol; five Deslop passes, all fresh: maple/inkling-2-small (6466aa2) and maple/ergo (bf7bc87) were superseded and not gated; codex/gpt-6-luna (54ec07b), maple/glm-5-3-flash (6fb9f94, no edits), and claude/claude-sonnet-5-5 (bb19093) were gated. An SELinux round for Alex came before QA, then rebases onto 008 and 014, then 3 QA rounds. QA passed bb19093; squash-merged as 5cf6ac4.

**Checked:** `run-role nix`, `runtime`, and `base` with changed=0 on rerun and verify; 343 unit tests; ansible-lint. Vendor digests for nix-installer, the Nix tarballs, and Kache on both arches; Kache GPG signatures; `files/nix.pp` byte-identical to nix-installer v3.24.3's. SELinux tasks with stub semodule/restorecon. Credentials hidden at verbosity 4 with diffs on; telemetry stays off offline; planted top-level and child symlinks in staging left untouched; a wrong checksum exits and removes staging; real `podman info` on a node passes when healthy and rejects exit 125.

**QA findings fixed:**
- r1: Kache profile removal printed both credentials in a diff; staging paths kept unprivileged ownership; `--diagnostic-endpoint ""` fell back to HTTPS telemetry; verify passed a header-only credentials file and broken rootless Podman; CI lacked the nix and runtime scenarios.
- r2: staging tasks followed unprivileged symlinks; verify passed blank credential values.

**Choices:** Round 1 made the nix role refuse SELinux enforcing; Alex said he runs Nix on Fedora under enforcing, so that was dropped. The role now uses pinned DeterminateSystems nix-installer v3.24.3 with `--prefer-upstream-nix` and a checksummed upstream Nix 2.36.0 tarball, installs the vendored `nix.pp` policy, and relabels /nix. Telemetry is off via `DETSYS_IDS_TELEMETRY=disabled`. Kache S3: with a bucket and no credentials profile, Kache uses the instance profile; otherwise a `keel` profile in `~/.aws/credentials` (mode 600) from `kache-s3-access-key` and `kache-s3-secret-key`. The records don't say which Kache doc page this came from. A rootless container can't run inside the test container (newuidmap), so verify runs `podman info` as the execution user and QA checked it on a real node. Hamster pushed back on r2's third finding: `podman info` creating the user's own `db.sql` on first use is normal Podman behavior. CI now runs the nix scenario (about 100 MB per run); Hamster planned to raise that with Alex at close-out, and the records show no answer.

**Not covered:** SELinux enforcing, a real S3 bucket, an EC2 instance profile, reflinks on a real Btrfs volume. Doc nit: the staging comments say "connection temp root", but staging is a mkdtemp directory under /tmp (safe).
