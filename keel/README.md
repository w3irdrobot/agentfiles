# Keel

Keel stands up coding nodes: create the machine, install the same tools on it
every time, and say what's left to log into. It's built in stages; see
[the design](../docs/designs/keel/design.md). Today it ships `keel-check`, the
validator later commands build on; `keel-onboard`, which stores a fleet's
Bitwarden token on this machine; `keel-create`, which plans AWS and Proxmox
nodes with OpenTofu and applies on confirmation; `keel-configure`, which
applies a node's Ansible roles; and `keel-verify`, which checks a node's roles,
reboot status, and remaining manual steps.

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
git:                               # fleet-level Git identity; overridable per node
  name: Alex Example
  email: alex@example.com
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
git:                               # optional; overrides fleet git.name / git.email
  email: builder-1@example.com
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
- Created nodes run Fedora, and their `data_gb` is at least 1: every created
  node has a data volume
  ([D-008](../docs/designs/keel/decisions.md)).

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
`adopt.address` and `adopt.user` (default `root`). The connection uses your
own SSH setup, not the fleet's SSH keys; the `base` role installs those on
the node.

`--data-device` names the block device for the node's Btrfs data volume
(for example `/dev/sdb`). Without it the `base` role skips the data volume
setup, and you see a note saying so. With it, the role formats the device as
Btrfs only when it has no filesystem, creates the `@projects`, `@cache`,
`@cargo`, `@nix`, and `@containers` subvolumes, and mounts them as on
`agent-node`. Created nodes will get their data device from OpenTofu state
instead.

Secrets come from the fleet's `secrets` list, decrypted with one touch at
the start of the run and passed to Ansible as `KEEL_SECRET_<NAME>`
environment variables (names upper-cased, non-alphanumerics become `_`).
Values never appear in the command line, and roles must use `no_log: true`
on tasks that handle them.

### The base role and the role tests

`keel/ansible/roles/base` sets up the execution user (no sudo), the SSH
keys from `fleet.yaml`, the data volume, `dnf-automatic` (installs updates,
never reboots), and Tailscale (installed and enabled, not logged in).

`keel/ansible/tests/run-role <role>` runs a role against a throwaway Fedora
container with systemd under Podman, applies it twice, fails if the second run
changes anything, and runs the role's `tasks/verify.yml` requiring zero
changes. It needs podman; the image is built from
`keel/ansible/tests/Containerfile` on first use. CI runs it for every role
that has a scenario.

## keel-verify

```sh
keel-verify <fleet directory> <node> [--role <name>] [--data-device <device>]
```

Runs each selected role's read-only `tasks/verify.yml` and any manual-step
checks declared in `keel.yml`, without changing anything on the node or
unlocking Bitwarden secrets. Reports a per-role result (`verified`, `failed`
with the failing check and message, or `awaiting <step>`), whether a reboot is
pending ([D-011](../docs/designs/keel/decisions.md)), and the remaining manual
steps with the node's name and the exact command or page to use. Exits non-zero
if any role's check fails or if the verify run reports any changed tasks.

See [keel/ansible/README.md](ansible/README.md) for the role verification and
`keel.yml` contract.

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

## keel-create

```sh
keel-create <fleet directory> <node>
```

Creates an AWS or Proxmox node in a fleet that can use both providers. It
validates the fleet with `keel-check`'s rules, unlocks the fleet's secrets
(one YubiKey touch), and generates any missing OpenTofu root files for
the providers in use under `<fleet>/tofu/`. It regenerates
`nodes.auto.tfvars.json` from the fleet for each run. Then it runs
`tofu init`, `tofu plan -out`, shows the plan, and applies that plan only
on a clear `y` at the prompt. Declining applies nothing.

The fleet's state file is encrypted with OpenTofu's built-in state and
plan encryption (`pbkdf2` + `aes_gcm`, `enforced`) and is meant to be
committed to the fleet repository ([D-004](../docs/designs/keel/decisions.md)).
The passphrase is the Bitwarden secret named `state-passphrase`; it must be
listed in `fleet.yaml`'s `secrets`. It reaches OpenTofu only through the
`TF_VAR_state_passphrase` environment variable — never a `.tf` file, a
tfvars file, or an argument — and no secret is a module input or output.

An AWS node comes up with port 22 open to this machine's current public IPv4
address only (detected at run time; set `KEEL_PUBLIC_IP` to skip the
lookup — the bootstrap rule needs IPv4), recorded in
`<fleet>/tofu/bootstrap.json`. `keel-configure` will clear the node's entry
when it answers over the tailnet (ticket 014), and the rule disappears from
the next plan ([D-009](../docs/designs/keel/decisions.md)).

The root's modules come from the agentfiles origin, pinned to the pushed
revision of the checkout `keel-create` runs from, so the fleet repository
stays usable on any machine. Set `KEEL_MODULE_CHECKOUT` to generate the
root from a local checkout instead, for trying keel out before anything is
pushed. AWS credentials come from the normal AWS profile; `tofu` takes
them from the environment.

