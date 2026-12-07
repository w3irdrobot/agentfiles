---
id: "018"
status: planned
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
     on IAM role and instance-profile names (`aws-node/main.tf:69,101`). The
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

Not started.
