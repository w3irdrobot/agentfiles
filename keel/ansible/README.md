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

## The variable contract

`keel-configure` and `keel-verify` pass the same variables to every role:

| Variable | What it is |
| --- | --- |
| `keel_node_name` | The node's name from its file |
| `keel_provider` | The node's provider (`aws`, `proxmox`, `adopt`) |
| `keel_execution_user` | The execution user, read from the base role's `defaults/main.yml` (the one place the name lives) |
| `keel_root_public_key` | The fleet's root SSH public key |
| `keel_execution_public_key` | The fleet's execution SSH public key |
| `keel_data_device` | The Btrfs data device, or empty to skip the data volume |
| `keel_data_volume_id` | A created AWS node's EBS volume ID, which the base role resolves to the node's device; `keel-verify` reads it from the fleet's OpenTofu state for created nodes (it needs the state secret for that), and passes it empty for adopted machines or when `--data-device` names the device instead |
| `keel_git_name` | The node's `git.name`, with the fleet's `git` block merged under the node's |
| `keel_git_email` | The node's `git.email` |
| `keel_git_token_configured` | Whether the fleet names the `github-token` secret |
| `keel_kache` | The node's `kache` mapping (`bucket`, `region`), or empty |
| `keel_agentfiles_revision` | The node's `agentfiles.revision`, or `main` |
| `keel_agentfiles_pull_timer` | Whether the node asks for the six-hour pull timer |
| `keel_roles` | The roles selected for this run |
| `keel_tools` | The node's `tools` list from its file, unchanged when `--role` runs one role |

`keel-verify` additionally passes `keel_manual_checks` (the `check`
commands of manual steps, for the summary task). `keel-configure` also
passes secrets through `KEEL_SECRET_*` environment variables — only the
three the roles read (`github-token`, `kache-s3-access-key`,
`kache-s3-secret-key`); no other fleet secret reaches the playbook; any
task touching `KEEL_SECRET_*` must set `no_log: true`.

Because roles are applied through `include_role`, one role's defaults are
not visible to another: a role that needs the execution user reads
`keel_execution_user` instead of redefining the name. `tests/<role>.vars.yml`
sets the same variables for `run-role`.

A role that consumes a fleet secret reads it from the environment through
`lookup('ansible.builtin.env', 'KEEL_SECRET_<NAME>')` — `keel-configure`
passes exactly the three secrets named above, and only when the fleet
names them — and marks every task that touches it `no_log: true` (a test
enforces this). The `runtime` role, for example, expects a fleet with a
Kache bucket on a non-EC2 node to name the secrets `kache-s3-access-key`
and `kache-s3-secret-key`.

## The agentfiles role

`agentfiles` clones the shared configuration over HTTPS into
`<checkout root>/github.com/w3irdrobot/agentfiles`, runs `link.py` for the
node's tools with `--capstan --keel`, and renders
`~/.config/agent-config/node.md`. The checkout root defaults to the execution
user's `~/projects`; the role reads the base, Nix, and runtime defaults for the
machine description instead of copying their values. Everything in `node.md`
outside the marked hand-written section is rewritten on each run.

The node's `agentfiles.revision` selects a branch, tag, or commit (default
`main`). With `agentfiles.pull_timer: true`, a systemd user timer runs
`capstan-sync --pull` every six hours. The wrapper skips a dirty checkout or
one that is not on `main`, so a pinned revision is never moved by the timer.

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
- **No secrets in Ansible.** `keel-verify` uses the Bitwarden
  `state-passphrase` to read a created node's data volume from encrypted
  OpenTofu state when the base check needs it. Ansible receives the volume
  details. Role checks must work without secret values.
- **Reboot status.** A role may set `keel_reboot_pending: true` (and an optional
  `keel_reboot_reason` string) to report that a reboot is pending. `keel-verify`
  prints this in its summary without treating a pending reboot as a role failure
  ([D-011](../../docs/designs/keel/decisions.md#d-011--os-updates-install-automatically-and-never-reboot)).
- **Manual step details.** A role may add entries to `keel_manual_details`
  (keyed by `<role>/<step>`) to display node-generated details such as an SSH
  signing public key under an awaiting manual step.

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

## Antigravity CLI

The `agy` role installs Google's Linux CLI archive for x86_64 or aarch64.
Update the version, build ID, and archive SHA-512 digests in the role defaults
from the platform manifests used by [Google's installer][agy-installer].
Compute the installed SHA-256 from the `antigravity` member of each verified
archive. The Linux manifests provide no signature.

The launcher disables [automatic updates][agy-updates] for shell and service
invocations. Use the manual login step over SSH and open the printed URL in a
browser on your workstation. Linux keyring storage uses D-Bus Secret Service.
Google saves the [telemetry preference][agy-settings] with the account, so set
it in `/config` after signing in. The CLI has no documented read-only login
status command.

[agy-installer]: https://antigravity.google/cli/install.sh
[agy-updates]: https://antigravity.google/docs/cli/troubleshooting/#resolve-self-updater-locks-and-failures
[agy-settings]: https://antigravity.google/docs/cli/settings/

## Codex and Claude Code

The Fedora roles install launchers at `/usr/local/bin/codex` and
`/usr/local/bin/claude`. The execution user signs in through the commands
reported by `keel-verify`.

- Codex uses `keel_codex_version` and `keel_codex_nixpkgs_revision`. Nix
  keeps the whole package rooted, including its helpers. The launcher
  disables update checks and OpenAI analytics using the
  [Codex configuration keys](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/config/src/config_toml.rs).
- Claude Code uses `keel_claude_version`. The role checks the
  [Anthropic release signature](https://code.claude.com/docs/en/setup#verify-the-manifest-signature)
  on the compressed-asset manifest and verifies the asset's SHA-256 before
  decompressing it. The launcher sets `DISABLE_UPDATES`, `DISABLE_TELEMETRY`,
  and `DISABLE_ERROR_REPORTING` as described in the
  [Claude Code environment reference](https://code.claude.com/docs/en/env-vars).

Rerun `keel-configure` after changing a pin. Both roles install the new
version alongside the old one before switching the launcher.

## Paseo

The `paseo` role builds `keel_paseo_version` from nixpkgs and runs
`paseo daemon run` as a lingering systemd user service of the execution
user, listening on Paseo's default `127.0.0.1:6767`. The role refuses to
change the unit, which includes moving the pin, while the daemon is running.

Each selected `codex`, `claude`, `agy`, and `maple` tool in `keel_tools`
becomes a Paseo provider through `paseo daemon config set agents.providers`,
which reloads a running daemon. Paseo only accepts that object whole, so Keel
owns it: the selected first-class providers are on, the rest are off,
Antigravity gets `SSH_CONNECTION=paseo` so the service reads the same token
file as `ssh`-based `agy` login, and Maple is an
[ACP provider](https://paseo.sh/docs/custom-providers.md#acp-providers)
running `maple-agent acp`. First-class providers stay in `paseo provider ls`
when they are off, so `keel-verify` checks the enabled ones and allows the
ACP providers (`antigravity` and `maple`) to report only their pre-sign-in
authentication error until the operator signs into them.

The master node connects to the daemon over SSH, so `keel-verify` lists
`paseo host add` as a manual step rather than any pairing.

## Testing a role

Add a scenario playbook at `tests/<role>.yml` (and optional test variables at
`tests/<role>.vars.yml`), then run:

```sh
keel/ansible/tests/run-role <role>
```

`run-role` starts a throwaway Fedora container with systemd, applies the role
twice requiring zero changes on the second run, and runs `tasks/verify.yml`
requiring zero changes and all checks passing.
