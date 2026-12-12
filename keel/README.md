# Keel

Keel creates and reaches agent nodes with one `keel` CLI over OpenTofu:

- `keel` (`bin/keel`), wrapping the pinned `tofu` and `jq` from this
  repository's flake: `init`, `plan`, `apply`, `destroy`, `output`, `ssh`, and
  `version`.
- OpenTofu modules under `tofu/modules/`: `aws-network` (VPC, public subnet,
  security group with port 22 closed by default) and `aws-node` (Fedora Cloud
  EC2 instance with a separate data volume, key-only `root`, and a non-sudo
  `agent` execution user).
- `templates/aws-fleet/`, the starter fleet `keel init` writes into an empty
  directory.

See the [design](../docs/designs/keel/design.md) for what's planned next.

## Workstation setup

Build the pinned tools and link `keel` alongside the agents that machine runs:

```bash
nix build .#keel-tools --out-link ~/.local/state/keel/tools
./link.py --tools codex,claude --keel
```

`keel` looks for `tofu` and `jq` in `~/.local/state/keel/tools` (override with
`KEEL_TOOLS`). `keel version` prints the pinned versions.

## Stand up a node

Fleet directories live in your private fleet repository, not here. Every fleet
command works on the current directory, or pass `--fleet <dir>` to point at
another one. Make AWS credentials available through any profile or environment
OpenTofu's AWS provider reads (for example `AWS_PROFILE`).

From an empty fleet directory:

```bash
mkdir -p ~/projects/fleets/personal && cd ~/projects/fleets/personal
keel init
keel plan --bootstrap-ssh
keel apply
```

- `keel init` prompts for the fleet name (default: directory name), AWS region
  (`us-east-2`), instance type (`t3.medium`), key file name (default: your login
  name), and root and agent SSH public keys from `ssh-add -L`, writes the fleet
  files, and runs `tofu init`. Without a terminal, pass flags instead (`--name`,
  `--region`, `--instance-type`, `--key-name`, `--root-key <file>`,
  `--agent-key <file>`, `--ref <commit>`). In a directory that already has `.tf`
  files, `keel init` only runs `tofu init`.
- `keel plan --bootstrap-ssh` looks up this machine's public IPv4, opens port 22
  to that `/32` (use `--ssh-cidr <cidr>` for a specific CIDR, or omit both to
  keep port 22 closed), and saves the plan to `tfplan`.
- `keel apply` applies that saved `tfplan` without prompting and refuses if you
  haven't run `keel plan` first.

Wait for cloud-init to finish, then check the node (the first node is named
`<fleet>-1`, so `personal-1` here):

```bash
keel ssh personal-1                  # agent user, offering keys/agent/*.pub
keel ssh personal-1 --user root      # root, offering keys/root/*.pub
keel ssh personal-1 -- sudo -n true  # fails: no sudo
keel ssh personal-1 -- lsblk         # shows the data volume
```

Tear it down when done (plain `keel destroy` prompts; `--yes` skips the prompt):

```bash
keel destroy --yes
```

## Fleet files, keys, and state

- **Keys (`keys/root/` and `keys/agent/`):** Each folder holds `<name>.pub`
  files (lowercase letters, digits, and `-`), read in sorted order for `root`
  and `agent` logins respectively. `keel ssh` passes `-o IdentitiesOnly=yes` and
  `-i` for every `.pub` in the matching folder so an SSH agent offers only the
  fleet's keys. To add a teammate, drop their `.pub` into `keys/root/`,
  `keys/agent/`, or both, then run `keel plan` and `keel apply` (changing keys
  rebuilds the instance because cloud-init runs on first boot).
- **Pinned module sources:** `main.tf` points each module at
  `git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/<module>?ref=<commit>`,
  defaulting to your `agentfiles` checkout's `HEAD` (or `--ref <commit>`). That
  commit must already be on a remote-tracking branch so OpenTofu can fetch it.
  Each module line carries its own `?ref=`, so `aws-network` and `aws-node` can
  move independently.
- **State and gitignore:** Commit the `.tf` files, `terraform.tfvars`, `keys/`,
  `.gitignore`, `.terraform.lock.hcl`, and `terraform.tfstate` to your private
  fleet repository (`terraform.tfstate` is plain local state for now and holds
  node IPs and public keys, so keep the repo private). `keel init` adds
  `.terraform/` and `tfplan` to `.gitignore`, keeping the saved plan file out of
  Git.

`keel --help` lists every subcommand and option.
