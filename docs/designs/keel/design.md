# Keel

Keel is the CLI and infrastructure tooling I use to stand up a coding node and
put the same tools on it every time: create the machine with OpenTofu, configure
it with Ansible, and tell me what's left to log into. It replaces the nine
agent-driven node skills, which describe the work in prose and leave an agent to
improvise commands on each run.

Status: accepted direction, rebuilding in small features proven live starting
with AWS. `keel-aws` ran live on 2026-12-11. `keel-ux` and `keel-secrets` are
done after their combined live AWS, YubiKey, and Bitwarden trial, and
`keel-secrets-ux` (PR #31, merge `89e739c`) is done after its re-trial.
`keel-base` (PR #32) passed its live trial on 2026-12-14, followed by
`keel-checkmode` (PR #33). `keel-tooling` (PR #34) passed its live trial on
2026-12-15 with three hand fixes, which `keel-polish` (merge `dc744b1`) built in;
`keel-polish` passed its own live trial on 2026-12-16. `keel-daemons` is
built, pending its post-merge live trial. Decisions D-001–D-029
are in the [decision log](decisions.md).
D-030–D-041 live in the `keel-secrets` and `keel-secrets-ux` Anytype features;
D-042–D-052 live in `keel-base`; D-053–D-060 live in `keel-tooling`;
D-064–D-071 live in `keel-polish`; D-072–D-081 live in the `keel-daemons`
Anytype feature. `keel-kache-s3` adds shared Rust build caching for AWS fleets
and is pending its post-merge live trial. Its decisions (D-104–D-110) live in
the `keel-kache-s3` Anytype feature.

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
    main.tf            # aws-network, aws-kache-bucket, and aws-node, pinned to an agentfiles commit
    variables.tf
    outputs.tf         # nodes map and kache_bucket coordinates
    versions.tf
    terraform.tfvars   # fleet_name, aws_region, instance_type
    keel.yaml          # optional non-secret Ansible defaults and per-node overrides (D-055)
    keys/
      root/alex.pub    # keys allowed in as root
      agent/alex.pub   # keys allowed in as the agent user
    .gitignore         # .terraform/, tfplan, and terraform.tfstate.backup
  work/
    ...
```

There is no custom YAML schema or compiler in front of OpenTofu: OpenTofu's own
`.tf` files are the source of truth for non-secret machine specs (region,
instance type, disk sizes, execution username), and the `keys/` folders are the
source of truth for who can log in. Non-secret Ansible-only toggles and settings
(Git identity, SSH signing, Nix/Cargo/Kache tuning, optional roles) live in an
optional `keel.yaml` beside the `.tf` files so toggling a tool never touches
encrypted OpenTofu state (D-055).

Fleet commands work on the current directory unless `--fleet <dir>` points them
elsewhere ([D-023](decisions.md#d-023--commands-work-on-the-current-directory)).

```bash
mkdir -p ~/projects/fleets/personal && cd ~/projects/fleets/personal
keel init
keel plan --bootstrap-ssh
keel apply
keel configure                     # base, tailscale, nix, runtime, git, agents, agentfiles
keel plan && keel apply            # close bootstrap port 22
keel verify                        # check provisioned state + print manual login checklist
keel ssh personal-1                # agent over Tailscale
keel ssh personal-1 --user root    # root over Tailscale
keel destroy --yes
```

## Boundaries and trust

QA and the Final Reviewer hold the build to this section
([D-020](decisions.md#d-020--trust-operator-and-fleet-inputs-enforce-a-plain-non-sudo-execution-user)):

- **Trusted inputs and principals:** I am the sole operator. My workstation, the
  `.tf` and config files in the private fleet repository, my YubiKey and
  Bitwarden Secrets Manager setup, and peers on my personal tailnet are trusted.
  Keel does not harden against a malicious fleet file, a hostile operator, or an
  untrusted peer on a personal tailnet.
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
  - Plaintext secrets committed to Git, written to OpenTofu inputs, passed on
    a command line, logged by Keel, or exposed to an agent prompt. The Bitwarden
    token stays encrypted on disk, and Keel keeps token and passphrase values
    out of its debug trace.
  - Plaintext OpenTofu state and plans. Keel requires encryption for both and
    refuses existing plaintext state.
  - Exposing SSH (port 22) to the public internet. EC2 security groups allow no
    public inbound traffic by default; bootstrap SSH opens port 22 only to my
    single current IP (`/32`) when explicitly requested, and closes again once
    Tailscale is up.
  - Leaking `TF_ENCRYPTION` or `BWS_ACCESS_TOKEN` into `ansible-playbook`,
    `fleet_config.py`, its temporary inventory, SSH commands, or debug traces.
    Both `keel configure` and `keel verify` unset those variables after the
    single state read; `keel configure` writes `inventory.json` (`0600`) inside
    a private `0700` temporary directory and removes it on exit.
  - Formatting the wrong disk. The `base` role matches `data_volume_id` against
    the AWS Nitro serial, uses `data_device_name` only when the volume ID is
    empty, refuses the root disk and partitioned or non-Btrfs devices, and
    fails rather than guessing when a set volume ID doesn't match.
  - Leaking Hindsight's secrets (`hindsight_llm_api_key`, the primary's
    Postgres password and fleet API token) into Git, `inventory.json`, a
    command line, Ansible output, or debug traces, and exposing Hindsight or
    Postgres beyond the tailnet (D-114, D-116). See
    [Fleet Hindsight](#fleet-hindsight-keel-primary-hindsight).
  - Closing port 22 before Tailscale works. `keel configure` verifies root SSH
    over the Tailscale IP, then leaves closure to a reviewed
    `keel plan && keel apply`.
- **Keys and `keel init`:** `keel init` reads public keys from my SSH agent
  (`ssh-add -L`) or from files I name, and never touches private keys. Anyone
  with a `.pub` file in a fleet's `keys/` folders gets in; the fleet repository
  being private and trusted is what controls that list.
- **Outside the current build:** `keel-extras` adds opt-in Virtual Desktop/CUA,
  and pre-cloning repositories onto a node is later work (D-053, D-072);
  step 6 adds Proxmox, adopting existing machines, and removing the
  nine old prose node skills, `node-contract.md`, and `SETUP.md` (D-059); in-place plaintext state
  migration (D-032 in Anytype); and MCP servers
  ([D-014](decisions.md#d-014--mcp-servers-are-out-of-scope)) other than
  Hindsight's (D-114). `keel configure`
  does not run `tofu plan` or `apply`, manage Tailscale auth keys, ACLs, exit
  nodes, or Tailscale SSH, mutate OpenTofu state, or perform interactive
  provider/GitHub logins (D-056).

## Current behavior

The node skills Keel will eventually replace are `setup-execution-node`,
`provision-execution-node`, `configure-node-runtime`, `configure-node-git`,
`install-codex`, `install-claude-code`, `install-maple-agent`,
`install-antigravity`, and `deploy-agent-config`, plus the shared
[node contract](../../../skills/provision-execution-node/references/node-contract.md)
and `SETUP.md` (kept intact until step 6 per D-059). They have no tooling behind
them except `link.py`.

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

Keel ships as small Capstan features with live trials on a real machine
([D-019](decisions.md#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)).
Steps 2 and 3 shared a post-merge trial under D-034.

1. **`keel-aws` (done):** Pinned `keel-tools` (`opentofu`, `jq`) in
   `flake.nix`, the single `keel` Bash CLI linked by `link.py --keel`, reusable
   `aws-network` and `aws-node` OpenTofu modules, and an example AWS fleet root.
   Ran live on 2026-12-11: the node came up and the execution user could SSH
   in with an explicitly chosen key.
2. **`keel-ux` (done):** What the live run showed was missing. `keel init`
   writes a new fleet; commands default to the current directory; fleets are
   named, with per-node names, tags, and separate root and agent key folders;
   `apply` runs only a saved plan; `destroy --yes`. No new AWS capability. Its
   combined live trial with `keel-secrets` passed.
3. **`keel-secrets` and `keel-secrets-ux` (done):** `keel onboard` with
   Bitwarden Secrets Manager and a YubiKey, enforced OpenTofu state and plan
   encryption, and encrypted local state committed to the fleet repo
   ([D-004](decisions.md#d-004--local-opentofu-state-encrypted-and-committed),
   [D-006](decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine)).
   The `keel-secrets-ux` re-trial passed after PR #31 (`89e739c`).
4. **`keel-base` and `keel-checkmode` (done):** `keel configure`, pinned
   Ansible `base` and `tailscale` roles, Btrfs data volume setup, automatic OS
   updates without reboot, interactive Tailscale login, Tailscale-aware
   `keel ssh`, closing the bootstrap port 22 rule, and check-mode service
   guards (D-042–D-052). Live trial passed 2026-12-14.
5. **Step 5a — `keel-tooling` (done):**
   Optional `keel.yaml` fleet config (`fleet_config.py`, D-055), `nix`,
   `runtime` (dev CLIs, rootless Podman, optional Kache), `git` (identity, `gh`
   credential helper, optional node-local SSH signing, D-056), `claude`,
   `codex`, `agy` (D-054), `agentfiles` (with optional hourly pull timer,
   D-057), and `keel verify` (D-058, D-060). Live trial passed 2026-12-15 with
   three hand fixes.
   **`keel-polish` (done):** the trial fixes (SELinux label for the Nix daemon
   socket, no node replacement on AMI or user-data changes), authorized-keys
   sync from `keys/`, a prompted `keel.yaml`, and `.yaml` file names
   (D-064–D-071). Live trial passed 2026-12-16.
   **Step 5b — `keel-daemons` (built, pending its post-merge live trial):**
   `paseo` (via the pinned `@getpaseo/cli` npm release, D-104), `maple-agent`,
   opt-in Anytype, and `capstan_backends` in `keel.yaml` writing Capstan's
   `backends.yaml` (D-053, D-072–D-081).
   **`keel-extras` (next):** opt-in Virtual Desktop/CUA; pre-cloning
   repositories onto a node is later work too (D-072).
   **`keel-kache-s3` (pending its post-merge live trial):** A shared S3 cache
   for EC2 nodes, backed by their IAM instance profiles over IMDSv2. New AWS
   fleets include the bucket by default. `keel configure` sets up the remote,
   and `keel verify` checks live S3 access (D-104–D-110 in Anytype).
   **`keel-primary-hindsight` (pending its post-merge live trial):** `primary`
   and `worker` node roles and opt-in fleet Hindsight memory on the primary
   (D-113–D-118 in Anytype).
6. **Proxmox, adopt, and cleanup:** Add the Proxmox module and adopt flow, then
   delete the nine old prose node skills, node contract, and `SETUP.md` (D-059).

### Two repositories and pinned tools

The tooling lives in `agentfiles` under `keel/`: the `keel` CLI, OpenTofu
modules, and the Ansible playbook and roles under `keel/ansible/`. It is public
and holds nothing about any real machine.

The private fleet repository holds the OpenTofu roots (`.tf` files), public
login keys, and each fleet's encrypted state file. The encrypted Bitwarden
token and YubiKey identity stub live on the workstation. Fleet commands work
on the current directory or `--fleet <dir>`, so fleets can share a repository
or split later without changing the CLI.

Keel's workstation dependencies live in `flake.nix` under `keel-tools`, parallel
to `capstan-tools`, built into `~/.local/state/keel/tools`. `keel-tools` pins
`tofu`, `jq`, `age`, `age-plugin-yubikey`, `bws`, `ansible`, and `python3` with
`pyyaml` (D-054); `keel version` prints all seven. On configured nodes,
`flake.nix` also exposes `keel-node-tools`, `keel-kache`, `keel-claude-code`,
and `keel-codex`, allowing `"bws"` and `"claude-code"` in `allowUnfreePredicate`
(amending D-035 per D-054). CI's unit test suite runs on system Python without
Nix.

### The `keel` CLI

`keel/bin/keel` is a single Bash script linked into `~/.local/bin/keel` by
`link.py --keel`. It resolves `keel-tools` (honoring `KEEL_TOOLS` for overrides
and tests), checks that required binaries exist, and dispatches subcommands.
Every subcommand that touches a fleet works on the current directory unless
`--fleet <dir>` names another one
([D-023](decisions.md#d-023--commands-work-on-the-current-directory)).
Anything after `--` goes to `tofu`, `ssh`, or `ansible-playbook` unchanged.

- `keel --help` / `keel help` / `keel <command> --help` — usage, without
  needing the tools built.
- `keel version` — print the seven pinned tool versions.
- `keel init [options] [-- ...]` — scaffold a fleet if the directory has no
  `.tf` files or state, then run `tofu init`. Existing state requires
  onboarding.
- `keel onboard` — verify and store a fleet's YubiKey-encrypted Bitwarden
  access token. See the [Keel README](../../../keel/README.md).
- `keel plan [--bootstrap-ssh | --ssh-cidr <cidr>] [-- ...]` — run
  `tofu plan -out=tfplan`.
- `keel apply [-- ...]` — run `tofu apply tfplan`. It refuses with "run keel
  plan first" when there is no `tfplan`; OpenTofu itself rejects a stale one
  ([D-027](decisions.md#d-027--apply-runs-only-a-saved-plan)). A saved plan
  applies without a prompt, so `keel plan` is where I review the change.
- `keel configure [--fleet <dir>] [--bootstrap] [node] [-- <ansible-playbook args>]`
  — unlock state once, merge optional `<fleet>/keel.yaml` via
  `keel/lib/fleet_config.py` (D-055), build a private temporary JSON inventory
  from `tofu output -json nodes`, and run `keel/ansible/site.yaml` against every
  node or just `[node]`. `site.yaml` runs `base`, `tailscale`, `nix`, `runtime`,
  `git`, `claude`, `codex`, `agy`, and `agentfiles` in order (each tagged with
  its role name). A first run joins Tailscale interactively, verifies root SSH
  over the tailnet, and prints the `keel plan && keel apply` reminder.
  `--bootstrap` forces `public_ip`. `--check` or `-C` (including bundles like
  `-CD`), `--syntax-check`, `--list-hosts`, `--list-tasks`, and `--list-tags`
  stop after the playbook so a dry run skips the Tailscale join and SSH checks.
  Join polling uses `KEEL_TAILSCALE_JOIN_TIMEOUT` (default `30` seconds) and
  `KEEL_TAILSCALE_JOIN_INTERVAL` (default `2`).
- `keel verify [--fleet <dir>] [--bootstrap] [node]` — unlock state once, unset
  `TF_ENCRYPTION` and `BWS_ACCESS_TOKEN`, merge `<fleet>/keel.yaml` via
  `fleet_config.py`, and run read-only SSH probes (`root` for mounts,
  `dnf5-automatic.timer`, `nix-daemon`, reboot note, and Tailscale status;
  `exec_user` for `node-tools`, enabled `podman`/`kache`, `git`/`gh`/signing,
  enabled `claude`/`codex`/`agy`, and `agentfiles`/pull timer). Exits non-zero
  on any failed provisioned check or SSH error, reports reboot status as
  `[note]` without failing (D-011), and prints a manual login checklist
  (including `~/.ssh/id_ed25519_signing.pub` when `git_signing: true`) without
  failing on pending logins (D-058).
- `keel destroy [--yes] [-- ...]` — run `tofu destroy`; `--yes` (`-y`) adds
  `-auto-approve`.
- `keel output [-- ...]` — run `tofu output`.
- `keel ssh <node> [--user <user>] [--bootstrap] [-- <ssh args>]` — touch the
  YubiKey to unlock the token needed to read the `nodes` output, resolve the
  node's address, and connect as its `exec_user` (or `--user`). When the local
  Tailscale backend is `Running`, an exact case-insensitive `HostName` match
  that is `Online` supplies the node's Tailscale IPv4 address, falling back to
  its first Tailscale IP. Multiple online matches fail; no match, no
  `tailscale` binary, or a backend that isn't running falls back to `public_ip`
  with a note. `--bootstrap` skips the lookup and forces `public_ip`, failing
  if it is empty. It passes `-o IdentitiesOnly=yes` and an `-i` for each `.pub`
  file in `keys/root/` when the user is `root`, or `keys/agent/` otherwise, so
  my SSH agent offers exactly the fleet's keys
  ([D-025](decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet)).
  With no `.pub` files in that folder it runs plain `ssh`. `IdentitiesOnly`
  limits the agent's keys, not my own SSH config: an `IdentityFile` there for a
  matching host is still offered alongside the fleet's keys. That's OpenSSH's
  behavior, and `keel ssh` keeps my config rather than dropping it.

`--bootstrap-ssh` on `plan` looks up the workstation's current public IPv4
address (`https://checkip.amazonaws.com`) and exports
`TF_VAR_bootstrap_ssh_cidr="<ip>/32"`; `--ssh-cidr <cidr>` exports that CIDR.
With neither, the variable stays unset and port 22 stays closed. These flags
belong to `plan` only, because the saved plan carries the value into `apply`.

As Keel grows, `keel/bin/keel` stays the single user-facing binary and
dispatches subcommands to focused helper libraries under `keel/lib/`
(`secrets.sh`, `tailscale.sh`, `configure.sh`, `verify.sh`, `fleet_config.py`).

### Writing a new fleet with `keel init`

When the fleet directory has no `.tf` files or state, `keel init` writes one
from the template in `keel/templates/aws-fleet/` in my agentfiles checkout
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
  `keys/agent/<key-name>.pub`, and adds `.terraform/`, `tfplan`, and
  `terraform.tfstate.backup` to `.gitignore`. It preserves existing ignore
  entries and refuses to overwrite other files.
- Then it runs `tofu init`. A new fleet can initialize before onboarding. With
  existing `.tf` files or state, `keel init` skips scaffolding.

Key names are lowercase letters, digits, and `-`, so a file is `<person>.pub`.
Adding someone is dropping their `.pub` into one or both folders and running
`keel plan` and `keel apply`; the fleet reads every `.pub` in each folder in
sorted order.

### Creating an AWS node

The AWS OpenTofu modules live under `keel/tofu/modules/`:

- **`aws-network`**: Creates a VPC, one public subnet, an internet gateway and
  route table, a free S3 gateway VPC endpoint (so Kache traffic stays off
  the public internet), and a security group. The security group allows
  intra-VPC traffic and all outbound traffic, and adds an inbound TCP/22 rule
  only when `var.bootstrap_ssh_cidr` is non-null (default `null`). Its resources
  are named after the fleet.
- **`aws-kache-bucket`**: Creates a private, encrypted, TLS-only S3 bucket for
  the fleet's compiler artifacts. The defaults expire objects after 30 days,
  abort incomplete multipart uploads after 7 days, and allow OpenTofu to
  destroy the bucket while it still contains objects. The module exports
  `bucket_name`, `bucket_arn`, and `bucket_region` (D-104).
- **`aws-node`**: Creates one Fedora EC2 instance in the supplied subnet and
  security group:
  - Looks up the latest official Fedora Cloud AMI for the requested architecture
    (`x86_64` or `arm64`, owned by Fedora's official AWS account `125523088429`),
    with an optional `ami_id` override. The AMI is chosen when the instance is
    created; the instance ignores later AMI changes, so a newer Fedora image
    never plans a replacement. Updates happen in place through `dnf5-automatic`,
    and replacing a node takes an explicit `-replace` (D-065).
  - Attaches an EBS-encrypted `gp3` root volume and a separate EBS-encrypted
    `gp3` data volume (default sizes configurable). No LUKS inside the guest
    ([D-007](decisions.md#d-007--no-luks-in-the-guest)).
  - `enable_kache_profile` controls creation of the IAM role, policy, and
    instance profile for S3 access. It defaults to `null`, which creates
    them when `kache_bucket_arn` is set. Setting it to `true` requires a
    non-null `kache_bucket_arn` (D-110).
  - Supplies a minimal cloud-init `user_data` template that contains no secrets,
    disables SSH password authentication, installs `var.root_ssh_public_keys`
    for `root`, and creates the dedicated unprivileged execution user
    (`var.exec_user`, default `agent`) with locked password, no sudo or root
    privileges, and `var.exec_ssh_public_keys`
    ([D-028](decisions.md#d-028--the-execution-user-is-agent-and-root-has-its-own-keys)).
    User data, keys included, applies at first boot only: the instance ignores
    later `user_data` changes. Later key changes reach a running node through
    `keel configure` (D-065, D-066).
  - Names its AWS resources after the node (`<name>`, `<name>-data`,
    `<name>-kache`) and tags them `keel:node`, `keel:os = fedora`, and
    `keel:purpose` when `var.purpose` is set. AWS's own IDs keep resources
    unique, and the IAM role's name is generated by AWS
    ([D-026](decisions.md#d-026--one-fleet-name-drives-node-names-and-tags)).
  - Exports structured outputs (`instance_id`, `public_ip`, `private_ip`,
    `admin_user`, `exec_user`, `data_device_name`, `data_volume_id`) so a fleet
    root can expose a single `nodes` map consumed by `keel ssh` and
    `keel configure`'s Ansible inventory.

The fleet template composes the three modules with one `fleet_name` variable.
It passes the bucket ARN to each node with `enable_kache_profile = true` so
OpenTofu can plan the IAM resources before the bucket ARN is known (D-110).
It exposes `kache_bucket` with `name`, `arn`, and `region` for `keel configure`
and `keel verify`. Older fleets can add the bucket and attach the instance
profiles in place. Without bucket coordinates, Kache stays local-only (D-106).
The provider's `default_tags` put `keel:fleet = <fleet_name>` and
`keel:managed-by = keel` on everything. The first node is `<fleet_name>-1`, which
is also its key in the `nodes` output, so `keel ssh personal-1` matches what the
AWS console shows. A second node is a copy of the node module block with
`-2`. The fleet reads `keys/root/*.pub` and `keys/agent/*.pub` with `fileset`
and passes them to the node as the two key lists. The `nodes` output forwards
`data_volume_id` so the `base` role can identify the EBS volume by its Nitro
serial. Fleets scaffolded before `keel-base` need
`data_volume_id = module.node_1.data_volume_id` added to the node object in
`outputs.tf`; the role uses `data_device_name` only when the volume ID is empty
and fails if a set ID doesn't match.

### Core coding-node roles (`keel-tooling`, step 5a)

After `base` and `tailscale`, `keel/ansible/site.yaml` configures the rest of
the core coding node using defaults and per-node overrides from optional
`<fleet>/keel.yaml` (D-054–D-057):

- **`nix`:** Installs Fedora's `nix` and `nix-daemon`, renders `/etc/nix/nix.conf`
  (flakes, sandbox, `exec_user` allowed but untrusted, job/core/GC limits),
  installs `/etc/profile.d/keel-env.sh` and `~/.bashrc.d/keel-env.sh`, syncs
  `flake.nix` + `flake.lock` to `~/.local/state/keel/flake/`, and installs
  `/usr/local/libexec/keel-nix-build-link` for idempotent per-role out-links.
- **`runtime`:** Builds `keel-node-tools` (`rg`, `just`, `shellcheck`, `shfmt`,
  `jq`) into `~/.local/state/keel/node-tools` and links them into `~/.local/bin`;
  installs rootless `podman` + `podman-compose` with subuid/subgid ranges when
  `podman: true`; builds `keel-kache` into `~/.local/state/keel/kache` and
  renders `~/.config/kache/config.toml` + `~/.cargo/config.toml` when
  `kache: true` (always writing Cargo `jobs`).
- **`git`:** Installs `git` and `gh`, sets global `user.name`/`user.email` when
  configured, includes the `gh` HTTPS credential helper without logging in, and
  when `git_signing: true` generates a node-local `~/.ssh/id_ed25519_signing`
  key (`0600`, never overwritten) with SSH signing and `allowed_signers` (D-056).
- **`claude`, `codex`, `agy`:** Opt-in via `keel_enable_*`. `claude` and `codex`
  build `keel-claude-code` and `keel-codex` from the synced flake (linking every
  binary in `codex`'s `bin/`, including `codex-code-mode-host` and
  `logs_client`). `agy` downloads a pinned, SHA-512 + SHA-256 verified release
  into `~/.local/share/agy/versions/<version>/agy` with a wrapper at
  `~/.local/bin/agy` setting `AGY_CLI_DISABLE_AUTO_UPDATE=true` (D-054).
- **`agentfiles`:** Clones `agentfiles` on `main` only if absent, runs
  `link.py` for enabled providers (plus `--capstan` when enabled), renders
  `~/.config/agent-config/node.md` once (`force: false`), and when
  `agentfiles_pull_timer: true` enables user lingering and installs an hourly
  `keel-agentfiles-sync.timer` (amending D-012 per D-057). Its sync script uses
  a non-blocking `flock` on `~/.local/state/keel/agentfiles-sync.lock` to
  serialize overlapping timer runs (`capstan-sync` itself does not take that
  lock, so manual `capstan-sync --pull --all-hosts` runs are not coordinated by
  it).

### Fleet Hindsight (`keel-primary-hindsight`)

`keel.yaml` gives every node a role: exactly one `primary` (an explicit
`role: primary`, else the sole node or `<fleet>-1`) and the rest `worker`
(D-113). Fleet-wide services live on the primary, starting with Hindsight,
which is off until `hindsight: true` (D-114):

- **Secrets (D-116):** `hindsight_llm_api_key` is the only new Bitwarden
  secret. `keel configure` reads it from the same single `bws secret list` as
  the state passphrase, only when it configures a Hindsight primary for real,
  and passes it only in `ansible-playbook`'s environment as
  `KEEL_HINDSIGHT_LLM_API_KEY`. The primary generates its Postgres password
  and fleet API token once (`0600` under `~/.local/state/keel/hindsight/`).
- **Server (D-115, amended for `maple-agent proxy`):** `hindsight_server` runs
  Postgres and the Hindsight API on the primary as rootless Podman Quadlets
  (six files for two networks, two volumes, and two containers) plus, when
  `hindsight_maple_proxy: true` (the default, requiring `maple: true`), a
  host-side `keel-hindsight-maple-proxy.service` running
  `~/.local/bin/maple-agent proxy --host 127.0.0.1 --port 8889` with no
  fallback key and no CORS. `keel-hindsight.network` is `Internal=true` and is
  the only network Postgres joins; `keel-hindsight-egress.network` carries the
  API container out for `PublishPort`, model downloads, custom endpoints, and
  host loopback access. A Podman drop-in at
  `~/.config/containers/containers.conf.d/50-keel-hindsight.conf` adds
  `pasta_options = ["--map-gw", "--map-host-loopback", "169.254.1.3", {append = true}]`,
  and `keel-hindsight.container` maps `keel-hindsight-maple-proxy` to
  `169.254.1.3` via `AddHost=`, so the API reaches host `127.0.0.1:8889`
  without binding the proxy to Tailscale or the LAN.
  `keel-hindsight-maple-proxy.service` orders `After=maple-agent.service`
  (without `Requires=`/`PartOf=`) so a boot-time staged Maple Agent upgrade
  swaps before the proxy starts while keeping their lifecycles independent;
  `maple-agent.service` remains the sole owner of `keel-activate-maple-agent`,
  and after a manual `maple-agent.service` restart the proxy picks up the new
  binary when restarted or on reboot. Existing primaries automatically stop and
  remove the old `keel-hindsight-maple-proxy.container` Quadlet and
  `ghcr.io/mapleprivacylabs/maple-proxy` image. Postgres's health check uses
  `pg_isready -h 127.0.0.1`. The API publishes only
  `<primary Tailscale IPv4>:8888`, has `StopTimeout=60` inside
  `TimeoutStopSec=75`, and requires the API token. Remaining container images
  are pinned by tag and digest in the role's `vars/main.yaml`.
- **Client (D-117):** `hindsight_client` installs the pinned
  `@vectorize-io/hindsight-coding-agents` the `keel-paseo-npm` way, links
  `keel-node` to `~/.local/bin/node`, wires the enabled harnesses, and merges
  Keel's keys into `~/.hindsight/coding-agent.json`.
- **One Ansible run:** `site.yaml`'s first play runs `hindsight_server`
  after the core roles; a second play runs `hindsight_client`, which reads the
  primary's Tailscale IPv4 and API token with `delegate_to` in Ansible memory.
  Both plays target `keel_targets`; for `keel configure <worker>`, Keel adds
  the primary to the inventory outside that group so the lookup still works.
  Fresh nodes finish Hindsight in the post-join pass alongside Paseo.
- **Verify:** `keel verify` checks the primary's services, state-file modes,
  `/health` on `<primary Tailscale IPv4>:8888`, and (with
  `hindsight_maple_proxy: true`) `/health` on `127.0.0.1:8889`, and every
  Hindsight node's `node:sqlite`, pinned client, `coding-agent.json`, harness
  wiring, and an authenticated `GET /v1/default/banks`, reading the token only
  inside Python on the node.

Linux only, with a post-merge live trial instead of a mid-plan gate (D-118).

### Later features (steps 5b–6)

- **Step 5b — `keel-daemons` (built, pending its post-merge live trial):**
  `paseo` (via the pinned `@getpaseo/cli` npm release and user service),
  `maple-agent` (Minisign-verified stable-feed install and user service),
  opt-in Anytype, and `capstan_backends` in `keel.yaml` writing Capstan's
  `backends.yaml` (D-072–D-081).
- **`keel-extras` (next):** Opt-in Virtual Desktop and CUA Driver (D-053).
  Pre-cloning repositories onto a node is later work (D-072).
- **Step 6 (Proxmox, adopt, and cleanup, D-059):** Add the Proxmox OpenTofu
  module and adopt flow for existing machines, then retire the nine old prose
  node skills, `node-contract.md`, and `SETUP.md`.

## Tradeoffs

Putting non-secret fleet definitions straight in `.tf` files means editing HCL
instead of a custom YAML format, and carrying Ansible-specific knobs separately
in the generated inventory. In return, Keel drops thousands of lines of custom
schema validation and rendering code, and OpenTofu stays directly readable and
usable.

Starting `keel-aws` with plain local state and standard AWS credentials meant
the first live trial didn't exercise state encryption or Bitwarden. In return,
I could verify real EC2 provisioning, cloud-init, non-sudo user setup, and SSH
behavior in a ~900-line PR before layering secrets and Ansible on top.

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

Running Hindsight's Maple Proxy as host-side `maple-agent proxy` bound to
`127.0.0.1:8889` drops a separately pinned container image and reuses the
Minisign-verified Maple Agent install Keel already manages, without exposing
the proxy on Tailscale or the LAN (which binding `0.0.0.0`, the VPC/LAN IP for
default `host.containers.internal`, or the Tailscale IP would do). Reaching
host loopback from the bridge-networked API container uses a user-level Podman
drop-in (`pasta_options = ["--map-gw", "--map-host-loopback", "169.254.1.3", {append = true}]`),
avoiding root dummy interfaces and host firewall rules, `podman unshare
--rootless-netns` lifecycle fragility, or breaking Postgres's `Internal=true`
bridge isolation. In return, any non-internal rootless Podman container run by
`agent` can reach host `127.0.0.1` at `169.254.1.3` (acceptable under D-020's
single-user trust boundary, and `maple-agent proxy` carries no fallback key),
and container-to-proxy reachability depends on Podman's `pasta` backend
(default on Fedora 45).

## Open questions

None block the next feature. These remain:

- **Beta AMI selection:** Resolved by `keel-fedora-pin` (D-099, D-102). The
  `aws-node` module now pins `fedora_release` (default `45`) with a strict
  `name_regex` and postcondition that reject ELN, Rawhide, and Beta images, and
  `keel-tools` pins `ansible-core` 2.22+ via `nixpkgs-ansible` for Fedora 45's
  Python 3.15.
- **Offline test style (`keel-aws`):** `tests/test_keel_aws_tofu.py` and the
  fleet contract test match HCL with regular expressions. Harmless refactors can break them.
  Revisit if they start getting in the way.
- **Virtual Desktop/CUA:** User service setup for `keel-extras` (D-053).
- **Kache S3 credentials for adopted nodes:** `keel-kache-s3` resolves AWS
  access with bucket-scoped EC2 instance profiles over IMDSv2. IAM credentials
  for non-AWS nodes remain deferred to the adopt flow in step 6 (D-105).
- **Proxmox provider & macOS adopt:** Provider choice and non-Fedora adoption.
  Blocks the Proxmox/adopt feature.

The YubiKey policy and `TF_ENCRYPTION` questions are resolved by D-030 and
D-032 in Anytype. Onboarding uses an existing PIV identity, with
`touch=always` and `pin=once` as the generation defaults. Keel sets
`TF_ENCRYPTION` using PBKDF2 and AES-GCM and enforces encryption for state and
plans.

## Supporting documents

- [Decision log](decisions.md)
- [Capstan design](../capstan/design.md), for what a node must provide
- [OpenTofu state and plan encryption](https://opentofu.org/docs/language/state/encryption/)
