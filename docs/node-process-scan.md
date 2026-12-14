# Administrator process scan for executable previews

`scripts/node-process-scan.py` is a self-contained Python standard-library script.
Run a reviewed, root-owned copy with `/usr/bin/python3 -I -S`. Isolated mode
ignores Python environment overrides and the source directory; `-S` skips site
startup hooks. Do not grant capabilities to Python or change ptrace settings.

The script reads `/proc` executable links, mapped-file identities and open-file
metadata across all process owners. Its JSON includes only device/inode pairs,
scan completeness, process count, node/boot identity, target UID and monotonic
timestamps. It never reads process memory, arguments, environments or file
contents through process descriptors; it does not attach, signal, stop, delete,
install or reconfigure anything. Permission failures and timeouts fail closed.

The report goes to stdout. The administrator should redirect it into a root-owned
directory such as `/run/node-cleanup` (0750, group `w3irdrobot`), then make the
report root-owned, group `w3irdrobot`, mode 0640. A failed scanner can still emit
an incomplete report; that report cannot complete a preview.

Immediately run the staged `node-cleanup.py` as the build user:

```bash
python3 /path/to/staged/node-cleanup.py --scope agent-executables \
  --process-snapshot /run/node-cleanup/process-references.json --dry-run
```

The consumer requires a regular root-owned report without group/world write
permission or symlink components. It checks the schema, complete privileged
census, all-process scope, target UID, host, boot and timestamps. Evidence expires
ten minutes after scan start. A saved preview records the report's SHA-256 and
scan times.

The snapshot only supports a non-deleting preview. Processes and files can change
after a scan; root ownership and a short lifetime do not make an old observation
safe for deletion. Existing active-build and Cargo-lock checks remain mandatory.
`--process-snapshot` is rejected for incremental cleanup and every apply mode.

The test suite exercises actual process references and producer/consumer JSON,
with root ownership mocked only in unit tests. The first real privileged run
must be performed by the operator; an unprivileged test is not proof that root
can inspect every process on the live node. Node-local staged copies do not
replace the installed cleanup script.
