---
id: "004"
status: planned
depends_on: ["001", "002", "003"]
blockers: []
os: any
workload: light
---

# 004 — Consistent `--help` on every `keel` subcommand

## Outcome

`-h` and `--help` work the same way everywhere in `keel`: on the top level and
after any subcommand, they print usage and exit 0, and they never need
`keel-tools` to be built.

## Scope

Included:

- In `keel/bin/keel`, handle `-h` / `--help` for every subcommand (`init`,
  `plan`, `apply`, `destroy`, `output`, `ssh`, `version`) before tool lookup
  (`require_tools`) and before any other argument checks. Today
  `keel version --help` fails with "takes no arguments", and
  `keel <subcommand> --help` fails when `keel-tools` isn't built.
- Pick one shape for subcommand help and use it everywhere: either each
  subcommand prints its own short usage, or all of them print the shared usage.
  Don't leave a mix.
- `--help` after `--` is passed through to `tofu` / `ssh` unchanged, as it is
  today.
- Cover it in `tests/test_keel_cli.py`: for every subcommand, `-h` and `--help`
  exit 0 and print usage with `KEEL_TOOLS` pointing at an empty directory, and
  `keel plan <fleet> -- --help` still forwards `--help` to `tofu`.

Out of scope:

- Any other change to `keel`'s behavior, flags, or output.
- `TF_VAR_bootstrap_ssh_cidr` handling. The user ruled it out: port 22 stays
  open to the bootstrap `/32` until the Tailscale feature closes it.
- macOS. Keel runs from the user's Linux workstation for now.

## Dependencies and decisions

- Fix ticket from `keel-aws` final review, approved by the user on 2026-12-11.
- [Keel design](../design.md), *The `keel` CLI*.
- [D-017](../decisions.md#d-017--single-keel-cli-entry-point)

## Implementation plan

1. Add early `-h` / `--help` handling in `keel/bin/keel` so it runs before
   `require_tools` for every subcommand.
2. Make the help output consistent across subcommands.
3. Extend `tests/test_keel_cli.py`.

## Acceptance criteria

- [ ] `keel <sub> --help` and `keel <sub> -h` exit 0 and print usage for every
      subcommand, including `version`, with no `keel-tools` built.
- [ ] `keel --help`, `keel -h`, and `keel help` behave as before.
- [ ] Arguments after `--` (including `--help`) still reach `tofu` / `ssh`
      unchanged.
- [ ] `shellcheck keel/bin/keel` and `shfmt -d keel/bin/keel` are clean, and
      `python3 -m unittest discover -s tests -v` passes under `umask 022`
      with real `jq` on `PATH`.

## Validation plan

- `shellcheck keel/bin/keel`
- `shfmt -d keel/bin/keel`
- `umask 022; python3 -m unittest discover -s tests -v` with `jq` from
  `nix build .#keel-tools --out-link <tmp>` on `PATH`

## Results

Not started.
