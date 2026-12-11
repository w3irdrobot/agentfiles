# Keel

Keel is the CLI and infrastructure tooling I use to stand up a coding node and
put the same tools on it every time: create the machine with OpenTofu, configure
it with Ansible, and tell me what's left to log into. It replaces the eight
agent-driven node skills, which describe the work in prose and leave an agent to
improvise commands on each run.

Status: accepted direction, rebuilding in small features proven live starting
with AWS. `keel-aws` is built and waiting on its live trial. Decisions are
recorded in the [decision log](decisions.md).

## The problem

`agent-node` was built by hand, with an agent following `setup-execution-node`
and its seven child skills. That got one node working, and it won't scale to a
fleet:

- Every run is a fresh interpretation. The skills are careful about approval and
  scope, but there's no script behind them, so two nodes set up a week apart
  differ in ways nobody chose.
- They only really know Proxmox. I want EC2 nodes too, and existing hardware
  needs the same tools without being "created" at all.
- Setup needs secrets (a GitHub token, cache credentials, a Proxmox API token),
  and an agent-driven flow means those pass through a prompt. I won't do that.
- The same workflow has to serve personal and work machines while keeping their
  infrastructure and secrets apart.
- Capstan assumes every node has Nix, Paseo, its providers, and a current
  agentfiles checkout. Nothing guarantees that today.

## What using it looks like

