---
id: "003"
status: planned
depends_on: ["001"]
blockers: []
os: any
workload: light
---

# 003 — `keel ssh` offers the fleet's key files

## Outcome

With keys held in an SSH agent such as Bitwarden's, `keel ssh personal-1` and
`keel ssh personal-1 --user root` log in without the user naming a key, because
keel offers the fleet's own public keys.

## Scope

Included, in `keel/bin/keel` and `tests/test_keel_cli.py`:

- `keel ssh` picks `<fleet>/keys/root/` when the login user is `root` and
  `<fleet>/keys/agent/` otherwise. When that folder holds `.pub` files it runs
  `ssh -o IdentitiesOnly=yes -i <file> [-i <file> ...] <user>@<ip> [args after --]`,
  one `-i` per `.pub` in sorted order (D-025). With no `.pub` files there it
  runs plain `ssh <user>@<ip>` as today.
- Paths with spaces work; only `*.pub` files count.

Out of scope: writing the key files (004), any module change.

## Dependencies and decisions

- Depends on 001 (same file; the fleet comes from the current directory or
  `--fleet`).
- [Keel design](../design.md), *The `keel` CLI*.
- [D-025](../decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet).

## Implementation plan

1. Collect the `.pub` files for the login's folder and build the `ssh` options
   in a small function.
2. Tests with a stub `ssh` that records its arguments and a fleet directory
   holding key files.

## Acceptance criteria

- [ ] With `keys/agent/a.pub` and `keys/agent/b.pub`, `keel ssh personal-1`
      runs ssh with `-o IdentitiesOnly=yes -i <fleet>/keys/agent/a.pub -i
      <fleet>/keys/agent/b.pub` before `<exec_user>@<ip>`.
- [ ] With `--user root` it uses `keys/root/` instead; any other `--user` uses
      `keys/agent/`.
- [ ] With no `.pub` files in the folder (or no folder), ssh gets no `-o`/`-i`
      options; a non-`.pub` file in the folder is ignored.
- [ ] Arguments after `--` still reach ssh after the destination.
- [ ] `shellcheck`/`shfmt` clean; `python3 -m unittest discover -s tests -v`
      passes under `umask 022` with real `jq` on `PATH`.

## Validation plan

- `shellcheck keel/bin/keel`; `shfmt -d keel/bin/keel`
- `umask 022; PATH=<keel-tools>/bin:$PATH python3 -m unittest discover -s tests -v`

## Results

Not started.
