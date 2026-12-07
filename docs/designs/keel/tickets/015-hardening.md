---
id: "015"
status: planned
depends_on: ["005", "007", "013", "014"]
blockers: []
os: linux
workload: heavy
---

# 015 — Final review hardening

## Outcome

The execution user can't use anything Keel does as root to gain root, a new
Fedora AMI doesn't replace existing EC2 nodes, the Tailscale login link can't be
spoofed, and Keel refuses an adopted node it would lock out.

## Scope

Included: the fixes below, from the feature's final review, each with a test
that fails without it.

Left out: macOS adopt support, and relinking `keel-*` commands from the pull
timer (nodes don't run Keel commands).

## Dependencies and decisions

Tickets 005, 007, 013, and 014 are merged. Read the design's "Disks and the
operating system" section (the execution user is unprivileged; created nodes
are administered as root over SSH with the fleet's root key) and
[D-007](../decisions.md#d-007--no-luks-in-the-guest).

## Implementation plan

1. **Root tasks in the execution user's home.** `roles/runtime/tasks/main.yml`
   (`~/.local`, `~/.local/share`, `~/.local/share/containers`, `~/.config/kache`
   and its `config.toml`) and `roles/runtime/tasks/credentials.yml` (`~/.aws`,
   `~/.aws/credentials`) create and write paths in the execution user's home as
   root, and `file` and `template` follow symlinks. Run them as the execution
   user (`become_user`), as the git and agentfiles roles already do. Audit every
   role for other root-owned tasks on paths the execution user controls and fix
   them the same way. Keep `no_log` on the secret writes.
2. **EC2 AMI drift.** `keel/tofu/modules/aws-node/main.tf` looks up the AMI with
   `most_recent = true`, and `aws_instance.node` has no `ignore_changes`, so a
   newer Fedora image replaces every existing node on the next plan. Add
   `lifecycle { ignore_changes = [ami] }` so new nodes get the current image and
   existing ones stay put. Check the name filter can't match Beta or Rawhide
   images.
3. **Tailscale login log in `/tmp`.** `roles/base/defaults/main.yml` sets
   `keel_tailscale_login_log: /tmp/keel-tailscale-login.log`, and
   `tasks/tailscale_login.yml` prints any `https://` line from it as the login
   link. Write it in a fresh `ansible.builtin.tempfile` directory (root, 0700),
   read it from there, and remove it in an `always:`.
4. **Adopted node whose SSH user is the execution user.** Base removes the
   execution user from `wheel` and locks its password, which would cut off the
   sudo Keel uses to reach an adopted machine. `keel-check` rejects an adopted
   node whose `adopt.user` is the fleet's execution user, naming the file and
   field. Change `keel/examples/fleet/nodes/mac-mini.yaml` to a separate admin
   user.
5. **SELinux labels on the data volume.** Base runs `restorecon` only on `/nix`.
   Restore labels on every subvolume mount it creates, so rootless Podman and
   other confined services aren't denied their storage under enforcing SELinux.
6. **Stale tailnet peers.** `tailnet_address` in `keel/lib/configure.py`
   matches a peer by hostname without checking `Online`. Prefer the online peer;
   if more than one online peer matches, fail with the names and addresses.
7. **README.** `keel/ansible/README.md:29` says verify always leaves
   `keel_data_volume_id` empty; verify now reads it from OpenTofu state for
   created nodes.

## Acceptance criteria

- [ ] With `~/.config/kache`, `~/.local/share/containers`, and `~/.aws` planted
      as symlinks to a root-owned directory, `run-role runtime` leaves the target
      unchanged in owner, mode, and contents.
- [ ] A unit test renders the AWS root and asserts `ignore_changes` covers `ami`;
      `tofu validate` passes.
- [ ] A pre-created `/tmp/keel-tailscale-login.log` owned by the execution user
      has no effect on the link the role prints.
- [ ] `keel-check` rejects an adopted node whose `adopt.user` is the execution
      user, and the example fleet passes.
- [ ] After `run-role base`, the data-volume mounts have their default SELinux
      contexts (`matchpathcon -V` or equivalent), where the container allows it.
- [ ] A unit test with an offline and an online peer of the same name picks the
      online one; two online matches fail with both listed.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Unit tests for 2, 4, and 6. `run-role runtime` and `run-role base`, once each at
the end, with the symlink and `/tmp` probes added to their scenarios. Not
covered: a live AWS plan against a real newer AMI, and enforcing SELinux on a
real node if the test container can't enforce it.

## Results

Not started.
