# Keel

Keel stands up coding nodes: create the machine, install the same tools on it
every time, and say what's left to log into. It's built in stages; see
[the design](../docs/designs/keel/design.md). Today it ships `keel-check`, the
validator later commands build on, `keel-onboard`, which stores a fleet's
Bitwarden token on this machine, and `keel-configure`, which applies the
Ansible roles.

## keel-check

```sh
keel-check <fleet directory>
```

Reads `fleet.yaml` and `nodes/*.yaml` in the directory, checks them, and prints
either `ok` or one line per problem naming the file and field. Exits 0 when the
fleet is valid, 1 otherwise. Nothing is touched, installed, or contacted; this
is a pure check.

A fleet directory looks like this (see [examples/fleet](examples/fleet)):

```text
fleet/
  fleet.yaml        # Bitwarden project, secret names, SSH public keys, defaults
  nodes/
    builder-1.yaml  # one file per node
```

`fleet.yaml`:

```yaml
project_id: 3f6f0b1a-3b4c-4f5e-9a8b-0c1d2e3f4a5b   # Bitwarden Secrets Manager project
secrets:                                           # names only, never values
  - github-token
ssh_keys:                          # OpenSSH public keys, one per role
  root: ssh-ed25519 AAAA... root@example
  execution: ssh-ed25519 AAAA... user@example
defaults:                          # optional; fills in os, role, tools on nodes
  role: builder
```

A node file picks a provider (`aws`, `proxmox`, or `adopt` for an existing
machine), the provider's own block, and the tools to install:

```yaml
name: builder-1                    # must match the file name
provider: aws                      # aws | proxmox | adopt
os: fedora                         # required for created nodes; only fedora for now
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex, claude, agy, maple, paseo]
kache:                             # optional
  bucket: example-build-cache
  region: us-east-2
agentfiles:                        # optional
  pull_timer: true
```

Rules worth knowing:

- Unknown keys are rejected everywhere, as are a missing provider block and a
  provider block for a different provider.
- `tools` accepts `codex`, `claude`, `agy`, `maple`, `paseo`. `paseo` needs at
  least one of the other four.
- Values that look like private keys or tokens are refused; secrets live in
  Bitwarden and reach Keel by name, never by value.
- Node names must match their file name and be unique; SSH key material is
  parsed, not just eyeballed.

## keel-configure

```sh
keel-configure <fleet directory> <node> [--role <name>] [--data-device <device>]
```

Validates the fleet, then connects to the node and applies its roles with
Ansible. Roles live in `keel/ansible/roles/`; each selected role must have a
directory there or nothing runs. The roles every node gets, in order:
`base`, `nix`, `runtime`, `git`, then the agent-tool roles the node's `tools`
select (`codex`, `claude`, `agy`, `maple`, `paseo`), then `agentfiles`.
`--role <name>` limits the run to one of those roles.

Only `provider: adopt` nodes are supported so far; created nodes get their
address from Keel's OpenTofu state, which lands later. The inventory uses
`adopt.address` and `adopt.user` (default `root`), with the node's
`role` from the node file. The fleet's SSH keys are not used for the
connection — your own SSH setup is. The keys in `fleet.yaml` are installed on
the node by the `base` role.

`--data-device` names the block device for the node's Btrfs data volume
(for example `/dev/sdb`). Without it the `base` role skips the data volume
setup, and you see a note saying so. With it, the role formats the device as
Btrfs only when it has no filesystem, creates the `projects`, `cache`,
`cargo`, `nix`, and `containers` subvolumes, and mounts them as on
`agent-node`.

Secrets come from the fleet's `secrets` list, decrypted with one touch at
the start of the run and passed to Ansible as `KEEL_SECRET_<NAME>`
environment variables (names upper-cased, non-alphanumerics become `_`).
Values never appear in the command line, and roles must use `no_log: true`
on tasks that handle them. Created nodes will pass their data device from
OpenTofu state instead of `--data-device`.

### The base role and the role tests

`keel/ansible/roles/base` sets up the execution user (no sudo), the SSH
keys from `fleet.yaml`, the data volume, `dnf-automatic` (installs updates,
never reboots), and Tailscale (installed and enabled, not logged in).

`keel/ansible/tests/run-role <role>` runs a role against a throwaway Fedora
container with systemd under Podman, applies it twice, and fails if the
second run changes anything. It needs podman; the image is built from
`keel/ansible/tests/Containerfile` on first use. CI runs it for every role
that has a scenario.

## keel-onboard

```sh
keel-onboard <fleet directory>
```

Reads the fleet's Bitwarden machine token without echo, encrypts it with `age`
to this machine's YubiKey, and writes it to
`~/.config/keel/tokens/<fleet>.age` (directory mode 700, file mode 600). It then
decrypts it and fetches the first secret named in `fleet.yaml` to prove the
round trip. The token and secret values are never printed, logged, or put in a
command's arguments. Nothing is written inside the fleet directory.

A second run refuses to replace the token; pass `--replace` when that is really
what you want.

Every command that needs secrets uses the same unlock path, which decrypts the
token once and asks `bws` for the names in `fleet.yaml`. On a machine with no
token for the fleet it stops with:

```text
this machine isn't onboarded for <fleet>; run keel-onboard
```

### YubiKey setup

Keel uses a YubiKey identity with touch required for every decryption:

```sh
age-plugin-yubikey --generate --touch-policy always --pin-policy once
```

On first use, `keel-onboard` reads the identity from the connected YubiKey and
saves it to `~/.config/keel/identity`, with the recipient in
`~/.config/keel/recipient`. If the key has no age identity yet, it stops and
shows the command above. To choose the slot or serial yourself, run the command
first, then save the identity where Keel expects it:

```sh
age-plugin-yubikey --identity --slot <slot> > ~/.config/keel/identity
```

Onboarding checks that `pcscd` is running and a YubiKey is connected, and its
error names the command that fixes either. On Debian or Ubuntu:

```sh
sudo apt-get install pcscd
sudo systemctl enable --now pcscd
```

For tests, `KEEL_AGE_IDENTITY` can point at a software age key file. This is
the only way to bypass the YubiKey: onboarding then skips `pcscd` and the
YubiKey, derives the recipient from that key, and uses it for the same real
`age` encryption and decryption. Without it, onboarding always uses the
YubiKey identity in `~/.config/keel/identity`; a software key left at that
path is not picked up on its own.

## Running it

`keel-check` and `keel-onboard` run with the Python from Keel's pinned tools:

```sh
nix build .#keel-tools --out-link ~/.local/state/keel/tools
```

`./link.py --keel` links them into `~/.local/bin` (the `keel-command` shim
itself is not linked). Set `KEEL_TOOLS` to use a different tools build. The
commands find `age`, `bws`, and `age-plugin-yubikey` on `PATH` first, then in
the pinned tools, so a test can put a stub `bws` on `PATH`.

`bws` 2.1.0 writes `~/.config/bws/state/<access-token-id>` by default. Keel
runs it with a temporary config that sets `state_opt_out = "true"` on every
profile, so no token-derived state lands on disk. The user's own
`~/.config/bws/config` is read but never modified.
