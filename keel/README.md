# Keel

Keel creates and reaches agent nodes with one `keel` CLI over OpenTofu:

- `keel` (`bin/keel`) wraps OpenTofu and handles fleet onboarding and SSH.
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

`keel-tools` pins `tofu`, `jq`, `age`, `age-plugin-yubikey`, and `bws`. Keel
runs them from `$KEEL_TOOLS/bin` (default `~/.local/state/keel/tools`), and
`keel version` prints all five. Nixpkgs marks `bws` as unfree, and the flake
allows it as the sole unfree package.

Create one age identity in a YubiKey PIV slot per YubiKey and reuse it across
fleets. `age-plugin-yubikey` uses `touch=always` and `pin=once` by default.

```bash
~/.local/state/keel/tools/bin/age-plugin-yubikey --generate --name keel
```

In Bitwarden Secrets Manager, create a project and a dedicated machine account
for each fleet. Give the account access to the fleet's project, with exactly one
visible secret named `tofu_state_passphrase` whose value is at least 16
characters. Create a machine-account access token for the workstation you are
onboarding.

Keel runs `bws` with its own config at `~/.local/state/keel/bws.toml` (pinned
to the Bitwarden US cloud, with `bws`'s state cache turned off), so it never
writes `~/.config/bws/state`. If an earlier run left that directory behind,
remove it once: `rm -rf ~/.config/bws/state`.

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
  name in lowercase), and root and agent SSH public keys from `ssh-add -L`.
  Without a terminal, supply `--root-key <file>` and `--agent-key <file>` and
  override the other defaults as needed with `--name`, `--region`,
  `--instance-type`, or `--key-name`. On a terminal, `init` scaffolds the
  fleet, runs `tofu init`, and onboards this workstation (one token prompt,
  one YubiKey touch). Without a terminal, `init` never onboards: a new fleet
  ends with `keel: run keel onboard before keel plan`, and an existing fleet
  with state fails until you run `keel onboard`. If onboarding itself fails,
  the fleet stays initialized; run `keel onboard` to finish. With existing
  `.tf` files, `init` skips scaffolding, onboards first on a terminal, and
  then runs `tofu init` with encrypted state. Once `terraform.tfstate` exists,
  `init` requires onboarding and encrypted state.
- `keel onboard` runs the token onboarding that `keel init` runs for you.
  Reach for it directly to replace a saved token (`--force`), to read the
  token from stdin in a script (`--token-stdin`), or to finish an
  interrupted onboarding. It prompts silently for the fleet's Bitwarden
  access token. With one YubiKey identity it selects that one; with several
  it prompts you to choose, or `--recipient <age1yubikey1...>` picks one
  (required with several identities and no terminal). Touch the YubiKey when
  prompted. Keel saves the encrypted token and identity only after checking
  that the YubiKey can decrypt the token and Bitwarden returns a usable state
  passphrase.
- `keel plan --bootstrap-ssh` looks up this machine's public IPv4, opens port 22
  to that `/32` (use `--ssh-cidr <cidr>` for a specific CIDR, or omit both to
  keep port 22 closed), and saves the encrypted plan to `tfplan`.
- `keel apply` requires that saved `tfplan` and applies it without prompting.

Wait for cloud-init to finish, then check the node (the first node is named
`<fleet>-1`, so `personal-1` here). `keel ssh` needs a YubiKey touch to read
the node's address from encrypted state before it connects.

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

## Use an existing fleet on another workstation

After workstation setup, clone the private fleet repository and enter the
fleet directory. One command onboards this workstation with its own access
token (touch the YubiKey when prompted), loads the encryption, and
initializes OpenTofu:

```bash
keel init
keel ssh personal-1
```

`init` onboards on a terminal before running `tofu init` when the fleet
isn't onboarded yet, which takes two YubiKey touches on first run. If
onboarding is interrupted, re-run `keel init`. A fleet with plaintext
`terraform.tfstate` is refused before the token prompt; Keel never migrates
plaintext state.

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
  defaulting to your `agentfiles` checkout's `HEAD`; `keel init --ref <ref>`
  pins a different commit. That commit must already be on a
  remote-tracking branch so OpenTofu can fetch it. Each module line carries its
  own `?ref=`, so `aws-network` and `aws-node` can move independently.
- **State and gitignore:** Commit the `.tf` files, `terraform.tfvars`, `keys/`,
  `.gitignore`, `.terraform.lock.hcl`, and encrypted `terraform.tfstate` to your
  private fleet repository. When scaffolding a fleet, `keel init` adds
  `.terraform/`, `tfplan`, and `terraform.tfstate.backup` to `.gitignore`. Add
  those entries to existing fleets if needed. Keel refuses plaintext state.
  In-place migration is unsupported.
- **Workstation files:** Onboarding stores the encrypted token in
  `~/.local/state/keel/tokens/<fleet>.age` and the non-secret YubiKey identity
  stub in `~/.local/state/keel/identities/<fleet>.txt`. `KEEL_STATE_DIR`
  overrides the `~/.local/state/keel/` base for those files and for Keel's
  own `bws.toml` config. `<fleet>` comes from
  `fleet_name` in `terraform.tfvars` or defaults to the fleet directory name.
  Keel keeps these files on the workstation, outside the fleet repository.
  For `plan`, `apply`, `destroy`, `output`, and `ssh`, Keel requires onboarding
  and asks you to touch the YubiKey to unlock the token. It fetches the
  passphrase from Bitwarden at run time to configure OpenTofu state and plan
  encryption.

`keel --help` lists every subcommand and option.
