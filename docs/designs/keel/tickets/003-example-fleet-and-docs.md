---
id: "003"
status: planned
depends_on: ["001", "002"]
blockers: []
os: any
workload: light
---

# 003 — Example AWS fleet root and documentation

## Outcome

A working example AWS fleet root under `keel/examples/aws-fleet/` shows how to
compose `aws-network` and `aws-node` directly in `.tf` files and export the
`nodes` output map `keel ssh` expects, backed by concise setup and live-trial
instructions in `keel/README.md` and a pointer in the root `README.md`.

## Scope

Included:

- Create `keel/examples/aws-fleet/` (`versions.tf`, `variables.tf`, `main.tf`,
  `outputs.tf`):
  - Composes `../../tofu/modules/aws-network` and `../../tofu/modules/aws-node`
    for a sample node (`builder-1`) with placeholder non-secret defaults
    (region, instance type, SSH public keys variable).
  - Declares `variable "bootstrap_ssh_cidr"` (default `null`) so
    `keel plan/apply --bootstrap-ssh` wires straight into `aws-network`.
  - Exports `output "nodes"` keyed by node name (`builder-1`) with the fields
    `keel ssh` and future Ansible inventory read (`instance_id`, `public_ip`,
    `private_ip`, `admin_user`, `exec_user`, `data_device_name`).
- Write `keel/README.md`:
  - Concise workstation setup (`nix build .#keel-tools --out-link ~/.local/state/keel/tools`
    and `./link.py --tools ... --keel`).
  - How to copy `keel/examples/aws-fleet/` into a private fleet repository and
    point module sources at a pinned `agentfiles` path or Git ref.
  - Step-by-step live trial commands (`keel init`, `keel plan --bootstrap-ssh`,
    `keel apply --bootstrap-ssh`, `keel ssh <fleet> builder-1`, verifying
    `w3irdrobot` has no sudo and `--user root` connects with the key, and
    `keel destroy`).
- Add a brief Keel pointer in the root `README.md` alongside Capstan.
- Extend `tests/test_keel_cli.py` with a contract check verifying that the
  keys exported by `keel/examples/aws-fleet/outputs.tf` match what `keel ssh`
  reads (`nodes.<name>.public_ip` and `nodes.<name>.exec_user`).

Out of scope:

- Deleting the eight old node skills or `SETUP.md` (deferred until Keel builds
  a full node end to end).
- Documenting unbuilt subcommands (`onboard`, `configure`, `verify`) as if they
  already exist—keep `keel/README.md` accurate to what `keel-aws` ships.

## Dependencies and decisions

- Depends on `001` and `002`.
- [Keel design](../design.md)
- [D-017](../decisions.md#d-017--single-keel-cli-entry-point)
- [D-018](../decisions.md#d-018--fleet-and-node-definitions-stay-in-opentofu-tf-files)
- [D-019](../decisions.md#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)

## Implementation plan

1. Create `keel/examples/aws-fleet/` (`versions.tf`, `variables.tf`, `main.tf`,
   `outputs.tf`) referencing the modules from `002`.
2. Write `keel/README.md` and add a short pointer in `README.md`.
3. Add the output-shape contract test in `tests/test_keel_cli.py`.
4. Format and validate `keel/examples/aws-fleet` with pinned `tofu` from
   `.#keel-tools` (using a temporary copy so no `.terraform` directory stays in
   the repo) and run the full unittest suite.

## Acceptance criteria

- [ ] `tofu fmt -check -recursive keel/examples` passes cleanly.
- [ ] `tofu init -backend=false && tofu validate` passes on a temporary copy
      of `keel/examples/aws-fleet` (with relative module paths resolving to
      `keel/tofu/modules/`).
- [ ] `keel/examples/aws-fleet/outputs.tf` exports `nodes` with `public_ip` and
      `exec_user` (plus `admin_user`, `instance_id`, `private_ip`,
      `data_device_name`), matching `keel ssh`.
- [ ] `keel/README.md` documents only what `keel-aws` actually ships and gives
      copy-pasteable setup and live-trial commands.
- [ ] `python3 -m unittest discover -s tests -v` passes offline.

## Validation plan

- `tofu fmt -check -recursive keel/examples` (using `tofu` from `nix build .#keel-tools`)
- Validate a temporary copy of the repo (or temp dir with symlinks to
  `keel/tofu/modules`) with `tofu init -backend=false && tofu validate`.
- `python3 -m unittest discover -s tests -v`

## Results

Not started.
