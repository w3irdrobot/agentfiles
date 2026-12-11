---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — Commands default to the current fleet; apply runs a saved plan

## Outcome

From inside a fleet directory the user runs `keel plan --bootstrap-ssh`,
`keel apply`, `keel ssh personal-1`, and `keel destroy --yes` with no fleet path.
`keel apply` applies exactly the plan `keel plan` saved.

## Scope

Included, in `keel/bin/keel` and `tests/test_keel_cli.py`:

- Drop the positional fleet argument from every subcommand. The fleet is the
  current directory, or `--fleet <dir>` (D-023). `keel ssh` takes `<node>` as
  its only positional argument. A leftover positional argument is a usage error.
- `keel plan` runs `tofu -chdir=<fleet> plan -out=tfplan [args after --]`.
- `keel apply` runs `tofu -chdir=<fleet> apply [args after --] tfplan`. If
  `<fleet>/tfplan` doesn't exist, it fails with a message telling the user to
  run `keel plan` first, without calling tofu (D-027).
- `--bootstrap-ssh` and `--ssh-cidr` are accepted on `plan` only. On `apply`
  they're a usage error that says to pass them to `keel plan`.
- `keel destroy --yes` / `-y` adds `-auto-approve`; without it destroy runs as
  today and prompts.
- Update `usage` and the examples in it to the new forms.

Out of scope: `keel init` scaffolding (004), key files in `keel ssh` (003),
README (005), any module or template change.

## Dependencies and decisions

- [Keel design](../design.md), *The `keel` CLI*.
- [D-023](../decisions.md#d-023--commands-work-on-the-current-directory),
  [D-027](../decisions.md#d-027--apply-runs-only-a-saved-plan),
  [D-017](../decisions.md#d-017--single-keel-cli-entry-point),
  [D-020](../decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user).

## Implementation plan

1. Replace the fleet positional with a `fleet` defaulting to `.` plus a
   `--fleet <dir>` option in `parse_args`; keep `require_value` for it.
2. Add the plan file handling to `plan`/`apply` and the `--yes` flag to
   `destroy`; restrict the bootstrap flags to `plan`.
3. Rewrite the affected tests in `tests/test_keel_cli.py` (stub `tofu` records
   its arguments, as today) and update `usage`.

## Acceptance criteria

- [ ] `keel plan`, `keel apply`, `keel destroy`, `keel output`, and `keel init`
      with no fleet argument call tofu with `-chdir=.`; with `--fleet <dir>` they
      use `-chdir=<dir>`.
- [ ] `keel plan` passes `-out=tfplan`; `keel apply` passes `tfplan` as the last
      argument; `keel apply` with no `tfplan` in the fleet exits non-zero,
      mentions `keel plan`, and never runs tofu.
- [ ] `keel apply --bootstrap-ssh` and `keel apply --ssh-cidr …` fail with a
      usage error; `keel plan --bootstrap-ssh` still exports
      `TF_VAR_bootstrap_ssh_cidr=<ip>/32`.
- [ ] `keel destroy --yes` and `keel destroy -y` pass `-auto-approve`; plain
      `keel destroy` doesn't.
- [ ] `keel ssh personal-1` uses the current directory as the fleet;
      `keel ssh` with no node and `keel plan extra` both fail with usage errors.
- [ ] `--help` / `-h` on every subcommand still works without the tools.
- [ ] `shellcheck keel/bin/keel` and `shfmt -d keel/bin/keel` are clean;
      `python3 -m unittest discover -s tests -v` passes under `umask 022` with
      real `jq` on `PATH`.

## Validation plan

- `shellcheck keel/bin/keel`; `shfmt -d keel/bin/keel`
- `umask 022; PATH=<keel-tools>/bin:$PATH python3 -m unittest discover -s tests -v`
  with `<keel-tools>` from `nix build .#keel-tools --out-link <tmp>`.

## Results

Not started.
