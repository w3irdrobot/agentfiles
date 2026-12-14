---
id: "003"
status: checks pending
depends_on: ["002"]
blockers:
  - "Operator must run the root scanner; privileged live-node visibility remains unverified."
---

# Old Agent executable preview

Accepted scope, 2026-12-01: implement and test a preview of hashed ELF
executables older than seven days in Agent's shared debug `deps/` directories.
This scope has no apply mode. The existing incremental apply mode rejects its
reports as well. No deployment or real-cache deletion is implied.

```bash
node-cleanup --scope agent-executables --dry-run
```

The shared `deps/` directory references about 529 GiB, including 385 GiB of
executables. Libraries are not the main source of growth: 149 `maple_agent-*`
executables reference 283 GiB, and 45 `store_bench-*` executables reference 50 GiB.
These are allocated-byte observations, not exclusive/reclaimable-space promises.

The preview uses the existing Agent cache boundary, seven-day cutoff, Cargo
locks, private history and build-activity guard. It only selects direct owned
regular files with Cargo-style 16-hex suffixes, executable permissions and ELF
magic. It preserves scripts, libraries, symlinks, recent files, incremental state
and checkout-local outputs. Candidate metadata includes inode, mode, size,
timestamps and hardlink count; estimates deduplicate candidate hardlinks.

Running, mapped and open files are retained by device/inode, including references
through other names. The Linux census reads this user's `/proc` executable links,
maps and descriptors without recording arguments or mapped paths. Missing
processes/descriptors are expected races; unreadable process state blocks the
preview. This is a snapshot, not a lock against launching a binary directly later.
Modification age does not establish that Cargo no longer needs the output.

## Validation and limitations

The gate is `python3 -m unittest discover -s tests`. Unit checks use actual ELF
files, running child processes, open descriptors, mappings, Cargo locks and saved
reports. Their census is restricted to test-owned processes so a non-dumpable
desktop service does not make unit results machine-dependent. Permission-denied
checks separately establish fail-closed behavior.

An opt-in test uses the node's real pinned Cargo to produce test executables,
previews the actual output, removes only those disposable scratch executables
under Cargo locks, runs unchanged tests, then edits the source and rebuilds. This
does not authorize or implement production unlinking. Existing lock contention
checks still exercise Cargo in both directions. The new producer/consumer test
isolates activity and process checks to its scratch cache; it does not establish
that the live node is idle or fully inspectable.

The actual node has non-inspectable same-user processes including `maple-agent`.
The full census must remain blocked until a process-inspection approach with
adequate permissions is agreed on. Do not change ptrace policy, escalate
privileges or ignore those processes automatically.

Consumer testing exposed an important distinction: Cargo can use checkout-local
final outputs without recreating a missing executable in the shared intermediate
directory. An unchanged successful Cargo command is not proof that the shared
file was restored. The changed-source test must exercise compilation as well.

No independent reviewer was used; this slice does not authorize delegation.

## Results — 2026-12-01

- Local full suite: 85 tests ran, 81 passed and four opt-in Cargo checks skipped.
- Targeted node suite: 17 passed using Cargo 1.98.0 from Agent's pinned Nix
  environment. These cover all executable-preview tests, the real Cargo
  producer/consumer test and both lock-contention directions.
- An earlier full-node suite had three failures because unrelated active builds
  tripped the global activity guard. No processes were stopped to clear it.
- The actual staged preview refused active builds and saved an incomplete report
  at `~/.local/state/node-cleanup/history/2026-12-01/1afdb290-e476-4b2f-9614-9ee1971add4f.json`.
  A separate census confirmed process 1216 (`systemd`) could not be inspected.
  Zero candidates in that report is not a completed inventory.
- The real-Cargo scratch test initially expected every shared executable to
  reappear on an unchanged build. That assertion failed; the test now checks
  unchanged test execution and changed-source recompilation separately.
- Staging directories `~/.cache/executable-preview-validation-pc2s_qhp`,
  `~/.cache/executable-preview-validation-330bj156` and
  `~/.cache/executable-preview-validation-9ff0l6x2` were removed and absence verified.
- The installed node script remains at SHA-256
  `1291377bb886148f48ae56ccc3e7d663de1d53d8bbc0eda676d532658ee8a388`.
  No installation, configuration change, commit or real-cache deletion occurred.

Implementation is available for review, but full-node checks remain pending.
Executable deletion requires a separate implementation and approval after the
process-visibility blocker is resolved.

## Administrator snapshot — accepted 2026-12-01

Alex approved preparing a standalone read-only scanner to run himself as root.
`scripts/node-process-scan.py` emits inode references and scan metadata, without
loading shared project code. A reviewed root-owned copy is run with isolated
system Python. The unprivileged preview accepts its root-owned report with
`--process-snapshot`; reports expire after ten minutes and cannot authorize any
apply mode. Existing build guards and Cargo locks still apply.

See [the operator guide](../../node-process-scan.md) for the trust boundary and
report handling. Preparing/staging the scripts does not authorize running root
commands or replacing the installed cleanup tool.

Validation of the snapshot extension: 100 local tests ran (96 passed, four
opt-in Cargo checks skipped). All 32 targeted node tests passed with the pinned
Cargo 1.98.0 environment. Ownership and effective UID are mocked only in unit
checks; no root execution occurred. Validation scratch
`~/.cache/root-process-scan-validation-ompsqll7` was removed and absence verified.

The scanner, preview consumer and operator guide are staged privately at
`agent-node:~/.local/state/node-cleanup/tools/executable-preview-20261201/`.
Scanner SHA-256:
`75937efd2cec3c3f62afe2e3266e3811b66b5ae49fbeed9db19cb7eeb2e2f7ff`.
The installed cleanup script is unchanged. The administrator should copy the
scanner into a root-owned location, verify this checksum, inspect it and run it
with isolated system Python. Only the preview consumer runs as `w3irdrobot`.
