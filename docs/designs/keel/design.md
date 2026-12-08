# Keel

Keel is the set of scripts I use to stand up a coding node and put the same
tools on it every time: create the machine, install and configure the agent
tooling, and tell me what's left to log into. It replaces the eight
agent-driven node skills, which describe the work in prose and leave an agent to
improvise the commands on each run.

Status: built, in review. The direction below was agreed in conversation on
2026-12-04 and 2026-12-05 and is recorded in the [decision log](decisions.md).
Tickets 001–018 built it; their Results say what was checked. What still needs
proving is under [open questions](#open-questions).

## The problem

`agent-node` was built by hand, with an agent following
`setup-execution-node` and its seven child skills. That got one node working, and
it won't scale to a fleet:

- Every run is a fresh interpretation. The skills are careful about approval and
  scope, but there's no script behind them, so two nodes set up a week apart
  differ in ways nobody chose.
- They only really know Proxmox. I want EC2 nodes too, and existing hardware like
  an already-owned machine needs the same tools without being "created" at all.
- Setup needs secrets (a GitHub token, cache credentials, a Proxmox API token),
  and an agent-driven flow means those pass through a prompt. I won't do that.
- The same workflow has to serve personal and work machines while keeping their
  infrastructure and secrets apart.
- Capstan now assumes every node has Nix, Paseo, its providers, and a current
  agentfiles checkout. Nothing guarantees that today.

## What using it looks like

Keel runs in my own terminal on my workstation. No agent is involved.

Node definitions live in one private fleet repository, with a directory per
fleet:

```text
fleets/
  personal/
    fleet.yaml             # Bitwarden project, secret names, SSH public keys, defaults
    nodes/builder-1.yaml   # one file per node
    nodes/fedora-1.yaml
    tofu/                  # this fleet's OpenTofu root and its encrypted state
  work/
    ...
```

A node file says what I want. This one is a proposed shape, not a final schema:

```yaml
name: builder-1
provider: aws            # aws, proxmox, or adopt (existing machine)
os: fedora
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex, claude, agy, maple, paseo]
kache:
  bucket: example-build-cache
  region: us-east-2
agentfiles:
  pull_timer: true
```

Then, for a new EC2 builder in the personal fleet:

1. `keel-onboard personal`, once per workstation per fleet. I paste that fleet's
   Bitwarden machine token into a hidden prompt and touch my YubiKey; Keel stores
   it encrypted on this machine and proves it works.
2. `keel-check personal` validates every node file and the fleet file and tells
   me exactly what's wrong before anything is touched.
3. `keel-create personal builder-1` asks for a YubiKey touch, shows the OpenTofu
   plan, and applies it when I confirm. The node comes up with port 22 open to my
   current IP only.
4. `keel-configure personal builder-1` runs Ansible against it. Partway through
   it prints a Tailscale login link for me to open. Once the node answers over
   the tailnet, Keel shows the plan that removes the port 22 rule and applies it
   when I confirm.
5. `keel-verify personal builder-1` checks versions and services, then prints
   the checklist of what only I can do: log in to each provider, pair Maple and
   Paseo, add the node's signing key to GitHub.

For an adopted Fedora machine the node file says `provider: adopt` with an
address, and I skip step 3.

Command names follow Capstan's `capstan-*` pattern. They're proposed until the
first one is written.

## Current behavior

The node skills this replaces are `setup-execution-node`,
`provision-execution-node`, `configure-node-runtime`, `configure-node-git`,
`install-codex`, `install-claude-code`, `install-maple-agent`, and
`deploy-agent-config`, plus the shared
[node contract](../../../skills/provision-execution-node/references/node-contract.md)
and `SETUP.md`. They have no tooling behind them except `link.py`.

Two things in them are out of date. The contract makes a LUKS-encrypted Btrfs
root the target for new nodes, which can't come from a cloud image and needs
someone at the console on every boot. And it says there is no default set of
applications, where I now want the same set everywhere.

`agent-node` itself is Debian 13 with LUKS on both disks. Its data disk is one
Btrfs filesystem whose subvolumes hold `projects`, `.cache`, `.cargo`, `/nix`,
and container storage. Keel keeps that subvolume set and drops the rest, but
moves the mounts out of the home; see
[Disks and the operating system](#disks-and-the-operating-system).

## The approach

### Two repositories

The tooling lives in agentfiles under `keel/`: the commands, the OpenTofu
modules, and the Ansible roles. It's public and holds nothing about any real
machine.

The fleet repository is private and holds only data: fleet files, node files,
and each fleet's OpenTofu root. Every Keel command takes a fleet directory, so
Keel doesn't care whether fleets share a repository. I'm keeping personal and
work in one, accepting that a machine with the repository checked out can read
the other fleet's hostnames and sizes
([D-003](decisions.md#d-003--one-private-fleet-repository-a-directory-per-fleet)).

Keel's own dependencies come from the agentfiles flake: OpenTofu, Ansible,
`bws`, `age`, `age-plugin-yubikey`, and `just`, next to the Python that Capstan
already pins. Nothing is installed globally. The one thing Nix can't supply is
the `pcscd` smart-card service on the workstation, which Keel checks for and
names when it's missing.

### Creating a node

Each fleet directory is one OpenTofu root with one state. A node is an entry in
that root, so a fleet can mix Proxmox VMs and EC2 instances. Keel turns the node
files into the root's input and calls a module per provider from agentfiles at a
pinned revision. Both modules produce the same outputs: an address, the admin
user, and a provider ID. Adopted machines never enter OpenTofu; they're only in
the inventory Ansible reads.

State is a local file, committed to the fleet repository and encrypted with
OpenTofu's built-in state and plan encryption
([D-004](decisions.md#d-004--local-opentofu-state-encrypted-and-committed)). That
keeps Keel usable for a fleet with no AWS account at all. The passphrase comes
from Bitwarden at run time through the environment (`TF_ENCRYPTION` or a
variable), so it's never in a `.tf` file. No secret is ever an OpenTofu input,
which means state holds nothing worth stealing even before encryption.

On AWS a node gets a gp3 root volume and a gp3 data volume, both EBS-encrypted,
in a public subnet whose security group allows nothing inbound from the
internet. Nodes in the VPC can reach each other, and an S3 gateway endpoint
keeps cache traffic off the public path. An instance profile gives the node its
S3 access, so EC2 nodes carry no cache credentials on disk.

On Proxmox the module creates a VM from a cloud image through the Proxmox API,
with a root disk and a separate data disk.

Cloud-init does the least it can: create `root` and `w3irdrobot` access with the
public keys from the fleet file, and nothing secret.

### Disks and the operating system

The data volume is always one Btrfs filesystem with the same subvolumes
`agent-node` has. The root filesystem is whatever the image ships. Kache needs
its store and the build outputs on one Btrfs filesystem so it can reflink, and
both live on the data volume, so the root's filesystem doesn't matter
([D-008](decisions.md#d-008--the-data-volume-is-always-btrfs-the-root-is-whatever-ships)).
That also makes a future Debian node straightforward even though its cloud image
has an ext4 root.

The subvolumes mount under root-owned `/srv/agent-data/<name>` — `/nix` keeps
its own root-owned path — owned by the execution user, and each home path
(`~/projects`, `~/.cache`, `~/.cargo`, `~/.local/share/containers`) is a
symlink that user owns, pointing at its mount. Nothing root mounts, relabels,
or chowns sits under the home: systemd's fstab generator follows symlinks at
boot, and the user owns every directory under their home, so a mount point
there could be redirected onto a system path by renaming a parent. SELinux
equivalence rules give the `/srv` mounts the labels their home paths would
have, so rootless Podman and the tools keep working under enforcing. A real
directory already at a home path is never moved; the run fails naming it.

There's no LUKS inside the guest. AWS volumes use EBS encryption; Proxmox guests
rely on the host. Most of this work is public, so what needs protecting is the
tokens on disk, and those are better served by an unprivileged execution user,
tight file modes, and narrow, expiring tokens
([D-007](decisions.md#d-007--no-luks-in-the-guest)).

Fedora is the only OS Keel supports in v1, whether Keel creates the node or
adopts an existing one. macOS adoption is undesigned; see the open questions.
`agent-node` stays as it is.

### Reaching the node

Every node joins the tailnet, because I need to reach all of them to maintain
them, not only the master node reaching builders.

I can't count on getting a Tailscale auth key for the work tailnet, so Keel
doesn't use one. An EC2 node starts with port 22 open to my IP. Ansible runs
over that, `tailscale up` prints a login link, I authenticate in my browser, and
once the node answers on its tailnet address Keel removes the rule
([D-009](decisions.md#d-009--bootstrap-over-ssh-then-close-the-port)). Proxmox
nodes are already reachable on the LAN, so they only need the login link.

### Configuring a node

`keel-configure` runs one Ansible playbook made of roles, where a role is the
folder of install steps for one thing. The node file's `tools` list selects
which run. Proposed roles:

| Role | What it does |
| --- | --- |
| `base` | Execution user, data volume mounted under `/srv/agent-data` with home-path symlinks, OS auto-updates, Tailscale |
| `nix` | Nix with flakes enabled |
| `runtime` | Rootless Podman, build limits, Kache and its S3 store |
| `git` | Git identity, `gh` authentication, a node-local SSH signing key |
| `codex`, `claude`, `agy`, `maple` | One per agent tool |
| `paseo` | The Paseo daemon, and registering the installed tools as providers |
| `agentfiles` | Clone, link, write the node's guidance file, optional pull timer |

Tools come from Nix where that's reasonable. The agent CLIs release faster than
nixpkgs tracks them, so I expect some of them to be version-pinned vendor
installs with a verified checksum. That's decided per tool when its role is
written.

OS updates install automatically and never reboot the machine. A reboot would
kill running agents, and some nodes will need me present to bring them back up.
`keel-verify` reports a pending reboot instead
([D-011](decisions.md#d-011--os-updates-install-automatically-and-never-reboot)).

The `agentfiles` role replaces "deploy the config" with a real install. It clones
the repository, runs the linker for the node's tools, and writes
`~/.config/agent-config/node.md` from the node file, so the guidance agents read
matches the machine: what it is and who tasks run as, the checkout root, the data
layout, build limits, installed tools, and how Git is authenticated. A marked
section is left alone for notes I add by hand. With `pull_timer` on, a systemd user timer fast-forwards the
checkout every six hours and relinks, skipping a dirty checkout. `capstan-sync
--pull` already does the pull and relink. Nodes then trail `main` by at most six
hours with no master node pushing to them, and a push to `main` reaches every
node on its own.

Roles are idempotent: running `keel-configure` again on a finished node changes
nothing and is how a node picks up a new tool.

### Secrets

Node and fleet files hold references, never values: a Bitwarden project ID and
the names of the secrets a fleet expects. Values live in Bitwarden Secrets
Manager.

Each fleet has a machine account with read access to its projects, and each
workstation I onboard gets its own access token for that account, so I can revoke
one machine without touching the others. `keel-onboard <fleet>` takes the token
through a hidden terminal read, encrypts it to my YubiKey with `age`, and writes
it to `~/.config/keel/tokens/<fleet>.age` with mode 600. It stays on that
machine and never enters a repository
([D-006](decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine)).

Every command that needs secrets asks for one YubiKey touch, decrypts the token
into its own process, and uses `bws` to fetch what that run needs: the state
passphrase, the Proxmox API token, the GitHub token, cache credentials for nodes
without an instance profile. Values reach OpenTofu and Ansible through the
environment, and Ansible tasks that handle them don't log. Nothing is written to
argv, a file, or state.

A machine that isn't onboarded for a fleet stops at once with a message saying
so. My personal workstation gets the personal token only, so it can't decrypt
the work fleet's state or fetch its secrets even with the repository checked
out.

An agent running as my user can read anything I can read unchallenged, which is
why the token is bound to a physical touch. The remaining gap is that a
same-user process could read Keel's memory while a command runs. Running Keel as
a separate OS user would close it and isn't worth the friction yet.

Some logins stay manual on purpose. Provider logins and pairing are interactive
and tied to me, so they go on the checklist `keel-verify` prints.

### Building it and the first live run

Keel is built and tested without an AWS account, a Proxmox host, a YubiKey, or a
Bitwarden token. Validation and rendering run on plain data, OpenTofu modules are
validated and state encryption is exercised with a stand-in resource, and every
role is applied twice to a Fedora container
([D-015](decisions.md#d-015--built-without-live-accounts-proven-on-my-first-run)).

That leaves a known list of things nothing has run for real until I create the
first node: a YubiKey touch and a real Bitwarden project, an OpenTofu apply
against AWS and against Proxmox, cloud-init on a booted Fedora image, formatting
and mounting the data volume, the Tailscale login and closing port 22, Kache
against a real bucket, and each provider's login. I expect that first run to
find bugs, and it's the trial that decides when the old skills go.

### What gets removed

Once Keel can build a node end to end, the eight node skills, the node contract,
and `SETUP.md` are deleted, and the README points at Keel. `link.py` stays; the
`agentfiles` role calls it.

### Capstan

Capstan needs Nix, Paseo, providers, and a current checkout on every node, all of
which Keel's roles supply. The node file's `role` is reserved for the step after
that: running `capstan-sync`, and on the master node registering the new host
and its tags with `capstan-host-add`. That step is designed once Keel's base
works.

## Tradeoffs

Dropping the agent means I write a node file by hand and read validation errors
instead of answering an interview. In return nothing secret can reach a prompt,
and a run does the same thing each time.

Local committed state has no locking. That's fine for one operator and wrong for
a team; a fleet can move to a remote backend later without changing Keel's
interface.

Opening port 22 during bootstrap is a short exposure limited to one IP. An EC2
Instance Connect Endpoint would avoid it and give break-glass access when
Tailscale is down, and is the likely next step for AWS.

A public subnet with no inbound rules costs nothing; private subnets would need
a NAT gateway at roughly $30 a month before data.

Ansible and OpenTofu are two more tools to pin and learn. Bash alone would mean
hand-rolling idempotence, per-OS branching, and remote execution.

## Open questions

Each of these needs a short spike or a decision before the work that depends on
it.

- **Paseo provider registration.** How the daemon is installed as a service and
  how Codex, Claude, `agy`, and Maple are registered without an interactive
  session. Blocks the `paseo` role.
- **`agy` and Maple on Fedora.** Supported install paths, signatures, and
  whether either is usable from Nix. Blocks those roles.
- **Kache's S3 store.** How Kache is configured for a remote store and whether it
  honors an instance profile. Blocks the Kache part of `runtime`.
- **Proxmox provider.** Which OpenTofu provider to use and the narrowest API
  token it works with. Blocks the Proxmox module.
- **Fedora cloud image.** Confirm the image and its cloud-init behavior on both
  Proxmox and EC2, and how the data volume is attached and named on each.
- **YubiKey policy.** PIV slot, touch and PIN policy for `age-plugin-yubikey`,
  and whether I want a second key enrolled. Blocks `keel-onboard`.
- **State encryption details.** The OpenTofu docs describe the `pbkdf2` and
  `external` key providers and `TF_ENCRYPTION`, but don't say which release
  added them or what metadata stays readable in the file. Check against the
  version we pin.
- **GitHub token.** A fine-grained token from Bitwarden fed to `gh`, or `gh auth
  login` on the manual checklist. The first is unattended; the second puts no
  token in Bitwarden.
- **Virtual desktop.** `configure-node-runtime` covers an optional virtual
  desktop for GUI testing. Not in v1 unless I need it on the first builders.
- **macOS adopt support.** Adopted nodes are Fedora only, because the base
  role speaks dnf and macOS has no locked password in the same sense. Whether
  and how Keel adopts a Mac is undesigned. Blocks adopting one.

## Supporting documents

- [Decision log](decisions.md)
- [Capstan design](../capstan/design.md), for what a node must provide
- [OpenTofu state and plan encryption](https://opentofu.org/docs/language/state/encryption/)
