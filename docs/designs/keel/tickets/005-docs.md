---
id: "005"
status: planned
depends_on: ["004"]
blockers: []
os: any
workload: light
---

# 005 — README and help match the new flow

## Outcome

`keel/README.md` walks a new user from nothing to SSH on a node with only
`keel` commands, and the root `README.md` lists `keel/`.

## Scope

Included:

- Rewrite `keel/README.md` to the `keel-ux` flow: workstation setup
  (`nix build .#keel-tools --out-link ~/.local/state/keel/tools`,
  `./link.py --tools … --keel`), AWS credentials in a sentence (any profile or
  environment OpenTofu's AWS provider reads), then from an empty fleet
  directory `keel init`, `keel plan --bootstrap-ssh`, `keel apply`,
  `keel ssh <fleet>-1`, `keel ssh <fleet>-1 --user root`,
  `keel ssh <fleet>-1 -- sudo -n true` (fails: no sudo), `keel ssh <fleet>-1 --
  lsblk` (shows the data volume), `keel destroy --yes`. Explain `keys/root/` and
  `keys/agent/`, adding a teammate's key, the pinned module `?ref=`, committing
  `terraform.tfstate` and `.terraform.lock.hcl`, and that the plan file is
  gitignored. Remove all copy/sed/local-path instructions.
- Add `keel/` to the directory tree at the top of the root `README.md` and
  point its Keel section at the new flow.
- Check that `keel --help` examples match the README; fix wording in `usage` if
  not.

Out of scope: code changes beyond help text; documenting planned subcommands as
if they exist.

## Dependencies and decisions

- Depends on 004.
- [Keel design](../design.md), *What using it looks like*.
- D-023 through D-028 in the [decision log](../decisions.md).

## Implementation plan

1. Rewrite `keel/README.md`.
2. Update the root `README.md` tree and Keel section.
3. Compare against `keel --help`.

## Acceptance criteria

- [ ] Every command in `keel/README.md` exists with those flags in
      `keel/bin/keel` (check against `keel --help` and the tests).
- [ ] No README text tells the user to copy the template, run `sed`, or edit a
      module `source` path to get started.
- [ ] The root `README.md` tree lists `keel/`.
- [ ] `python3 -m unittest discover -s tests -v` still passes under
      `umask 022`.

## Validation plan

- Read both READMEs against `keel --help`.
- From an empty temporary directory, run the README's `keel init` line with
  flags and stubbed tools as in 004's tests to confirm it works as written.

## Results

Not started.
