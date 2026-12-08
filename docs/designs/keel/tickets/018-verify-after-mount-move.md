---
id: "018"
status: ready for review
depends_on: ["017"]
blockers: []
os: linux
workload: heavy
---

# 018 — Verify after the mount move

## Outcome

`keel-verify` passes on a node whose home paths are symlinks to its data
mounts. Every verify task reads the execution user's files as that user. Node
names are checked against every limit they feed.

## Scope

Included: the fourth final review's findings and nits, listed below.

Left out: SELinux on a real node, and Kache reflinks across subvolumes. Those
were already separate mounts before 017.

## Dependencies and decisions

Ticket 017 is merged. On 2026-12-07 Alex decided to fix both findings and the
nits in one ticket.

## Implementation plan

1. **Runtime verify on the symlinked layout.**
   `roles/runtime/tasks/verify.yml:63-79` stats `~/.local/share/containers`
   without following links and asserts `isdir`. After 017 that path is a
   symlink to `/srv/agent-data/containers`, so verify fails on every node
   with a data volume. Accept either layout: a real directory owned by the
   user (no data volume), or the user-owned link to the mount, whose target
   is a directory owned by the user. Check the other verify tasks for the
   same pattern on the home paths 017 turned into links (`~/projects`,
   `~/.cache`, `~/.cargo`). Add a test that runs runtime verify against the
   symlinked layout and fails without the fix.
2. **Agentfiles verify reads as the user.**
   `roles/agentfiles/tasks/verify.yml:119-134` stats and slurps
   `~/.config/agent-config/node.md` as root, and line 7 stats the checkout's
   `.git` as root too. Switch them to the execution user, like the git and
   runtime verify tasks. Add them to `test_role_become.py`.
3. **Node names.**
   - Make `keel/lib/fleet.py`'s message and comment say a name starts with a
     letter.
   - Allow one-character names.
   - Cap the length so `${fleet}-${node}-kache` fits AWS's 64-character limit
     on IAM role names (`aws-node/main.tf:69`; instance profiles allow 128). The
     fleet name comes from the directory, so check the combined length and
     name the file, the field, and the limit.