Keel runs in my own terminal on my workstation through one discoverable CLI
entry point, `keel` ([D-017](decisions.md#d-017--single-keel-cli-entry-point)).
No agent is involved.

Non-secret fleet and node definitions live in one private fleet repository, with
one OpenTofu root directory per fleet
([D-003](decisions.md#d-003--one-private-fleet-repository-a-directory-per-fleet),
[D-018](decisions.md#d-018--fleet-and-node-definitions-stay-in-opentofu-tf-files)):

```text
fleets/
  personal/
    main.tf          # calls Keel's aws-network and aws-node modules directly
    outputs.tf       # exports the nodes map for `keel ssh` and future Ansible
    variables.tf
  work/
    ...
```

There is no custom YAML schema or compiler in front of OpenTofu: OpenTofu's own
`.tf` files are the source of truth for non-secret machine specs (region,
instance type, disk sizes, SSH public keys, execution username).

For the first feature (`keel-aws`), standing up and testing an EC2 node looks
like:

```bash
keel init fleets/personal
keel plan fleets/personal --bootstrap-ssh
keel apply fleets/personal --bootstrap-ssh
keel ssh fleets/personal builder-1                 # logs in as the execution user
keel ssh fleets/personal builder-1 --user root     # admin access (key-only)
keel destroy fleets/personal
```

Later features extend the same `keel` CLI with subcommands as they land:

- `keel onboard <fleet>` — store a fleet's YubiKey-encrypted Bitwarden token and
  enable encrypted local OpenTofu state.
- `keel configure <fleet> [node]` — run Ansible roles against the nodes from
  `tofu output` (starting with `base` and Tailscale, then closing port 22).
- `keel verify <fleet> [node]` — check versions and services and print the
  manual login checklist.

## Boundaries and trust

QA and the Final Reviewer hold the build to this section
([D-020](decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user)):

- **Trusted inputs and principals:** I am the sole operator. My workstation, the
  `.tf` and config files in the private fleet repository, and peers on my
  personal tailnet are trusted. Keel does not harden against a malicious fleet
  file, a hostile operator, or an untrusted peer on a personal tailnet.
- **Node user hygiene:** Every created node gets a dedicated unprivileged
  execution user (default `w3irdrobot`) that agents log in as, with **no root or
  sudo privileges**, a locked password, and standard tight permissions on SSH
  and token files (`0700` on `~/.ssh`, `0600` on `authorized_keys` and secret
  files). `root` keeps key-only SSH (passwords disabled) for administration and
  Ansible. This is plain least-privilege hygiene against accidental damage or a
  runaway agent—not a multi-tenant sandbox defending `root` against a hostile
  local user.
- **Actively defended against:**
  - Plaintext secrets committed to Git, written to OpenTofu inputs/state, passed
    on a command line where they show up in logs, or exposed to an agent prompt.
  - Exposing SSH (port 22) to the public internet. EC2 security groups allow no
    public inbound traffic by default; bootstrap SSH opens port 22 only to my
    single current IP (`/32`) when explicitly requested, and closes again once
    Tailscale is up.
- **Deliberately left out of `keel-aws` (first feature):** Bitwarden Secrets
  Manager, YubiKey `age` onboarding, OpenTofu state encryption, Ansible roles,
  Tailscale join, Proxmox, adopting existing machines, MCP servers
  ([D-014](decisions.md#d-014--mcp-servers-are-out-of-scope)), and removing the
  old node skills. Each arrives in its own small feature after the previous one
  runs live.

## Current behavior

The node skills Keel will eventually replace are `setup-execution-node`,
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
and container storage. It stays as it is.

## The approach

### Incremental delivery

Keel ships as small Capstan features, each merged and run against a real machine
before starting the next
([D-019](decisions.md#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)):

1. **`keel-aws` (this plan):** Pinned `keel-tools` (`opentofu`, `jq`) in
   `flake.nix`, the single `keel` Bash CLI linked by `link.py --keel`, reusable
   `aws-network` and `aws-node` OpenTofu modules, and a working example AWS
   fleet root. Live trial: create a Fedora EC2 node, SSH in as the non-sudo
   execution user and as `root`, confirm disk attachment and closed-by-default
   SSH, and destroy it.
2. **Secrets and encrypted state (next):** `keel onboard` with Bitwarden Secrets
   Manager and YubiKey `age`, plus OpenTofu encrypted local state committed to
   the fleet repo
   ([D-004](decisions.md#d-004--local-opentofu-state-encrypted-and-committed),
   [D-006](decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine)).
3. **Ansible `base` and Tailscale:** `keel configure`, dynamic inventory from
   `tofu output -json`, Btrfs data volume setup, automatic OS updates without
   reboot, interactive Tailscale login, and closing the bootstrap port 22 rule.
4. **Runtime, Git, agent tools, Paseo, and agentfiles:** Small features adding
   Ansible roles and `keel verify` against the live node.
5. **Proxmox, adopt, and cleanup:** Add the Proxmox module and adopt flow, then
   delete the eight old node skills, node contract, and `SETUP.md`.

### Two repositories and pinned tools

The tooling lives in `agentfiles` under `keel/`: the `keel` CLI, OpenTofu
modules, and later Ansible roles. It is public and holds nothing about any real
machine.

The private fleet repository holds only fleet data: OpenTofu roots (`.tf` files)
and, once encrypted state lands, each fleet's encrypted state file. Every `keel`
subcommand takes a fleet directory path, so fleets can share a repository or
split later without changing the CLI.

Keel's workstation dependencies live in `flake.nix` under `keel-tools`, parallel
to `capstan-tools`, built into `~/.local/state/keel/tools`. For `keel-aws`,
`keel-tools` pins `opentofu` and `jq`; later features add `ansible`, `bws`,
`age`, and `age-plugin-yubikey` when they are actually used. Nothing is
installed globally, and CI's unit test suite keeps running on system Python
without Nix.

### The `keel` CLI (`keel-aws`)

`keel/bin/keel` is a single Bash script linked into `~/.local/bin/keel` by
`link.py --keel`. It resolves `keel-tools` (honoring `KEEL_TOOLS` for overrides
and tests), checks that required binaries exist, and dispatches subcommands:

- `keel --help` / `keel help` — list subcommands, options, and examples.
- `keel version` — print pinned `tofu` and `jq` versions.
- `keel init <fleet> [-- ...]` — run `tofu -chdir=<fleet> init`.
- `keel plan <fleet> [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]` — run
  `tofu -chdir=<fleet> plan`.
- `keel apply <fleet> [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]` — run
  `tofu -chdir=<fleet> apply`.
- `keel destroy <fleet> [-- ...]` — run `tofu -chdir=<fleet> destroy`.
- `keel output <fleet> [-- ...]` — run `tofu -chdir=<fleet> output`.
- `keel ssh <fleet> <node> [--user <user>] [-- ...]` — read the `nodes` JSON
  output from `tofu -chdir=<fleet> output -json nodes`, look up `<node>`, and
  connect via `ssh` to its `public_ip` (defaulting to `exec_user`, or `--user`
  for e.g. `root`).

When `--bootstrap-ssh` is passed to `plan` or `apply`, `keel` looks up the
workstation's current public IPv4 address (e.g. `https://checkip.amazonaws.com`)
and exports `TF_VAR_bootstrap_ssh_cidr="<ip>/32"`. Passing `--ssh-cidr <cidr>`
exports that CIDR directly. When neither is passed, `TF_VAR_bootstrap_ssh_cidr`
is left unset so the module's default (`null`) keeps port 22 closed.

As Keel grows, `keel/bin/keel` stays the single user-facing binary and can
dispatch new subcommands (`onboard`, `configure`, `verify`) to focused helper
scripts under `keel/`.

### Creating an AWS node (`keel-aws`)

Two small OpenTofu modules live under `keel/tofu/modules/`:

- **`aws-network`**: Creates a VPC, one public subnet, an internet gateway and
  route table, a free S3 gateway VPC endpoint (so future Kache traffic stays off
  the public internet), and a security group. The security group allows
  intra-VPC traffic and all outbound traffic, and adds an inbound TCP/22 rule
  only when `var.bootstrap_ssh_cidr` is non-null (default `null`).
- **`aws-node`**: Creates one Fedora EC2 instance in the supplied subnet and
  security group:
  - Looks up the latest official Fedora Cloud AMI for the requested architecture
    (`x86_64` or `arm64`, owned by Fedora's official AWS account `125523088429`),
    with an optional `ami_id` override.
  - Attaches an EBS-encrypted `gp3` root volume and a separate EBS-encrypted
    `gp3` data volume (default sizes configurable). No LUKS inside the guest
    ([D-007](decisions.md#d-007--no-luks-in-the-guest)).
  - Optionally creates an IAM role and instance profile granting S3 access when
    `kache_bucket_arn` is provided (default `null`, so no bucket is required in
    the first trial).
  - Supplies a minimal cloud-init `user_data` template that contains no secrets,
    disables SSH password authentication, enables key-only SSH for `root` with
    `var.ssh_public_keys`, and creates the dedicated unprivileged execution user
    (`var.exec_user`, default `w3irdrobot`) with locked password, no sudo or
    root privileges, and `var.ssh_public_keys` installed.
  - Exports structured outputs (`instance_id`, `public_ip`, `private_ip`,
    `admin_user`, `exec_user`, `data_device_name`) so a fleet root can expose a
    single `nodes` map consumed by `keel ssh` now and Ansible inventory later.

An example fleet root under `keel/examples/aws-fleet/` composes `aws-network`
and `aws-node` with local state and exports the `nodes` map in the shape
`keel ssh` expects.

### Later features (planned after `keel-aws` live trial)

The broader design from the decision log remains the target for follow-up
features:

- **Secrets and encrypted state:** Bitwarden Secrets Manager with a
  YubiKey-encrypted machine token per fleet per workstation (`keel onboard`),
  feeding OpenTofu's built-in state/plan encryption via `TF_ENCRYPTION`
  ([D-004](decisions.md#d-004--local-opentofu-state-encrypted-and-committed),
  [D-006](decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine)).
- **Data volume and OS config (`base` role):** Format the separate data volume
  as one Btrfs filesystem with subvolumes matching `agent-node` (`projects`,
  `.cache`, `.cargo`, `/nix`, container storage) while leaving the root
  filesystem as the image ships
  ([D-008](decisions.md#d-008--the-data-volume-is-always-btrfs-the-root-is-whatever-ships)),
  enable automatic updates without auto-reboot
  ([D-011](decisions.md#d-011--os-updates-install-automatically-and-never-reboot)),
  and join Tailscale interactively before removing the temporary port 22 rule
  ([D-009](decisions.md#d-009--bootstrap-over-ssh-then-close-the-port)).
- **Tooling roles (`nix`, `runtime`, `git`, agent CLIs, `paseo`, `agentfiles`):**
  Nix where reasonable with verified vendor installs where needed
  ([D-013](decisions.md#d-013--tools-come-from-nix-where-reasonable)), full
  `agentfiles` install with optional pull timer
  ([D-012](decisions.md#d-012--agentfiles-is-installed-with-an-optional-pull-timer)),
  and `keel verify` for the manual login checklist.
- **Proxmox and adopt:** Add the Proxmox OpenTofu module and adopt flow for
  existing machines, then retire the eight old node skills and `SETUP.md`.

## Tradeoffs

Putting non-secret fleet definitions straight in `.tf` files means editing HCL
instead of a custom YAML format, and carrying Ansible-specific knobs separately
when Ansible arrives. In return, Keel drops thousands of lines of custom schema
validation and rendering code, and OpenTofu stays directly readable and usable.

Starting `keel-aws` with plain local state and standard AWS credentials means
the first live trial doesn't exercise state encryption or Bitwarden yet. In
return, I can verify real EC2 provisioning, cloud-init, non-sudo user setup, and
SSH behavior in a ~900-line PR before layering secrets and Ansible on top.

Opening port 22 during bootstrap is a short exposure limited to one `/32` IP. An
EC2 Instance Connect Endpoint would avoid it and give break-glass access when
Tailscale is down, and remains an option later.

A public subnet with no inbound rules costs nothing; private subnets would need
a NAT gateway at roughly $30 a month before data.

## Open questions

None block `keel-aws`. These remain for later features:

- **Fedora Cloud AMI & cloud-init verification (live trial of `keel-aws`):**
  Confirm the Fedora official AMI filter, `disable_root: false` key login,
  non-sudo execution user creation, and attached EBS data volume device name on
  a real EC2 instance before starting the Ansible `base` feature. The AMI
  lookup matches `Fedora-Cloud-Base-AmazonEC2.*` with `most_recent = true`, so
  it could pick a Beta image from the same account; `ami_id` pins one.
- **Offline test style (`keel-aws`):** `tests/test_keel_aws_tofu.py` and the
  example-fleet contract test match HCL with regular expressions, and the
  contract test hardcodes `module.builder_1`. Harmless refactors can break them.
  Revisit if they start getting in the way.
- **Root README layout (`keel-aws`):** The directory tree at the top of
  `README.md` doesn't list `keel/` yet.
- **YubiKey policy & OpenTofu state encryption:** Confirm PIV slot/touch policy
  for `age-plugin-yubikey` and exact `TF_ENCRYPTION` syntax for the pinned
  OpenTofu version. Blocks the secrets/state-encryption feature.
- **Paseo, `agy`, Maple, and Kache S3 details:** Install paths, service setup,
  and instance-profile support. Blocks those later Ansible role features.
- **Proxmox provider & macOS adopt:** Provider choice and non-Fedora adoption.
  Blocks the Proxmox/adopt feature.

## Supporting documents

- [Decision log](decisions.md)
- [Capstan design](../capstan/design.md), for what a node must provide
- [OpenTofu state and plan encryption](https://opentofu.org/docs/language/state/encryption/)
