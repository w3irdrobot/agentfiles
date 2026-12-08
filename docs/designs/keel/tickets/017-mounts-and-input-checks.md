---
id: "017"
status: ready for review
depends_on: ["016"]
blockers: []
os: linux
workload: heavy
---

# 017 — Data mounts outside the home, and input checks

## Outcome

Root never mounts anything at a path the execution user controls, so the user
can't redirect a mount at boot. Fleet files can't inject Ansible templates or
an account-wide bucket grant, Ansible sees only the secrets it uses, and verify
reads the user's files as the user.

## Scope

Included: the third final review's findings, as listed below.

Left out: migrating a node already configured with mounts in the home. No
Keel-configured node exists yet (D-015). Also left out: keeping AWS data volumes
when an instance is replaced, and splitting earlier squashed tickets.

## Dependencies and decisions

Ticket 016 is merged. Alex decided on 2026-12-07:

- The subvolumes mount under root-owned `/srv/agent-data/`, and the home
  paths become symlinks the user owns.
- The smaller findings ship in this ticket.
- Capstan's one-commit-per-ticket merge is accepted. This ticket has no
  per-commit criterion; commits on the wip branch should still each be one
  concern.

## Implementation plan

1. **Mounts outside the home.** Today `roles/base/defaults/main.yml`
   (`keel_subvolumes`) and `tasks/disk.yml` mount `@projects`, `@cache`,
   `@cargo`, and `@containers` at `~/projects`, `~/.cache`, `~/.cargo`, and
   `~/.local/share/containers`. The user controls those paths' parents, and
   systemd's fstab generator follows symlinks at boot. A user who renames
   `~/.local/share` and points it at `/etc` gets `@containers` mounted on
   `/etc/containers` after a reboot. Change it as follows:
   - Mount each user subvolume at `/srv/agent-data/<name>` (root-owned
     parents), owned by the execution user. `/nix` stays where it is, since
     its path is root-owned.
   - As the execution user, make each home path a symlink to its mount. If a
     real directory is already there, fail and name it: empty, or holding
     files, either way don't move anything. Make sure `~/.local/share` exists
     first.
   - Remove the home-path symlink guard that no longer applies, and keep any
     part that still protects a root operation.
   - SELinux: give the new mount points the labels their home paths would
     have, with `semanage fcontext -a -e` equivalence rules or explicit
     contexts, so rootless Podman and the tools keep working under
     enforcing. Then restorecon them.
   - Update verify (mounts, ownership, symlinks), the base test scenario,
     `test_base_disk.py`, and the design's "Disks and the operating system"
     section and role table.
2. **Template syntax in fleet strings.** `configure.py` and `verify.py` pass
   node data to Ansible as extra vars, which Ansible renders as templates.
   `keel-check` should reject `{{`, `{%`, and `{#` in every string it accepts,
   naming the file and field.
3. **`kache.bucket`.** Validate it against S3's bucket-name rules (3–63
   characters, lowercase letters, digits, dots, and hyphens, starting and ending
   with a letter or digit). Anything else, including `*`, should fail, naming
   the file and field.
4. **Secrets passed to Ansible.** `configure.py` (about lines 252 and 408)
   passes every fleet secret in `ansible-playbook`'s environment. Pass only
   the ones the roles read: the GitHub token and the two Kache S3 keys. Check
   the roles for any others before cutting the list.
5. **Verify reads as the user.** `base/tasks/verify.yml` (`authorized_keys`),
   `git/tasks/verify.yml` (the signing keys and `allowed_signers`), and
   `runtime/tasks/verify.yml` (the Kache and Cargo configs, `~/.aws/credentials`)
   stat and read the execution user's files as root. Switch them to the user,
   as 015 did for the apply tasks, and extend `test_role_become.py`.
6. **Node names.** `keel-check` should restrict node names to what every
   provider and hostname accepts: lowercase letters, digits, and hyphens,
   starting with a letter, at most 63 characters.
7. **Declining the close plan.** When I decline the plan that removes the port
   22 rule, `keel-configure` should exit nonzero and say the port is still open
   and how to close it.
8. **README notes.** Two behaviors, each visible in a plan before apply:
   - Replacing an AWS instance replaces its data volume too.
   - The fleet's name comes from its directory, so renaming or recloning
     the directory renames the AWS resources.

## Acceptance criteria

- [ ] `/etc/fstab` written by `run-role base` holds no mount point under the
      execution user's home, and the home paths are user-owned symlinks to
      `/srv/agent-data/<name>`.
- [ ] A test feeds the generated fstab to `systemd-fstab-generator`, with the
      home's parent directories replaced by symlinks to `/etc`. No unit it
      writes has `Where=` outside `/srv/agent-data` or `/nix`.
- [ ] The role fails when a home path is a real directory, naming it.
- [ ] `keel-check` rejects template syntax, a bad `kache.bucket`, and a bad
      node name, each naming the file and field; the example fleet passes.
- [ ] A unit test shows `ansible-playbook`'s environment holds only the three
      secrets.
- [ ] `test_role_become.py` covers the verify reads named in item 5.
- [ ] Declining the close plan exits nonzero with the message in item 7.
- [ ] Formatter and linter clean, readable to a maintainer.

## Validation plan

Unit tests for 2 to 7, plus the fstab-generator test. At the end, `run-role
base` and `run-role runtime` once each. Also `run-role git` if its verify tasks
changed. Not covered: enforcing SELinux on a real node, and a real reboot.

## Results

**Build:** agent-node. Implementer maple/glm-5-3; Deslop maple/ergo at 9917709, carried forward to f112746 for the small r2 fix; Ticket QA maple/deepseek-v4-1-flash. 2 QA rounds. QA passed f112746; merged to feat/keel as one squashed commit, 3d16b73, which Alex accepted for this ticket.

**Checked:** full suite 402 OK under umask 022; `run-role base` and `run-role agentfiles` idempotent and verified; ansible-lint. The fstab test runs the real `systemd-fstab-generator` (systemd 257) and the real mount module. QA's own probe with the whole home symlinked to `/etc` mounted nothing outside `/srv/agent-data` or `/nix`. The real-directory refusal was probed with a real Btrfs image. The input-check tables, the three-secret environment check, the verify `become` coverage, and the declined close plan (exit 1) all passed. The fstab-generator test skips itself on systemd < 256, so it skips on ubuntu-latest CI (systemd 255).

**QA findings fixed:**
- r1: the `kache.bucket` error was missing its f-string prefix and printed `{_describe(bucket)}` literally. Round 2 also rejects a trailing hyphen in node names.

**Choices:** Alex (2026-12-07): subvolumes mount under root-owned `/srv/agent-data/<name>` with user-owned symlinks in the home; the smaller findings ship in this ticket; Capstan's one-commit-per-ticket squash merge is accepted.

**Not covered:** enforcing SELinux (`semanage` and `restorecon` unrun), a real reboot, live AWS. The home-link task ran only in check mode. One-character node names became rejected here (fails closed; ticket 018 allowed them again).
