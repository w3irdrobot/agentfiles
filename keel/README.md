# Keel

Keel creates and reaches agent nodes with one command. `keel-aws`, the first
feature, ships:

- `keel`, a Bash CLI wrapping the pinned OpenTofu and jq from this repository's
  flake: `init`, `plan`, `apply`, `destroy`, `output`, `ssh`, and `version`.
- OpenTofu modules under `tofu/modules/`: `aws-network` (VPC, public subnet,
  security group with port 22 closed by default) and `aws-node` (one Fedora
  Cloud EC2 instance with a key-only root and a non-sudo execution user).
- `examples/aws-fleet/`, a fleet root composing both modules for one sample
  node, exporting the `nodes` map `keel ssh` reads.

Everything not listed here (onboarding secrets, Ansible configuration, Proxmox)
is planned, not shipped; see the [design](../docs/designs/keel/design.md).

## Workstation setup

Build the pinned tools and link the `keel` command. Pick the `--tools` list for
the agents that machine runs, as with the rest of `link.py`:

```bash
nix build .#keel-tools --out-link ~/.local/state/keel/tools
./link.py --tools codex,claude --keel
```

`keel` finds its tofu and jq in `~/.local/state/keel/tools` (override with
`KEEL_TOOLS`). `keel version` prints the pinned versions.

## Start a fleet from the example

Fleet roots live in your private fleet repository, not here. Copy the example
and point the module sources at your `agentfiles` checkout:

```bash
cp -r keel/examples/aws-fleet/ ~/projects/fleets/personal/
```

Edit the two `source = "../../tofu/modules/..."` lines in `main.tf` to a pinned
path, for example your local checkout:

```hcl
source = "/home/you/projects/github.com/w3irdrobot/agentfiles/keel/tofu/modules/aws-network"
```

or a Git ref, which `keel init` downloads:

```hcl
source = "git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/aws-network?ref=<commit>"
```

Set your SSH public keys, either in a `terraform.tfvars` file (keep the
repository private either way) or through the environment:

```bash
export TF_VAR_ssh_public_keys='["ssh-ed25519 AAAA... you@workstation"]'
```

State stays local to the fleet directory (`terraform.tfstate`), so it holds the
node's IPs and keys; encrypted, committed state arrives with the secrets
feature.

## Live trial

With AWS credentials available to OpenTofu (for example
`AWS_PROFILE=admin`), run these from `~/projects`, so `fleets/personal`
resolves to the fleet you copied:

```bash
keel init fleets/personal
keel plan fleets/personal --bootstrap-ssh
keel apply fleets/personal --bootstrap-ssh
```

`--bootstrap-ssh` looks up this machine's public IPv4 and opens port 22 to that
one address for the run; without it the security group keeps port 22 closed.
Wait for cloud-init to finish, then check the node:

```bash
keel ssh fleets/personal builder-1
```

That connects as the execution user (`w3irdrobot` by default), which has no
sudo. Confirm it, and that the key works for administration:

```bash
keel ssh fleets/personal builder-1 -- sudo -n true   # fails: no sudo
keel ssh fleets/personal builder-1 --user root       # connects with the same key
```

Then clean up:

```bash
keel destroy fleets/personal
```

`keel --help` lists every subcommand and option.
