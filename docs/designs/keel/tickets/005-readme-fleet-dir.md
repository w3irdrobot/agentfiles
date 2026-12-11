---
id: "005"
status: planned
depends_on: []
blockers: []
os: any
workload: light
---

# 005 — README runs the live trial from the fleet directory

## Outcome

`keel/README.md` tells the reader to `cd` into their fleet directory and run
every live-trial command against `.`, instead of tying the commands to
`~/projects`.

## Scope

Included, in `keel/README.md` only:

- "Start a fleet from the example": after the `cp -r` line, add back
  `cd ~/projects/fleets/personal/`.
- "Live trial": drop "run these from `~/projects`, so `fleets/personal`
  resolves…". Say the commands run from the fleet directory, and that the
  fleet argument is any path to it (`.` here).
- Change every `fleets/personal` in the live-trial commands to `.`
  (`keel init .`, `keel plan . --bootstrap-ssh`, `keel apply . --bootstrap-ssh`,
  `keel ssh . builder-1`, the `sudo -n true` and `--user root` lines,
  `keel destroy .`).

Out of scope: any code change, `--bootstrap-ssh` behavior (the user kept it
opt-in), or other README sections.

## Acceptance criteria

- [ ] The copy step `cd`s into the fleet directory, and every live-trial
      command uses `.` as the fleet.
- [ ] No README text says the commands must run from `~/projects`.
- [ ] `keel init .` and `keel ssh . builder-1` work from a fleet directory
      (check with stub `tofu`/`ssh` and real `jq`).
- [ ] `python3 -m unittest discover -s tests -v` still passes under `umask 022`.

## Validation plan

- Read the README diff.
- Run `keel init .` and `keel ssh . builder-1` from a scratch fleet directory
  with stub `tofu`/`ssh`.
- `umask 022; python3 -m unittest discover -s tests -v`

## Results

Not started.