4. **Comments.** Rewrite the comments that describe history ("before the
   mounts moved", "the old fixed path") as the current rule.

## Acceptance criteria

- [ ] Runtime verify passes on the symlinked layout and still passes on a
      plain directory; the new test fails without the fix.
- [ ] `test_role_become.py` covers the agentfiles verify reads.
- [ ] `keel-check` accepts `a`, says "starting with a letter", and rejects a
      fleet and node pair whose `-kache` role name would exceed 64
      characters; the example fleet passes.
- [ ] Formatter and linter clean, readable to a maintainer.

## Validation plan

Unit tests for 1 to 3. `run-role runtime` and `run-role agentfiles` once
each at the end. Not covered: a real node with a data volume.

## Results

**Build:** agent-node. Implementer antigravity/gemini-4-neon; Deslop maple/deepseek-v4-1-flash at f48cf99, carried forward to fc86c2f; Ticket QA codex/gpt-6.2-sol. 2 QA rounds. QA passed fc86c2f; merged to feat/keel as one squashed commit, 143e4af.

**Checked:** 415 tests; `run-role runtime` and `run-role agentfiles` with zero changes on the second apply and verify, with the Kache checksum and signature verified; `git diff --check`, `tofu fmt -check`, ansible-lint. Probes: runtime verify accepts a user-owned directory and a user-owned link to one, and rejects a link to a root-owned directory, a regular file, and a missing target; the new symlink test fails on the pre-fix tasks; `test_role_become.py` catches each of the four agentfiles reads; `keel-check` accepts `a` and a 64-character role name, and rejects `1worker` ("starting with a letter") and a 65-character role name.

**QA findings fixed:**
- r1: the diagnostic said instance profiles share the 64-character role-name limit; AWS allows 128. Fixed at fc86c2f (message, comment, constant, and test); the check itself didn't change. The ticket text was corrected the same way.

**Choices:** Alex (2026-12-07): fix both of final review 4's findings and its nits in one ticket.

**Not covered:** a real node with a data volume; SELinux.

### Feature checks

**Linux cross-OS QA** (all on agent-node):
- qa-linux, codex/gpt-6.2-sol, at aed3ab8 (after 013): failed. Created nodes kept cloud-init's NOPASSWD sudo for the execution user; `keel-verify` skipped data-volume checks on created nodes; the example fleet used the wrong Kache secret name. A Fixer (codex/gpt-6.2-sol) made root the admin user, had base remove the grant, and had verify read volumes from OpenTofu state; Deslop maple/deepseek-v4-1-flash, then codex/gpt-6-luna. Round 2 at dcbbb1d failed: verify unlocked the whole fleet, so a missing unrelated secret blocked it. Round 3 passed at b09b83b; merged as 923bb5a.
- qa-linux-2, maple/glm-5-3-flash, passed at 923bb5a: keel-tools build, ansible-lint, `tofu fmt`, `keel-check`, 352 tests.
- qa-linux-3, claude/claude-opus-5-5, passed at 0573c62 (after 015): 366 tests, lint, `keel-check`, link rehearsal, `--help` for each command.
- qa-linux-4, maple/deepseek-v4-1-flash, passed at e6d69b3 (after 016): 374 tests, lint, link rehearsal, the `os: macos` rejection.
- qa-linux-5, claude/claude-opus-5-5, passed at 3d16b73 (after 017): 403 tests and rejection probes. Nits on the node-name message and one-character names went into 018.
- qa-linux-6, codex/gpt-6.2-sol, passed at 143e4af: 415 tests, `run-role runtime` and `agentfiles`, keel-tools build, lint, link rehearsal.

**macOS QA:** claude/claude-opus-5-5 on mac-mini failed at aed3ab8: `keel-onboard` requires Linux `pcscd`, the Tailscale.app CLI wasn't found, and several tests aren't portable. On 2026-12-06 Alex ruled that Keel runs only from Linux operator machines, so the run was closed as not applicable and the Mac findings were recorded as out of scope. Later QA skipped macOS.

**Final reviews:**
- 1, claude/claude-opus-5-5, failed at 923bb5a: runtime tasks wrote into the user's home as root and followed symlinks; a newer AMI would replace every EC2 node; the Tailscale login log sat at a fixed `/tmp` path; plus smaller items. Led to 015.
- 2, claude/claude-fable-5-2, failed at 0573c62: base set a macOS password to `!` via dscl; the AMI regex matched no real image; no test for the runtime `become` fix; no `nofail`. Led to 016.
- 3, claude/claude-opus-5-5, failed at e6d69b3: fstab mounts in the user's home could be redirected at boot; template syntax in fleet strings; unchecked `kache.bucket`; every secret in Ansible's environment; verify read user files as root; smaller notes. Led to 017.
- 4, claude/claude-opus-5-5, failed at 3d16b73: runtime verify failed on the symlinked containers path; agentfiles verify read as root; nits. Led to 018.
- 5, claude/claude-fable-5-2, passed at 143e4af. Its six non-blocking findings are follow-ups:
  1. An adopted node with a non-root admin user needs the `acl` package (`setfacl`); nothing installs or mentions it.
  2. The Kache role-name length check applies to every node, not just AWS nodes with a bucket.
  3. The Fedora gate uses `ansible_distribution`, which ansible-core plans to drop in 2.24, instead of `ansible_facts['distribution']`.
  4. `nofail` drops the mounts' ordering before `local-fs.target`, and the Paseo, Maple, and pull-timer user units have no `RequiresMountsFor`, so a missing volume can let writes land on the root disk.
  5. README drift: the node-name rule, the missing role-name cap, and which Proxmox resources the fleet name prefixes.
  6. Smaller AMI and adopt notes: `most_recent` spans all GA releases; the AMI filter is x86_64 only; an adopted rerun without `--data-device` rewrites `node.md` to say there's no data volume; two paths reach the same files with different SELinux labels.
  - Readability notes: the review-fix commits bundle several concerns and subject style changes partway; duplication (the `extra_vars` dict in `configure.py` and `verify.py`, the fleet-name derivation, the execution-user default, `find_ansible_playbook` in 11 test files, the dnf5 package selection); `configure()` and `verify()` each run about 150 lines; `test_role_become.py` is an allow-list.

On 2026-12-08 Alex chose to close out with these as documented follow-ups.
