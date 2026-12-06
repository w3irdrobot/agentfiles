# Keel Ansible roles

Each role under `roles/<name>/` installs one part of a node and carries its own
verification checks and manual steps, so `keel-verify` and `tests/run-role` pick
up new roles without being edited.

## Role layout

```text
roles/<name>/
  defaults/main.yml   # optional defaults (shared keel_* variable prefix)
  tasks/main.yml      # idempotent setup applied by keel-configure
  tasks/verify.yml    # read-only checks run by keel-verify and run-role
  keel.yml            # optional manual steps metadata read by keel-verify
```

## `tasks/verify.yml` contract

`keel-verify` runs `tasks/verify.yml` for every selected role through
`verify.yml` (using `include_role` with `tasks_from: verify.yml`, so the role's
`defaults/main.yml` is loaded automatically).

Rules for `tasks/verify.yml`:

- **Read-only.** Never modify the node. Every `command` or `shell` task must set
  `changed_when: false`. `keel-verify` fails if Ansible reports any changed tasks.
- **Clear failures.** Fail with `ansible.builtin.assert` (`fail_msg`) or
  `ansible.builtin.fail` (`msg`) naming the broken check. `keel-verify` rescues
  each role independently and prints the failing task and message in its report.
- **No secrets.** `keel-verify` does not unlock Bitwarden or pass
  `KEEL_SECRET_*` variables. Checks must work without secret values.
- **Reboot status.** A role may set `keel_reboot_pending: true` (and an optional
  `keel_reboot_reason` string) to report that a reboot is pending. `keel-verify`
  prints this in its summary without treating a pending reboot as a role failure
  ([D-011](../../docs/designs/keel/decisions.md#d-011--os-updates-install-automatically-and-never-reboot)).
- **Manual step details.** A role may add entries to `keel_manual_details`
  (keyed by `<role>/<step>`) to display node-generated details such as an SSH
  signing public key under an awaiting manual step.

## Variables passed by `keel-configure` and `keel-verify`

Both commands pass the same node variables to every role: `keel_node_name`,
`keel_provider`, `keel_execution_user`, `keel_root_public_key`,
`keel_execution_public_key`, `keel_data_device`, `keel_data_volume_id`,
`keel_git_name`, `keel_git_email`, `keel_git_token_configured`, and
`keel_roles`. `keel_data_volume_id` carries a created AWS node's EBS volume
ID, which the base role resolves to the node's device; `keel-verify` always
passes it empty, because reading the OpenTofu output needs the fleet's
secrets. `keel-configure` also passes fleet secrets through `KEEL_SECRET_*`
environment variables; any task touching `KEEL_SECRET_*` must set
`no_log: true`.

## `keel.yml` contract

Roles that leave interactive work for the operator declare it in `keel.yml` at
the role's root. Roles with no manual steps omit `keel.yml`.

```yaml
---
manual_steps:
  - name: tailscale-login
    description: Join {node} to the tailnet and open the login link it prints
    command: ssh root@{host} tailscale up
    check: tailscale status --peers=false
```

Fields on each entry in `manual_steps`:

- `name` (required): lowercase slug (`[a-z][a-z0-9-]*`), unique within the role.
  Used in the per-role status line (`<role>: awaiting <name>`).
- `description` (required): short sentence telling the operator what to do.
- `command` (optional): exact command to run.
- `page` (optional): exact URL to open. At least one of `command` or `page` must
  be set.
- `check` (optional): read-only command run on the node as root (no shell).
  Exit 0 marks the step as done; any other exit marks it as awaiting. Steps
  without `check` always print as awaiting.
- `unless_secret` (optional): fleet secret name (from `fleet.yaml`'s `secrets`
  list). When the fleet lists that secret, `keel-verify` omits this manual step
  because Keel configures it automatically.

`description`, `command`, `page`, and `check` expand `{node}`, `{host}`,
`{user}`, and `{execution_user}`.

## Testing a role

Add a scenario playbook at `tests/<role>.yml` (and optional test variables at
`tests/<role>.vars.yml`), then run:

```sh
keel/ansible/tests/run-role <role>
```

`run-role` starts a throwaway Fedora container with systemd, applies the role
twice requiring zero changes on the second run, and runs `tasks/verify.yml`
requiring zero changes and all checks passing.
