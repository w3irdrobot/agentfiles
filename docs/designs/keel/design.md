# Keel

Keel is the CLI and infrastructure tooling I use to stand up a coding node and
put the same tools on it every time: create the machine with OpenTofu, configure
it with Ansible, and tell me what's left to log into. It replaces the eight
agent-driven node skills, which describe the work in prose and leave an agent to
improvise commands on each run.

Status: accepted direction, rebuilding in small features proven live starting
with AWS. `keel-aws` is built and ran live on 2026-12-11. `keel-ux`, which
reworks the CLI around what that run showed, is built and waits on its first
live run. Decisions are recorded in the [decision log](decisions.md).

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
[D-018](decisions.md#d-018--fleet-and-node-definitions-stay-in-opentofu-tf-files)).
`keel init` writes a new one, and from then on it's plain OpenTofu I can edit:

```text
fleets/
  personal/
    main.tf            # Keel's aws-network and aws-node modules, pinned to an agentfiles commit
    variables.tf
    outputs.tf         # the nodes map `keel ssh` and future Ansible read
    versions.tf
    terraform.tfvars   # fleet_name, aws_region, instance_type
    keys/
      root/alex.pub    # keys allowed in as root
      agent/alex.pub   # keys allowed in as the agent user
    .gitignore         # .terraform/ and tfplan
  work/
    ...
```

There is no custom YAML schema or compiler in front of OpenTofu: OpenTofu's own
`.tf` files are the source of truth for non-secret machine specs (region,
instance type, disk sizes, execution username), and the `keys/` folders are the
source of truth for who can log in.

With `keel-ux`, standing up a node and getting into it looks like this. Every
command works on the current directory, and `--fleet <dir>` points it elsewhere
([D-023](decisions.md#d-023--commands-work-on-the-current-directory)):

```bash
mkdir -p ~/projects/fleets/personal && cd ~/projects/fleets/personal
keel init                    # asks for the fleet name, region, instance type, and keys
keel plan --bootstrap-ssh    # saves tfplan
keel apply                   # applies exactly that plan
keel ssh personal-1                # the agent user, offering keys from keys/agent/
keel ssh personal-1 --user root    # root, offering keys from keys/root/
keel destroy --yes
```

Later features extend the same `keel` CLI with subcommands as they land:

- `keel onboard` — store a fleet's YubiKey-encrypted Bitwarden token and enable
  encrypted local OpenTofu state.
- `keel configure [node]` — run Ansible roles against the nodes from
  `tofu output` (starting with `base` and Tailscale, then closing port 22).
- `keel verify [node]` — check versions and services and print the manual login
  checklist.

## Boundaries and trust

QA and the Final Reviewer hold the build to this section
([D-020](decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user)):

- **Trusted inputs and principals:** I am the sole operator. My workstation, the
  `.tf` and config files in the private fleet repository, and peers on my
  personal tailnet are trusted. Keel does not harden against a malicious fleet
  file, a hostile operator, or an untrusted peer on a personal tailnet.
- **Node user hygiene:** Every created node gets a dedicated unprivileged
  execution user (default `agent`) that agents log in as, with **no root or
  sudo privileges**, a locked password, and standard tight permissions on SSH
  and token files (`0700` on `~/.ssh`, `0600` on `authorized_keys` and secret
  files). `root` keeps key-only SSH (passwords disabled) for administration and
  Ansible, with its own set of keys
  ([D-025](decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet)). This is plain least-privilege hygiene against accidental damage or a
  runaway agent—not a multi-tenant sandbox defending `root` against a hostile
  local user.
- **Actively defended against:**
  - Plaintext secrets committed to Git, written to OpenTofu inputs/state, passed
    on a command line where they show up in logs, or exposed to an agent prompt.
  - Exposing SSH (port 22) to the public internet. EC2 security groups allow no
    public inbound traffic by default; bootstrap SSH opens port 22 only to my
    single current IP (`/32`) when explicitly requested, and closes again once
    Tailscale is up.
- **Keys and `keel init`:** `keel init` reads public keys from my SSH agent
  (`ssh-add -L`) or from files I name, and never touches private keys. Anyone
  with a `.pub` file in a fleet's `keys/` folders gets in; the fleet repository
  being private and trusted is what controls that list.
- **Deliberately left out of `keel-aws` and `keel-ux`:** Bitwarden Secrets
  Manager, YubiKey `age` onboarding, OpenTofu state encryption, Ansible roles,
  Tailscale join, Proxmox, adopting existing machines, MCP servers
  ([D-014](decisions.md#d-014--mcp-servers-are-out-of-scope)), migrating fleets
  created before `keel-ux` (I destroy and re-init the one trial fleet), and
  removing the old node skills. Each arrives in its own small feature after the
  previous one runs live.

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

`keel-aws` left the CLI taking a fleet path as its first argument on every
command, `keel apply` running a fresh plan and prompting, and new fleets made by
copying `keel/examples/aws-fleet/` and rewriting its relative `../../` module
sources by hand. The example hardcodes the network name `keel-example` and the
node `builder-1`, the node module defaults the execution user to `w3irdrobot`,
and one `ssh_public_keys` list goes to both `root` and the execution user.
`keel ssh` runs a bare `ssh user@ip`, so an SSH config that pins an identity by
host alias never applies, and with keys held in a Bitwarden SSH agent the first
live login failed until I passed `-o IdentitiesOnly=yes -i <key>.pub` myself.
`keel-ux` replaces all of that; there is nothing else depending on the old
shapes.

## The approach

### Incremental delivery

Keel ships as small Capstan features, each merged and run against a real machine
before starting the next
([D-019](decisions.md#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)):

1. **`keel-aws` (done):** Pinned `keel-tools` (`opentofu`, `jq`) in
   `flake.nix`, the single `keel` Bash CLI linked by `link.py --keel`, reusable
   `aws-network` and `aws-node` OpenTofu modules, and an example AWS fleet root.
   Ran live on 2026-12-11: the node came up and the execution user could SSH
   in with an explicitly chosen key.
2. **`keel-ux` (built):** What the live run showed was missing. `keel init`
   writes a new fleet; commands default to the current directory; fleets are
   named, with per-node names, tags, and separate root and agent key folders;
   `apply` runs only a saved plan; `destroy --yes`. No new AWS capability.
3. **Secrets and encrypted state:** `keel onboard` with Bitwarden Secrets
   Manager and YubiKey `age`, plus OpenTofu encrypted local state committed to
   the fleet repo
   ([D-004](decisions.md#d-004--local-opentofu-state-encrypted-and-committed),
   [D-006](decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine)).
4. **Ansible `base` and Tailscale:** `keel configure`, dynamic inventory from
   `tofu output -json`, Btrfs data volume setup, automatic OS updates without
   reboot, interactive Tailscale login, and closing the bootstrap port 22 rule.
5. **Runtime, Git, agent tools, Paseo, and agentfiles:** Small features adding
   Ansible roles and `keel verify` against the live node.
6. **Proxmox, adopt, and cleanup:** Add the Proxmox module and adopt flow, then
   delete the eight old node skills, node contract, and `SETUP.md`.

### Two repositories and pinned tools

The tooling lives in `agentfiles` under `keel/`: the `keel` CLI, OpenTofu
modules, and later Ansible roles. It is public and holds nothing about any real
machine.

The private fleet repository holds only fleet data: OpenTofu roots (`.tf` files)
its public login keys, and, once encrypted state lands, each fleet's encrypted
state file. Every `keel` subcommand works on one fleet directory, the current
one or `--fleet <dir>`, so fleets can share a repository or split later without
changing the CLI.

Keel's workstation dependencies live in `flake.nix` under `keel-tools`, parallel
to `capstan-tools`, built into `~/.local/state/keel/tools`. For `keel-aws`,
`keel-tools` pins `opentofu` and `jq`; later features add `ansible`, `bws`,
`age`, and `age-plugin-yubikey` when they are actually used. Nothing is
installed globally, and CI's unit test suite keeps running on system Python
without Nix.

### The `keel` CLI

`keel/bin/keel` is a single Bash script linked into `~/.local/bin/keel` by
`link.py --keel`. It resolves `keel-tools` (honoring `KEEL_TOOLS` for overrides
and tests), checks that required binaries exist, and dispatches subcommands.
Every subcommand that touches a fleet works on the current directory unless
`--fleet <dir>` names another one
([D-023](decisions.md#d-023--commands-work-on-the-current-directory)).
Anything after `--` goes to `tofu` or `ssh` unchanged.

- `keel --help` / `keel help` / `keel <command> --help` — usage, without
  needing the tools built.
- `keel version` — print pinned `tofu` and `jq` versions.
- `keel init [options] [-- ...]` — in a directory with no `.tf` files, write a
  new fleet first (below); then run `tofu init`.
- `keel plan [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]` — run
  `tofu plan -out=tfplan`.
- `keel apply [-- ...]` — run `tofu apply tfplan`. It refuses with "run keel
  plan first" when there is no `tfplan`; OpenTofu itself rejects a stale one
  ([D-027](decisions.md#d-027--apply-runs-only-a-saved-plan)). A saved plan
  applies without a prompt, so `keel plan` is where I review the change.
- `keel destroy [--yes] [-- ...]` — run `tofu destroy`; `--yes` (`-y`) adds
  `-auto-approve`.
- `keel output [-- ...]` — run `tofu output`.
- `keel ssh <node> [--user <user>] [-- ...]` — read the `nodes` output, look up
  `<node>`, and `ssh` to its `public_ip` as its `exec_user` (or `--user`). It
  passes `-o IdentitiesOnly=yes` and an `-i` for each `.pub` file in
  `keys/root/` when the user is `root`, or `keys/agent/` otherwise, so my SSH
  agent offers exactly the fleet's keys
  ([D-025](decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet)).
  With no `.pub` files in that folder it runs plain `ssh`. `IdentitiesOnly`
  limits the agent's keys, not my own SSH config: an `IdentityFile` there
  for a matching host is still offered alongside the fleet's keys. That's
  OpenSSH's behavior, and `keel ssh` keeps my config rather than dropping it.

`--bootstrap-ssh` on `plan` looks up the workstation's current public IPv4
address (`https://checkip.amazonaws.com`) and exports
`TF_VAR_bootstrap_ssh_cidr="<ip>/32"`; `--ssh-cidr <cidr>` exports that CIDR.
With neither, the variable stays unset and port 22 stays closed. These flags
belong to `plan` only, because the saved plan carries the value into `apply`.

As Keel grows, `keel/bin/keel` stays the single user-facing binary and can
dispatch new subcommands (`onboard`, `configure`, `verify`) to focused helper
scripts under `keel/`.

### Writing a new fleet with `keel init`

When the fleet directory has no `.tf` files, `keel init` writes one from the
template in `keel/templates/aws-fleet/` in my agentfiles checkout
([D-024](decisions.md#d-024--keel-init-writes-new-fleets-pinned-to-a-pushed-commit)):

- It asks for the fleet name (default: the directory's name), region
  (`us-east-2`), instance type (`t3.medium`), the name to file my keys under
  (default: my login name), and a root key and an agent key, each picked from a
  numbered list of what `ssh-add -L` shows. Every prompt has a flag:
  `--name`, `--region`, `--instance-type`, `--key-name`, `--root-key <file>`,
  `--agent-key <file>`. Without a terminal it uses the defaults and fails
  naming any flag it still needs, instead of waiting for input.
- The module sources in `main.tf` point at
  `git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/<module>?ref=<commit>`,
  with `<commit>` the full hash of the agentfiles checkout's `HEAD`, or of
  whatever `--ref <ref>` names, so a fleet never pins a moving name like a
  branch. Each module line carries its own commit so I can move one without the
  other while testing. `keel init` refuses a commit that no remote-tracking
  branch contains, since OpenTofu could never download it.
- `--root-key` and `--agent-key` must each name a file holding one OpenSSH
  public key. `keel init` refuses a private key or anything else before reading
  the file, so a wrong file's contents never reach the `DEBUG` trace.
- It writes `terraform.tfvars`, `keys/root/<key-name>.pub`,
  `keys/agent/<key-name>.pub`, and a `.gitignore` for `.terraform/` and
  `tfplan` (adding those lines to an existing `.gitignore` instead of replacing
  it). It never overwrites any other file that already exists.
- Then it runs `tofu init`. In a directory that already has `.tf` files,
  `keel init` only runs `tofu init`, as before.

Key names are lowercase letters, digits, and `-`, so a file is `<person>.pub`.
Adding someone is dropping their `.pub` into one or both folders and running
`keel plan` and `keel apply`; the fleet reads every `.pub` in each folder in
sorted order.

### Creating an AWS node

Two small OpenTofu modules live under `keel/tofu/modules/`:

- **`aws-network`**: Creates a VPC, one public subnet, an internet gateway and
  route table, a free S3 gateway VPC endpoint (so future Kache traffic stays off
  the public internet), and a security group. The security group allows
  intra-VPC traffic and all outbound traffic, and adds an inbound TCP/22 rule
  only when `var.bootstrap_ssh_cidr` is non-null (default `null`). Its resources
  are named after the fleet.
- **`aws-node`**: Creates one Fedora EC2 instance in the supplied subnet and
  security group:
  - Looks up the latest official Fedora Cloud AMI for the requested architecture
    (`x86_64` or `arm64`, owned by Fedora's official AWS account `125523088429`),
    with an optional `ami_id` override.
  - Attaches an EBS-encrypted `gp3` root volume and a separate EBS-encrypted
    `gp3` data volume (default sizes configurable). No LUKS inside the guest
    ([D-007](decisions.md#d-007--no-luks-in-the-guest)).
  - Optionally creates an IAM role and instance profile granting S3 access when
    `kache_bucket_arn` is provided (default `null`).
  - Supplies a minimal cloud-init `user_data` template that contains no secrets,
    disables SSH password authentication, installs `var.root_ssh_public_keys`
    for `root`, and creates the dedicated unprivileged execution user
    (`var.exec_user`, default `agent`) with locked password, no sudo or root
    privileges, and `var.exec_ssh_public_keys`
    ([D-028](decisions.md#d-028--the-execution-user-is-agent-and-root-has-its-own-keys)).
    A change to either list rebuilds the instance, since cloud-init only runs
    on first boot.
  - Names its AWS resources after the node (`<name>`, `<name>-data`,
    `<name>-kache`) and tags them `keel:node`, `keel:os = fedora`, and
    `keel:purpose` when `var.purpose` is set. AWS's own IDs keep resources
    unique, and the IAM role's name is generated by AWS
    ([D-026](decisions.md#d-026--one-fleet-name-drives-node-names-and-tags)).
  - Exports structured outputs (`instance_id`, `public_ip`, `private_ip`,
    `admin_user`, `exec_user`, `data_device_name`) so a fleet root can expose a
    single `nodes` map consumed by `keel ssh` now and Ansible inventory later.

The fleet template composes the two with one `fleet_name` variable. The
provider's `default_tags` put `keel:fleet = <fleet_name>` and
`keel:managed-by = keel` on everything. The first node is `<fleet_name>-1`, which
is also its key in the `nodes` output, so `keel ssh personal-1` matches what the
AWS console shows. A second node is a copy of the node module block with
`-2`. The fleet reads `keys/root/*.pub` and `keys/agent/*.pub` with `fileset`
and passes them to the node as the two key lists.

### Later features (planned after `keel-ux`)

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

`keel init` pins a new fleet to whatever agentfiles commit my checkout is on,
so the checkout has to be pushed first, and testing an unpushed module change
means editing a `source` line by hand for a while. In return the fleet files
hold no paths from my machine and always name exactly the module code they
run.

Applying only a saved plan adds a step, and `--bootstrap-ssh` moves to `plan`.
In return, what I reviewed is exactly what gets applied, and `apply` needs no
prompt.

## Open questions

None block the next feature. These remain:

- **Rest of the `keel-aws` live check:** The 2026-12-11 run confirmed the AMI
  lookup found a bootable Fedora image and that the execution user logs in with
  its key. Still unconfirmed on a real instance: `root` key login, that the
  execution user really has no sudo, and the data volume's device name. Check
  these on the first live `keel-ux` run, along with the renamed resources,
  the tags, and the key-file wiring (D-029), before the Ansible `base`
  feature. The AMI lookup matches `Fedora-Cloud-Base-AmazonEC2.*` with `most_recent = true`,
  so it could pick a Beta image from the same account; `ami_id` pins one.
- **Offline test style (`keel-aws`):** `tests/test_keel_aws_tofu.py` and the
  fleet contract test match HCL with regular expressions. Harmless refactors can break them.
  Revisit if they start getting in the way.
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
