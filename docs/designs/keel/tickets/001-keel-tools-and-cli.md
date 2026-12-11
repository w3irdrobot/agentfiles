---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — Pinned Keel tools and single `keel` CLI

## Outcome

A workstation can build `keel-tools` (`opentofu`, `jq`) from `flake.nix`, link
one `~/.local/bin/keel` binary via `link.py --keel`, and run discoverable
OpenTofu and SSH subcommands (`keel --help`, `keel version`, `keel init`,
`keel plan`, `keel apply`, `keel destroy`, `keel output`, `keel ssh`) against
any fleet directory.

## Scope

Included:

- Add `keel-tools` to `flake.nix` (`opentofu`, `jq`) for `x86_64-linux`,
  `aarch64-linux`, and `aarch64-darwin`, leaving `capstan-tools` and `default`
  unchanged.
- Add `--keel` to `link.py` so it links `~/.local/bin/keel` to `keel/bin/keel`,
  with existing preflight conflict checks and stale-link cleanup. Rehearse
  `--keel` in `.github/workflows/check.yml` and cover it in `tests/test_link.py`.
- Implement `keel/bin/keel` as a single executable Bash script following the
  `bash-conventions` skill (`set -euo pipefail`, opt-in `DEBUG=1`, thin `main`
  and focused functions, ShellCheck and `shfmt` clean):
  - Resolves pinned `tofu` and `jq` from `${KEEL_TOOLS:-$HOME/.local/state/keel/tools}/bin`,
    failing with the exact `nix build .#keel-tools --out-link ...` command if
    missing.
  - Subcommands:
    - `help`, `--help`, `-h`: clear usage summary of every subcommand and flag.
    - `version`: print pinned `tofu` and `jq` versions.
    - `init <fleet> [-- ...]`: run `tofu -chdir=<fleet> init ...`.
    - `plan <fleet> [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]`: run
      `tofu -chdir=<fleet> plan ...`.
    - `apply <fleet> [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]`: run
      `tofu -chdir=<fleet> apply ...`.
    - `destroy <fleet> [-- ...]`: run `tofu -chdir=<fleet> destroy ...`.
    - `output <fleet> [-- ...]`: run `tofu -chdir=<fleet> output ...`.
    - `ssh <fleet> <node> [--user <user>] [-- ...]`: read `tofu -chdir=<fleet>
      output -json nodes`, extract `.["<node>"].public_ip` and default
      `.["<node>"].exec_user` (overridden by `--user`), and exec
      `ssh "<user>@<public_ip>" ...`.
  - On `plan` and `apply`, `--bootstrap-ssh` fetches the workstation's public
    IPv4 address from `${KEEL_IP_URL:-https://checkip.amazonaws.com}` using
    `curl -fsS`, trims whitespace, checks it is a valid IPv4 address, and
    exports `TF_VAR_bootstrap_ssh_cidr="<ip>/32"`. `--ssh-cidr <cidr>` exports
    that CIDR directly. Reject passing both flags together.
- Add fast, offline unit tests in `tests/test_keel_cli.py` using stub `tofu`,
  `jq`, `curl`, and `ssh` executables so `python3 -m unittest discover -s tests`
  runs without Nix or network access.

Out of scope:

- OpenTofu modules (`002`) and example fleet / README (`003`).
- Bitwarden, YubiKey, encrypted state, Ansible, and Proxmox.
- Separate `keel-*` commands on `PATH`.
- Hardening against malicious fleet directories or operator inputs (per the
  design's Boundaries and trust section).

## Dependencies and decisions

- [Keel design](../design.md) (especially *What using it looks like*,
  *Boundaries and trust*, and *The `keel` CLI*)
- [D-017](../decisions.md#d-017--single-keel-cli-entry-point)
- [D-018](../decisions.md#d-018--fleet-and-node-definitions-stay-in-opentofu-tf-files)
- [D-019](../decisions.md#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)
- [D-020](../decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user)

## Implementation plan

1. Update `flake.nix` to define `keelTools` (`pkgs.opentofu`, `pkgs.jq`) and
   export `packages.<system>.keel-tools`.
2. Update `link.py`, `tests/test_link.py`, and `.github/workflows/check.yml` to
   support `--keel` linking `~/.local/bin/keel -> keel/bin/keel` cleanly and
   idempotently.
3. Create `keel/bin/keel` (proposed) implementing tool lookup, `--help`,
   `version`, `init`, `plan`, `apply`, `destroy`, `output`, `ssh`, and
   `--bootstrap-ssh` / `--ssh-cidr`.
4. Add `tests/test_keel_cli.py` (proposed) covering help output, missing tools
   hint, argument forwarding, `--bootstrap-ssh` / `--ssh-cidr` handling and
   mutual exclusion, `ssh` lookup with default `exec_user` and `--user root`,
   missing node/IP errors, and unknown subcommands.

## Acceptance criteria

- [ ] `nix build .#keel-tools --no-link` succeeds and provides working `tofu`
      and `jq` binaries.
- [ ] `./link.py --home <tmp> --tools maple --keel` links `<tmp>/.local/bin/keel`
      to `keel/bin/keel` and is idempotent on a second run.
- [ ] `keel --help` lists all subcommands (`init`, `plan`, `apply`, `destroy`,
      `output`, `ssh`, `version`) and exits 0.
- [ ] `keel plan <fleet> --bootstrap-ssh` sets `TF_VAR_bootstrap_ssh_cidr` to
      `<ip>/32` from the IP lookup; `--ssh-cidr <cidr>` passes `<cidr>`
      directly; omitting both leaves `TF_VAR_bootstrap_ssh_cidr` unset; passing
      both fails non-zero.
- [ ] `keel ssh <fleet> <node>` invokes `ssh <exec_user>@<public_ip>` from
      `tofu output -json nodes`, honors `--user`, and fails cleanly when the
      node or `public_ip` is missing.
- [ ] `shellcheck keel/bin/keel` and `shfmt -d keel/bin/keel` pass with zero
      warnings, and `python3 -m unittest discover -s tests -v` passes offline.

## Validation plan

- `shellcheck keel/bin/keel`
- `shfmt -d keel/bin/keel`
- `python3 -m unittest discover -s tests -v`
- `nix build .#keel-tools --no-link`
- Rehearse the `link.py --keel` check from `.github/workflows/check.yml` against
  a temporary directory.

## Results

Not started.