The OpenTofu modules live in [tofu/modules](tofu/modules) and the root
template in [tofu/root-template](tofu/root-template):

- `aws-network`: the fleet's VPC, public subnet, S3 gateway endpoint, and a
  security group whose members reach each other while nothing comes in from
  the internet.
- `aws-node`: one Fedora instance from a looked-up AMI, an encrypted gp3
  root volume and a separate encrypted gp3 data volume, an instance profile
  for the node's Kache bucket when one is set, cloud-init with the fleet's
  SSH public keys, and the optional bootstrap SSH rule.
- `proxmox-node`: one Fedora Cloud Base VM with a root disk and a separate
  data disk, the fleet's SSH public keys, and a LAN address from the QEMU
  guest agent.

The AMI lookup, cloud-init on a booted instance, and the data volume's
device name remain unverified against a live AWS account.

### Proxmox

Set `proxmox.endpoint` in `fleet.yaml` to the HTTPS Proxmox VE server URL,
such as `https://pve.example.com:8006`, and add `proxmox-api-token` to
`secrets`. Store the token in Bitwarden in BPG's
`user@realm!token-id=secret` format. Keel passes it to OpenTofu as
`PROXMOX_VE_API_TOKEN`.

See [the example Proxmox node](examples/fleet/nodes/proxmox-1.yaml). Its
`storage` holds the VM disks, and `image_storage` needs both Import and ISO
content enabled. Leave `vm_id` unset to allocate the next free ID. Use a
LAN bridge with IPv4 DHCP and guest access to Fedora package mirrors so
cloud-init can install the QEMU guest agent.

Keel chose BPG over Telmate for its API-only image import and cloud-init
bootstrap. BPG imports the Fedora image, boots the VM with a temporary
NoCloud seed ISO, and removes the ISO when cloud-init finishes. Telmate's
cloud-init guide imports the image and creates a VM template with `qm`
commands on the Proxmox host.
[BPG cloud-init bootstrap](https://github.com/bpg/terraform-provider-proxmox/blob/v0.125.1/docs/resources/cloudinit_bootstrap.md)
· [Telmate cloud-init guide](https://github.com/Telmate/terraform-provider-proxmox/blob/master/docs/guides/cloud-init%20getting%20started.md)

Candidate Proxmox VE 9 API token privileges

| Scope | Privileges and purpose |
| --- | --- |
| VM | `VM.Allocate` creates and removes VMs, `VM.Audit` reads their configuration and status, and `VM.PowerMgmt` starts and stops them. |
| VM | `VM.Config.CPU`, `VM.Config.Memory`, `VM.Config.Disk`, `VM.Config.Network`, `VM.Config.HWType`, and `VM.Config.Options` configure the VM. `VM.Config.CDROM` attaches and ejects the seed ISO. |
| VM | `VM.GuestAgent.Audit` queries the guest's network interfaces. `VM.GuestAgent.FileRead` lets the bootstrap read cloud-init's result through the guest agent. |
| Both datastores | `Datastore.Audit` reads storage and volume information. |
| VM disk datastore | `Datastore.AllocateSpace` allocates the root and data disks. |
| Image datastore | `Datastore.AllocateTemplate` downloads the Fedora image and uploads the seed ISO. `Datastore.Allocate` removes those files. |
| Target host | `Sys.Audit` reads host information. `Sys.AccessNetwork` allows the `download-url` API to fetch the Fedora image. |
| Bridge | `SDN.Use` allows the VM to attach to the selected bridge. |

Scope VM grants to the selected VM ID when it is explicit. With next-free
allocation, the grants must cover the allocated ID.
[Proxmox privilege reference](https://github.com/proxmox/pve-docs/blob/master/pveum.adoc)
· [Storage API permission checks](https://github.com/proxmox/pve-storage/blob/master/src/PVE/API2/Storage/Status.pm)

Live API calls, the candidate token privileges, image transfer, cloud-init
on a booted VM, and the guest disk path remain unverified.

## Running it

`keel-check`, `keel-onboard`, `keel-create`, `keel-configure`, and
`keel-verify` run with the Python from Keel's pinned tools:

```sh
nix build .#keel-tools --out-link ~/.local/state/keel/tools
```

`./link.py --keel` links them into `~/.local/bin` (the `keel-command` shim
itself is not linked). Set `KEEL_TOOLS` to use a different tools build. The
commands find `age`, `bws`, `age-plugin-yubikey`, and the rest of their
tools in the pinned tools first, falling back to `PATH` only when the
pinned build is missing a tool; tests point `KEEL_TOOLS` at a directory of
stubs to stand in for them.

`bws` 2.1.0 writes `~/.config/bws/state/<access-token-id>` by default. Keel
runs it with a temporary config that sets `state_opt_out = "true"` on every
profile, so no token-derived state lands on disk. The user's own
`~/.config/bws/config` is read but never modified.
