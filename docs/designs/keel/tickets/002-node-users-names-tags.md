---
id: "002"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 002 — Node module: `agent` user, separate root keys, tags

## Outcome

`keel/tofu/modules/aws-node` creates an `agent` execution user by default, gives
`root` and that user separate key lists, and tags its AWS resources for
grouping.

## Scope

Included, in `keel/tofu/modules/aws-node/` and `tests/test_keel_aws_tofu.py`:

- `exec_user` defaults to `agent` (same validation; still no sudo) (D-028).
- Replace `ssh_public_keys` with `root_ssh_public_keys` and
  `exec_ssh_public_keys`, each a non-empty `list(string)`. The cloud-init
  template installs the first for `root` and the second for the execution user.
  Keep `user_data_replace_on_change = true`.
- Keep the existing `Name` tags (`<name>`, `<name>-data`, `<name>-kache`). No
  random suffix: AWS IDs keep resources unique and the Kache IAM role's name is
  already AWS-generated (D-026).
- Tag the instance, data volume, and Kache role and profile with
  `keel:node = var.name` and `keel:os = "fedora"`, plus `keel:purpose` when the
  new optional `purpose` variable (default `null`) is set.
- Update the module's tests for the above, including the cloud-init key split.

Out of scope: `aws-network` (its names come from the fleet's `fleet_name` in
004 and need no change here), the fleet template (004), `keel` itself.

## Dependencies and decisions

- [Keel design](../design.md), *Creating an AWS node* and *Boundaries and
  trust*.
- [D-026](../decisions.md#d-026--one-fleet-name-drives-node-names-and-tags),
  [D-028](../decisions.md#d-028--the-execution-user-is-agent-and-root-has-its-own-keys),
  [D-020](../decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user),
  [D-007](../decisions.md#d-007--no-luks-in-the-guest).
- The fleet module shape the old example used (`keel/examples/aws-fleet/main.tf`)
  will break on the renamed variable. Ticket 004 replaces that example, so
  leave it alone here unless the test suite needs it to keep passing; if so,
  update only its variable names.

## Implementation plan

1. `variables.tf`: `exec_user` default, the two key lists, `purpose`.
2. `main.tf`: tags; `templates/cloud-init.yaml.tftpl`: per-user key lists.
3. `tests/test_keel_aws_tofu.py`: update and add tests.

## Acceptance criteria

- [ ] `exec_user` defaults to `agent`; the cloud-init template creates it with
      `sudo: false` and `lock_passwd: true`, as before.
- [ ] Cloud-init installs `root_ssh_public_keys` for `root` and
      `exec_ssh_public_keys` for the execution user, and nothing else. Both
      lists reject being empty.
- [ ] The instance and data volume carry `keel:node`, `keel:os = fedora`, and
      `keel:purpose` only when `purpose` is set.
- [ ] `tofu fmt -check -recursive keel/tofu` and
      `tofu init -backend=false && tofu validate` on a temporary copy of
      `keel/tofu/modules/aws-node` pass with the pinned tofu.
- [ ] `python3 -m unittest discover -s tests -v` passes under `umask 022`.

## Validation plan

- `tofu fmt -check -recursive keel/tofu` and `tofu init -backend=false && tofu
  validate` in a temporary copy, using `tofu` from
  `nix build .#keel-tools --out-link <tmp>`. Leave no `.terraform` in the repo.
- `umask 022; python3 -m unittest discover -s tests -v`

## Results

Not started.
