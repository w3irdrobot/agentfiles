---
id: "016"
status: planned
depends_on: ["015"]
blockers: []
os: linux
workload: heavy
---

# 016 — Second final review fixes

## Outcome

Keel refuses to configure anything but Fedora, AWS nodes find a real Fedora
image, the runtime role's home-directory fix has a test that would catch a
regression, a missing data volume doesn't strand a node at boot, and the two
known design limits are written down.

## Scope

Included: the fixes below, from the feature's second final review, each with a
test that fails without it.

Left out: macOS adopt support (an open question now), making `keel-create` act
on one node only, and pinning tailnet host keys.

## Dependencies and decisions

Ticket 015 is merged. Alex decided on 2026-12-07:

- Adopted nodes are Fedora only until macOS is designed properly.
- `keel-create` planning the whole fleet root is documented, not changed.
- Trusting a tailnet peer's self-reported hostname is a recorded decision.

## Implementation plan

1. **Fedora only.** `roles/base/tasks/user.yml` locks the execution user's
   password with `password: "!"`. On macOS, Ansible's Darwin user module passes
   that to `dscl -passwd` as cleartext, so the password becomes `!`. That happens
   before the play fails at `dnf`. Fix it in two places:
   - `keel-check` rejects an adopted node whose `os` (or `defaults.os`) is
     anything but `fedora`, naming the file and field. Decide whether `os` stays
     optional for adopted nodes (defaulting to fedora) or becomes required, and
     say which in the report.
   - `site.yml` and `verify.yml` assert `ansible_facts['distribution'] ==
     'Fedora'` before any role runs, with a message naming the host and what it
     found.
   - Replace `keel/examples/fleet/nodes/mac-mini.yaml` with an adopted Fedora
     machine, and update every reference to it in `keel/README.md`,
     `docs/designs/keel/design.md` (the example tree and the "For the Mac mini"
     line), and the tests.
   - Add macOS adopt support to the design's open questions.
2. **AMI name regex.** `aws-node/variables.tf` defaults `ami_name_regex` to
   `^Fedora-Cloud-Base-AmazonEC2\.x86_64-[0-9]+-[0-9]+\.[0-9]+$`. Fedora's EC2
   image names carry a suffix after the build, such as
   `Fedora-Cloud-Base-AmazonEC2.x86_64-40-20240622.0-hvm-us-east-2-gp3-0`, so
   it matches nothing. Allow that suffix and still reject Rawhide, Prerelease,
   and Beta names. Test against real-shaped names, with and without the suffix.
   Use a published Fedora source for the shape and cite it in a comment.
3. **Runtime role test.** `tests/test_role_become.py` lists no runtime task.
   Add the runtime tasks that create or write under the execution user's home
   (`~/.local`, `~/.local/share/containers`, `~/.config/kache` and its
   `config.toml`, `~/.aws` and its credentials). Assert they run as the
   execution user, the way the agentfiles and git tasks are checked.
4. **`nofail` on the data mounts.** `base/tasks/disk.yml` writes the data-volume
   fstab entries without `nofail`, so a missing volume at boot drops a headless
   node into emergency mode. Add `nofail` (and an `x-systemd.device-timeout`
   short enough to boot), so the node comes up and `keel-verify` reports the
   missing volume. Check that the verify role does report it.
5. **Document create's scope.** `keel/README.md` says that `keel-create <fleet>
   <node>` plans the whole fleet root, so other uncreated nodes are created
   too, with SSH closed. Say how to open it (`--reopen-ssh`).
6. **Record the tailnet decision.** Add D-016 to `decisions.md`, "The tailnet
   is trusted to name nodes". Keel finds a node by the hostname its tailnet
   peer reports, and SSH accepts a new host key on first contact. So any
   device on the tailnet that claims a node's name before the real node joins
   receives root SSH and secrets. Accepted for a personal tailnet. The
   tradeoff is higher on a shared work tailnet, where pinning host keys from
   create time is the fix if it's ever needed. Use the decision log's existing
   format.

## Acceptance criteria

- [ ] `keel-check` rejects an adopted node with `os: macos` (and via
      `defaults.os`), naming the file and field; the example fleet passes.
- [ ] `site.yml` and `verify.yml` stop on a non-Fedora host before any role
      runs; a unit or playbook test shows it.
- [ ] The AMI regex test accepts suffixed and unsuffixed GA names and rejects
      Rawhide, Prerelease, and Beta names; `tofu validate` passes.
- [ ] `test_role_become.py` covers the runtime home tasks and fails if one
      loses its `become_user`.
- [ ] After `run-role base`, the data-volume fstab lines carry `nofail`.
- [ ] README and D-016 written; no reference to `mac-mini` remains outside
      history.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Unit tests for 1 to 4. `run-role base` once at the end. Not covered: a live
AWS `describe-images`, a real Mac, or a real missing disk at boot.

## Results

Not started.
