---
id: "002"
status: ready for review
depends_on: []
blockers: []
---

# 002 — Reviewed cleanup of old Agent incremental state

Accepted 2026-11-23: add a seven-day incremental-only preview/apply mode to the
already deployed report tool. This slice uses the existing history helpers;
workspace retirement and generic build-output deletion remain out of scope.
Authorization is to implement, test and preview, **not apply to the real cache**.

```bash
node-cleanup --scope agent-incremental --dry-run --json
# After reviewing and approving the saved preview:
node-cleanup --scope agent-incremental --apply --plan /path/to/preview.json
```

## Contract

- Only direct Rust namespace directories in the shared Agent cache's
  `<host>/rust-<version>/debug/incremental/` roots are eligible.
- Select namespaces whose newest recursive mtime is at least seven days old.
  This is modification age, not proof of last use. Unknown names, symlinks,
  non-file entries, foreign ownership and cross-filesystem trees are retained.
- Preserve source/workspaces, dependencies, final binaries, container data,
  credentials, all build metrics, cleanup history and the collector.
- Reject active build processes. Exclusively flock the existing build-directory
  `.cargo-build-lock` and any legacy/artifact locks for the full operation.
  Missing/busy/unsupported locks prevent cleanup. Never unlink lock files.
- Apply requires a private, complete preview from this node/user inside the
  history directory. No new candidates are added. Recheck directory identity and
  recursive metadata under the locks; skip changed candidates.
- Persist start metadata and fsynced item-start/item-result events before
  advancing. Stop on the first removal/audit failure. Preserve partial outcomes;
  SIGKILL can leave an unfinished journal and partial namespace deletion.
- Final reports distinguish completion, skips and failure, and measure actual
  free-space delta. Estimates deduplicate candidate hardlinks but aren't Btrfs
  exclusive/reclaimable byte counts. Unrelated activity can affect free space.
- Default workspace reports and their protection rules are unchanged.

The locks are cooperative, not protection against simultaneous manual changes.
The implementation does not attempt to infer last access from atime or stop
agents/services. Generated cache state may be rebuilt after cleanup.

## Validation

Use real pinned Cargo to verify lock contention in both directions and feed
actual compiler-produced incremental namespaces through preview, apply and a
subsequent rebuild. Small disposable fixtures exercise retention, private
history, scope rejection, metadata changes, hardlinks, interruptions and partial
failure. Then run a full-size preview against the node's real cache without
deleting it, checking that metrics and namespace paths remain intact.

The repository's gate is `python3 -m unittest discover -s tests`. Cargo integration
tests additionally require `NODE_CLEANUP_TEST_CARGO` and
`NODE_CLEANUP_TEST_BUILD_ROOT` pointing to the pinned executable and approved build
disk. Leave TMPDIR unchanged. Dispose only of test-owned scratch and verify its
removal. Source lives in agentfiles, not the old dotfiles checkout.
Run these integration/CLI checks while the node is idle: their real activity
checks intentionally refuse even disposable cleanup if another build starts.

## Results — 2026-11-23

The scoped apply mode and updated node-local README are deployed; the old copies
are preserved in the node's private `backups/` directory. Configuration, shared
agent instructions and repositories on the node were not updated.

- Local full suite: 70 tests ran; 67 passed and three opt-in Cargo tests were skipped.
- Initial node cleanup suite: all 50 tests then present passed with the pinned
  Cargo 1.98.0, including real lock contention in both directions, pruning
  compiler-produced scratch namespaces and rebuilding afterward.
- The later full 70-test node run had 68 passes and two failures because the
  guard refused cleanup when SDK Cargo, Rust and Clang jobs started during
  validation. This is not a completed idle-node validation run.
- Test staging/build directories
  `~/.cache/node-cleanup-validation-ni05055r` and
  `~/.cache/node-cleanup-validation-lf4fx9i_` were removed and absence verified.

The actual-cache preview was saved as
`~/.local/state/node-cleanup/history/2026-11-23/ec176640-0eaf-4c97-87a3-775b1067ed18.json`.
It correctly refused while Cargo/Clippy jobs were active, with
`checks_complete: false`. Its zero candidate count is **not** a completed
inventory or a reclaimable-space estimate. All 15,514 prior Cargo record files
remained present with unchanged prior contents; no incremental namespace paths
were removed. Observed free space was about 125.6 GiB.

After the SDK jobs finished, the retry passed all 70 tests on the node, including
the three real-Cargo integration checks. Its test staging/build-output directory
`~/.cache/node-cleanup-validation-aug9nkqy` was removed and absence verified.

The completed real-cache dry run is saved at
`~/.local/state/node-cleanup/history/2026-11-23/780c3e14-f102-433b-a6a7-086e23416cd2.json`.
It returned exit 0 with `checks_complete: true`, selecting 1,335 namespaces with
427.7 GiB of allocated blocks referenced by candidates, deduplicating hardlinks.
It retained 389 namespaces modified within seven days. Actual Btrfs reclaimable
space can be smaller. The saved JSON matches command output; all 15,516 prior
Cargo metric files retained their contents and no real incremental namespace
paths were removed. Free space was about 125.3 GiB.

Next: review/approve that exact preview before applying it to the real cache.
No real-cache deletion has been performed; implementation and dry-run approval
do not authorize the separate apply step.
