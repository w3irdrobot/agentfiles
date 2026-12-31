# Keel

Keel creates and reaches agent nodes with one `keel` CLI over OpenTofu:

- `keel` (`bin/keel`) wraps OpenTofu and Ansible and handles fleet onboarding,
  configuration, verification, SSH, and watching a node's desktop.
- OpenTofu modules under `tofu/modules/`: `aws-network` (VPC, public subnet,
  security group with port 22 closed by default), `aws-kache-bucket` (a
  private S3 bucket for the fleet's Rust build cache), and `aws-node`
  (Fedora Cloud EC2 instance with a separate data volume, key-only `root`,
  and a non-sudo `agent` execution user).
- `ansible/`, the `site.yaml` playbook and core coding-node roles (`base`,
  `tailscale`, `nix`, `runtime`, `git`, `claude`, `codex`, `agy`, `maple`, `paseo`,
  `anytype`, `gui`, `playwright`, `agentfiles`)
  that `keel configure` runs.
- `templates/aws-fleet/`, the starter fleet `keel init` writes into an empty
  directory.

See the [design](../docs/designs/keel/design.md) for what's planned next.

## Workstation setup

Build the pinned tools and link `keel` alongside the agents that machine runs:

```bash
nix build .#keel-tools --out-link ~/.local/state/keel/tools
./link.py --tools codex,claude --keel
```

`keel-tools` pins `tofu`, `jq`, `age`, `age-plugin-yubikey`, `bws`, `ansible`,
and `python3` (with `pyyaml`). Keel runs them from `$KEEL_TOOLS/bin` (default
`~/.local/state/keel/tools`), and `keel version` prints all seven. On Linux
it also carries TigerVNC's `vncviewer` for `keel view`. `ansible` comes from
its own `nixpkgs-ansible` flake input so bumping it for a newer Fedora's Python
does not move the other pinned tools (D-102). Nixpkgs
marks `bws` and `claude-code` as unfree; `flake.nix` allows only those two in
`allowUnfreePredicate` (D-054).

Keel requires a hybrid post-quantum (PQ) YubiKey identity for new and
replacement tokens. Check `keel version` for age 1.4.0 and age-plugin-yubikey
0.6.0. If you have older tools, rebuild `keel-tools` as shown above.
Create one identity in a free PIV slot per YubiKey and reuse it across fleets.
Keep any old slots until you've migrated every fleet that uses them.

```bash
~/.local/state/keel/tools/bin/age-plugin-yubikey --generate --type tagpq --name keel
```

Keep the defaults of `touch=always` and `pin=once`. The YubiKey handles the
P-256 part of decryption. The plugin reads the ML-KEM seed from PIN-protected
storage on the key. Touch protects the P-256 operation, but someone with the
YubiKey and PIN can extract the seed without a touch. See
[age's YubiKey guidance](https://age-encryption.org/pq-warning).

In Bitwarden Secrets Manager, create a project and a dedicated machine account
for each fleet. Give the account access to the fleet's project, with exactly one
visible secret named `tofu_state_passphrase` whose value is at least 16
characters. Create a machine-account access token for the workstation you are
onboarding.

Keel runs `bws` with its own config at `~/.local/state/keel/bws.toml` (pinned
to the Bitwarden US cloud, with `bws`'s state cache turned off), so it never
writes `~/.config/bws/state`. If an earlier run left that directory behind,
remove it once: `rm -rf ~/.config/bws/state`.

### Migrate an existing workstation

Existing tokens still decrypt with their saved identity under age's default
policy. Upgrading the tools leaves those files unchanged. To check a token
without decrypting it, substitute your fleet name for `personal` below.
Look for `mlkem768p256tagv2` in the output for a hybrid YubiKey token.

```bash
~/.local/state/keel/tools/bin/age-inspect ~/.local/state/keel/tokens/personal.age
```

1. Create the hybrid identity above if you don't already have one. The
   `age1tagpq1...` recipient identifies it. The old `age1yubikey1...` and
   `age1tag1...` recipients are both non-PQ.
2. For each fleet on this workstation, create a fresh Bitwarden access token
   for the same machine account. Leave `tofu_state_passphrase` unchanged.
3. In the fleet directory, run `keel onboard --force` and enter the new token
   at the hidden prompt. Keel verifies decryption and Bitwarden access before
   replacing the saved files. The `--force` flag here belongs to Keel.
   Never overwrite a YubiKey slot you still need.
4. Check the new file with `age-inspect`, then revoke the old Bitwarden token
   once no workstation needs it. This protects against future use of a token
   recovered from an old copy. No OpenTofu state migration is needed.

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
keel configure
keel plan && keel apply            # close bootstrap port 22
keel verify                        # verify provisioned state + manual login checklist
```

- `keel init` prompts for the fleet name (default: directory name), AWS region
  (`us-east-2`), instance type (`t3.medium`), key file name (default: your login
  name in lowercase), root and agent SSH public keys from `ssh-add -L`, and the
  fleet's Git settings (see Fleet configuration below).
  Without a terminal, supply `--root-key <file>` and `--agent-key <file>` and
  override the other defaults as needed with `--name`, `--region`,
  `--instance-type`, or `--key-name`. On a terminal, `init` scaffolds the
  fleet with `aws-network`, `aws-kache-bucket`, and `aws-node`, runs
  `tofu init`, and onboards this workstation (one token prompt, one YubiKey
  touch). The fleet name must start with a lowercase letter, contain only
  lowercase letters, digits, and hyphens, be at most 30 characters, and
  end with a letter or digit. Without a terminal, `init` never onboards: a new
  fleet ends with `keel: run keel onboard before keel plan`, and an existing
  fleet with state fails until you run `keel onboard`. If onboarding itself
  fails, the fleet stays initialized. Run `keel onboard` to finish. With
  existing `.tf` files, `init` skips scaffolding, onboards first on a terminal,
  and then runs `tofu init` with encrypted state. Once `terraform.tfstate` exists,
  `init` requires onboarding and encrypted state.
- `keel onboard` runs the token onboarding that `keel init` runs for you.
  Reach for it directly to replace a saved token (`--force`), to read the
  token from stdin in a script (`--token-stdin`), or to finish an
  interrupted onboarding. It prompts silently for the fleet's Bitwarden
  access token. Keel skips non-PQ identities and selects a single hybrid
  identity automatically. With several hybrid identities, choose from the
  menu or pass the full `--recipient <age1tagpq1...>` from
  `~/.local/state/keel/tools/bin/age-plugin-yubikey --list` (required without
  a terminal). Touch the YubiKey when prompted. Keel saves the encrypted
  token and identity only after checking
  that the YubiKey can decrypt the token and Bitwarden returns a usable state
  passphrase.
- `keel plan --bootstrap-ssh` looks up this machine's public IPv4, opens port 22
  to that `/32` (use `--ssh-cidr <cidr>` for a specific CIDR, or omit both to
  keep port 22 closed), and saves the encrypted plan to `tfplan`.
- `keel apply` requires that saved `tfplan` and applies it without prompting.

Wait for cloud-init to finish before the first connection; the first node is
named `<fleet>-1` (`personal-1` here).

### Fleet configuration (`keel.yaml`)

You never have to create `keel.yaml` by hand. When it's missing and stdin is a
terminal, `keel init` — and `keel configure`, once the fleet resolves and the
onboarding check passes, before it builds the inventory — asks for `Git name`
(default: `git config --global user.name`, blank if unset), `Git email`
(default: `git config --global user.email`, blank if unset), and `Generate a
commit signing key on each node? [Y/n]` (default yes), then writes a minimal
`keel.yaml` with those answers under `defaults:`. Blank name or email answers
are left out. Without a terminal, or during a dry run (`--check`, `-C`, or a
parse/list mode), nothing is written and built-in defaults are used. An
existing `keel.yaml` is never overwritten, and `keel verify` never asks. Edit
`keel.yaml` by hand only to turn a role off or override a node.

A fleet directory may include an optional non-secret `keel.yaml` beside its `.tf`
files to override Ansible defaults or per-node toggles without touching
encrypted OpenTofu state (D-055):

```yaml
defaults:
  git_name: "Alex"
  git_email: "alex@example.com"
  git_signing: true
  podman: true
  kache: true
  kache_remote: true
  kache_remote_prefix: "artifacts"
  claude: true
  codex: true
  agy: true
  maple: true
  paseo: true
  paseo_relay: false
  anytype: false
  gui: false
  playwright: false
  capstan: true
  capstan_backends:
    github.com/w3irdrobot/agentfiles:
      backend: anytype
      space: Personal
  agentfiles_pull_timer: true
  hindsight: false
  hindsight_maple_proxy: true
  hindsight_llm_provider: "openai"
  hindsight_llm_model: "deepseek-v4-1-flash-1214"

nodes:
  personal-1:
    role: primary   # optional: <fleet>-1 (or the sole node) defaults to primary
    agy: false
    kache_remote: false
```

Supported keys (all optional): `nix_max_jobs` (`2`), `nix_cores` (`4`),
`nix_min_free` (`"10737418240"`), `nix_max_free` (`"21474836480"`) (plain byte
counts, an integer or a digit string; Nix rejects size suffixes such as
`"10GiB"`), `podman` (`true`), `kache` (`true`), `kache_max_size` (`"50GiB"`),
`kache_remote` (`true`), `kache_remote_prefix` (`"artifacts"`), `cargo_jobs` (`4`),
`git_name` (`""`), `git_email` (`""`), `git_signing` (`false`), `claude`
(`true`), `codex` (`true`), `agy` (`true`), `maple` (`true`), `paseo` (`true`),
`paseo_relay` (`false`), `anytype` (`false`), `gui` (`false`),
`playwright` (`false`), `capstan` (`true`), and `agentfiles_pull_timer`
(`true`). The Hindsight keys configure the fleet's shared Hindsight memory
(D-114): `hindsight` (`false`), `hindsight_maple_proxy` (`true`),
`hindsight_llm_provider` (`"openai"`), `hindsight_llm_model`
(`"deepseek-v4-1-flash-1214"`, used through Maple Proxy), and
`hindsight_llm_base_url` (`""`, for your own OpenAI-compatible endpoint with
`hindsight_maple_proxy: false`). A worker with `hindsight: true` also requires
it on the primary, a `hindsight: true` primary requires `podman: true`,
`hindsight_maple_proxy: true` on a `hindsight: true` primary requires
`maple: true`, and on a `hindsight: true` primary `hindsight_maple_proxy: true`
together with a non-empty `hindsight_llm_base_url` is rejected. `capstan_backends` is absent by default:
a mapping in the shape of `~/.config/capstan/backends.yaml`'s `repos:` stanza
(each key a repository path, each value a mapping with a non-empty string
`backend` and only string values). When set, `keel configure` writes it to
`~/.config/capstan/backends.yaml` on every node, replacing any hand edits,
and a node-level value replaces the default whole (D-080). Both
`keel configure` and `keel verify` parse `keel.yaml` through
`keel/lib/fleet_config.py`, which rejects unknown keys, wrong types, and
unknown node names.

`role` is a per-node key (`primary` or `worker`) and is rejected under
`defaults`. Every fleet resolves exactly one primary (D-113): an explicit
`role: primary` wins, and without one the sole node of a single-node fleet
and `<fleet>-1` of a multi-node fleet default to primary unless they say
`role: worker`. Zero or multiple primaries fail validation, so a multi-node
fleet whose names don't include `<fleet>-1` sets `role: primary` explicitly.
`fleet_config.py` emits `keel_node_role` and `keel_primary_node` for every
node, `keel verify` prints the role in each node's header, and `node.md`
records it.

With `kache: true`, Kache uses the fleet's S3 bucket by default when the
`kache_bucket` OpenTofu output provides a name and region. Set
`kache_remote: false` under `defaults` or for one node to use its local cache
only. `kache_remote_prefix` sets the S3 object prefix. Use slash-separated
segments made up of letters, digits, `.`, `_`, or `-`, with no empty segments.
Run `keel configure` after changing either setting.

### Configure the node

`keel configure [--fleet <dir>] [--bootstrap] [--upgrade maple] [node] [-- <ansible-playbook args>]`
configures every node in the `nodes` output, or just the named node. It
unlocks the fleet's state once, reads `nodes` and the optional `kache_bucket`
from `tofu output -json`, unsets `TF_ENCRYPTION` and `BWS_ACCESS_TOKEN`,
merges optional `keel.yaml` hostvars, validates the fleet's `keys/` (both
folders must hold a valid public key, or the run stops before Ansible), writes
`inventory.json` in a private temporary directory (removed on exit), and runs
the pinned `ansible-playbook` against `keel/ansible/site.yaml` from this
checkout.

`site.yaml` runs two plays. The first runs fifteen roles in order (each
tagged with its role name), then `hindsight_server` on a `hindsight: true`
primary; the second runs `hindsight_client` on every `hindsight: true` node
once the first play has finished everywhere (both tagged `hindsight`, see
[Fleet Hindsight](#fleet-hindsight)). Both plays target the `keel_targets`
inventory group, which lists the nodes you asked to configure:

- **`base`:** Ensures `python3-libdnf5` is present (installed on new nodes by
  cloud-init, installed on real runs, and required before a `--check` dry run),
  sets the hostname, installs `bzip2` and `vim-enhanced` (`vim`, leaving Fedora's default
  `EDITOR` alone), formats a blank data volume as Btrfs labeled
  `agent-data` (matching AWS Nitro `data_volume_id`, falling back to
  `data_device_name` only when `data_volume_id` is empty, and refusing the root
  disk, partitioned disks, or non-Btrfs filesystems), mounts `/srv/agent-data`,
  `@projects`, `@cache`, `@cargo`, `@containers`, and `@nix`, syncs root's and
  the execution user's `authorized_keys` to exactly the fleet's `keys/`
  (`0700` `.ssh`, `0600` file, D-066), enables user lingering so services
  can start at boot, and configures
  `dnf5-automatic.timer` in `/etc/dnf/automatic.conf` (`upgrade_type = default`,
  `apply_updates = yes`, `reboot = never`).
- **`tailscale`:** Installs Tailscale and starts `tailscaled`.
- **`nix`:** Installs Fedora's `nix` and `nix-daemon`, configures
  `/etc/nix/nix.conf` (flakes, sandbox, untrusted execution user, build/GC
  limits), adds `~/.local/bin` and `NIX_REMOTE=daemon` via
  `/etc/profile.d/keel-env.sh` and `~/.bashrc.d/keel-env.sh`, syncs the flake
  (`flake.nix` and `flake.lock`) into `~/.local/state/keel/flake/`, and
  installs `/usr/local/libexec/keel-nix-build-link`.
- **`runtime`:** Builds `keel-node-tools` (`rg`, `just`, `shellcheck`, `shfmt`,
  `jq`, and `minisign`) into `~/.local/state/keel/node-tools` and links all
  but `minisign` into `~/.local/bin` (the `maple` role calls `minisign` from
  the out-link);
  installs rootless `podman` + `podman-compose` with subuid/subgid ranges when
  `podman: true`; builds `keel-kache` into `~/.local/state/keel/kache` and
  writes `~/.config/kache/config.toml` and `~/.cargo/config.toml` when
  `kache: true` (always writing Cargo `jobs`). With remote caching active,
  it sets `local_only = false` and writes `[cache.remote]` with `type = "s3"`,
  the bucket name and region from `kache_bucket`, and `kache_remote_prefix`.
  Otherwise it writes `local_only = true` and omits `[cache.remote]`. When
  the binary or Kache config changes, the role runs `kache daemon stop` as
  the execution user. The daemon starts on demand on the next build.
- **`git`:** Installs `git` and `gh`, sets global `user.name`/`user.email` when
  set in `keel.yaml`, includes the `gh` HTTPS credential helper without logging
  in, and when `git_signing: true` generates a node-local
  `~/.ssh/id_ed25519_signing` key (`0600`, never overwritten), enables SSH
  signing, and writes `~/.config/git/allowed_signers` (D-056).
- **`keyring`:** Installs `gnome-keyring` and `libsecret` (`secret-tool`),
  overrides `~/.local/share/dbus-1/services/org.freedesktop.secrets.service` so
  D-Bus activation uses `gnome-keyring-daemon.service`, wires
  `gnome-keyring-daemon.service` into `default.target.wants` so it starts on a
  headless lingering session, enables and starts both the socket and service,
  and installs `~/.local/bin/keel-keyring-unlock` to unlock (or initialize) the
  login keyring over the control socket after a reboot.
- **`claude`, `codex`, `agy`:** Run when enabled in `keel.yaml`. `claude` and
  `codex` build `keel-claude-code` and `keel-codex` from the synced flake
  (linking every executable in `codex`'s `bin/`, including
  `codex-code-mode-host` and `logs_client`). `agy` installs a pinned SHA-512 +
  SHA-256 verified binary under `~/.local/share/agy/versions/<version>/agy` with
  a wrapper at `~/.local/bin/agy` exporting `AGY_CLI_DISABLE_AUTO_UPDATE=true`
  (D-054). With `agy` 1.5.14+, signing in over SSH saves the token in
  `~/.gemini/antigravity-cli/antigravity-oauth-token-unified` if any of
  `SSH_CONNECTION`, `SSH_CLIENT`, or `SSH_TTY` is set. Clearing all three
  for the login saves the token in GNOME Keyring.
- **`maple`:** On x86_64 Linux, verifies the stable feed's Minisign signature
  and the bundle's signed size and SHA-256, then runs the vendor installer
  and enables `maple-agent.service` for the execution user. A plain
  `keel configure` leaves an installed Maple Agent alone (D-074). The unit's
  `ExecStartPre` runs `/usr/local/libexec/keel-activate-maple-agent`, which
  applies a staged upgrade on the next start (see
  [Upgrade components](#upgrade-components)). SSH to the
  node, run `maple-agent login`, then `maple-agent remote enable` and pair.
  If the host exited before pairing, start it with
  `systemctl --user start maple-agent.service` after pairing.
- **`paseo`:** Builds `keel-node` (Node.js 22 with npm) into
  `~/.local/state/keel/node` and installs the `@getpaseo/cli` version pinned in
  `roles/paseo/files/paseo/` (currently 0.23.0) into
  `~/.local/share/paseo/versions/<version>` (D-104).
  `/usr/local/libexec/keel-paseo-install` runs `npm ci --ignore-scripts` from
  the committed `package-lock.json` in a staging directory, checks
  `npm audit signatures` and that `node-pty` and esbuild load, then moves the
  install into place and writes a `.keel-installed` marker holding the
  lockfile's SHA-256. No dependency install script runs on the node (D-105).
  A rerun whose marker matches skips the install; `--check` reports "would
  install Paseo <version>" instead. `~/.local/bin/paseo` is a launcher that
  runs that version under `keel-node`. A new version, or a new `keel-node`,
  goes live only when no agent is running (D-106): if `paseo.service` is
  active and `paseo ls -a -g --json` shows a `running` agent or fails, the
  role leaves the launcher and daemon on the old version and prints how many
  are running. Otherwise it switches the launcher, restarts the service, and
  removes older marked versions except the one it replaced.
  `paseo.service` runs the daemon for the execution user with the auto-updater
  off (D-075). `/usr/local/libexec/keel-paseo-config` edits
  `~/.paseo/config.json` in place (mode `0600`), setting `daemon.listen` to
  the node's `tailscale ip -4` address on port 6767, `daemon.relay.enabled`
  to `paseo_relay` (default `false`; set `true` on nodes you want to reach from
  a phone on another tailnet), and replacing `agents.providers` with the
  node's enabled agents while leaving `daemon.auth.password` and all other
  keys alone (D-076, D-077); any change restarts the service. The provider map
  enables `claude`, `codex`, `antigravity`, and (on x86_64) `maple` as a
  custom ACP provider when their `keel.yaml` toggles are on, and sets every
  disabled provider plus Paseo's other built-ins (`copilot`, `opencode`,
  `muse`, `mistral-vibe`, `pi`, `omp`) to `{"enabled": false}`. When Tailscale
  has no IPv4 yet, the role skips Paseo and `keel configure` reruns it after
  the node joins Tailscale (D-086). Set the password manually over SSH with
  `paseo daemon set-password` (D-078). The built-in Antigravity provider runs
  `agy acp` under `paseo.service` without the SSH variables, so it looks in
  GNOME Keyring. [Sign in to Antigravity for Paseo](#sign-in-to-antigravity-for-paseo)
  even if `agy` already works over SSH. To register Maple Agent on a machine
  Keel doesn't manage, add an entry under `agents.providers` in
  `~/.paseo/config.json` and restart Paseo:

  ```json
  "maple": {
    "extends": "acp",
    "label": "Maple Work",
    "command": ["/home/<user>/.local/bin/maple-agent", "acp"]
  }
  ```
- **`anytype`:** Opt-in (`anytype: true`, default `false`). On x86_64 or
  aarch64 Linux, installs a pinned, SHA-256-verified `anytype-cli` release to
  `~/.local/bin/anytype` and runs `anytype.service` (`anytype serve`) as a user
  service listening on `127.0.0.1:31012` (D-079). Account setup, joining the
  Space, and writing `~/.config/capstan/anytype.yaml` stay manual — see
  [Anytype bot setup](#anytype-bot-setup).
- **`gui`:** Opt-in (`gui: true`, default `false`). Installs a minimal X11
  desktop from Fedora (TigerVNC's `Xvnc` on `:1` at 1920x1080x24 with VNC on
  `127.0.0.1:5901`, XFCE, Mesa software OpenGL/Vulkan, AT-SPI, fonts) and
  runs `keel-gui-display.service`, `keel-gui-session.service`, and
  `keel-gui-cua.service` as user services, with `keel-gui-env` for agent
  shells and XFCE's PolicyKit autostart disabled (D-087, D-088). On x86_64
  or aarch64 Linux it installs the pinned, SHA-256-verified `cua-driver`
  with telemetry off (D-089), and adds RPM Fusion's "free" repository (key
  pinned by fingerprint, release package signature-checked) to swap
  `ffmpeg-free` for RPM Fusion's `ffmpeg` with `libx264` (D-093). See
  [Watch a desktop with `keel view`](#watch-a-desktop-with-keel-view) and
  [Drive the desktop with CUA Driver](#drive-the-desktop-with-cua-driver).
- **`playwright`:** Opt-in (`playwright: true`, default `false`, independent
  of `gui`). Installs the Fedora runtime libraries Playwright's bundled
  Chromium, Firefox, and WebKit builds load (D-090), derived from what those
  builds actually need on Fedora — not from `install-deps`, which doesn't
  support Fedora. Keel installs no Node, no Playwright, and no browsers:
  each project runs `npx playwright install` itself, which downloads the
  browser builds its own `@playwright/test` version expects into
  `~/.cache/ms-playwright`, and prints an unsupported-host warning on Fedora
  that is safe to ignore. Tests run headless by default. Known gap: the
  WebKit build Playwright 1.66 downloads on unsupported hosts needs four
  sonames Fedora 45 doesn't ship (listed in the role's `vars/main.yaml`), so
  WebKit fails at test time there while Chromium and Firefox pass.
- **`agentfiles`:** Clones `agentfiles` (`main`) only if absent, links
  instructions and skills via `link.py` for enabled providers (plus `--capstan`
  when enabled), and writes `~/.config/agent-config/node.md` once
  (`force: false`). When `keel.yaml` sets `capstan_backends`, it also writes
  `~/.config/capstan/backends.yaml` from it (`~/.config/capstan` at `0700`,
  the file at `0644`), leaving any existing file alone when it doesn't
  (D-080). On the fleet's `primary` node when both `capstan` and `paseo` are
  enabled and `paseo.service` is active, it builds Capstan's tools if absent
  and runs `capstan-host-add --self --yes` once to write
  `~/.config/capstan/self.yaml` (preserving any existing file; tagged `paseo`
  so the post-Tailscale-join pass picks it up right after Paseo starts). When
  `agentfiles_pull_timer: true`, it installs
  the hourly `keel-agentfiles-sync.timer` (D-057). Its wrapper uses a
  non-blocking `flock` on `~/.local/state/keel/agentfiles-sync.lock` to
  serialize overlapping timer runs (`capstan-sync` does not take that lock, so
  manual `capstan-sync --pull --all-hosts` runs are not serialized against the
  timer).

Fleets scaffolded before `keel-base` need this line in the node object in
`outputs.tf` so AWS Nitro volume matching has the ID:

```hcl
data_volume_id = module.node_1.data_volume_id
```

A fresh node needs one `keel configure`, run from a terminal. Because Tailscale
isn't logged in yet during the first playbook pass, the `paseo` role skips
cleanly. After the playbook finishes, Keel checks the node's Tailscale state
over SSH and, when it isn't `Running`, runs `tailscale up --hostname <node>`
attached to the terminal for the browser login. It then polls the workstation's
`tailscale status --json`, verifies root SSH over the node's Tailscale IP,
runs one more pass limited to the nodes that just joined, with `--tags paseo`,
`--tags hindsight`, or `--tags paseo,hindsight` depending on what they enable
(D-086; when the Hindsight primary itself just joined, every Hindsight target
reruns `hindsight`), and prints:

```text
keel: verified SSH to personal-1 over Tailscale (100.x.y.z)
keel: close bootstrap port 22 when ready:
  keel plan && keel apply
```

`KEEL_TAILSCALE_JOIN_TIMEOUT` (default `30` seconds) and
`KEEL_TAILSCALE_JOIN_INTERVAL` (default `2` seconds) control that polling. Run
`keel plan && keel apply` after configure finishes to remove the bootstrap port
22 rule. Later configure runs reach the node over Tailscale, run the playbook
once, skip the login, and omit the reminder when every target node is reached
over Tailscale and already `Running`.

Arguments after `--` pass straight to `ansible-playbook`. `--check` or `-C`
(including a bundle like `-CD`), `--syntax-check`, `--list-hosts`,
`--list-tasks`, and `--list-tags` stop after the playbook, so a dry run never
joins Tailscale, opens SSH checks, or asks the Git questions. `--bootstrap`
forces `public_ip` for this run instead of resolving the node over Tailscale.

### Verify the node

`keel verify [--fleet <dir>] [--bootstrap] [node]` unlocks state once, unsets
`TF_ENCRYPTION` and `BWS_ACCESS_TOKEN`, merges optional `keel.yaml` via
`fleet_config.py`, resolves each node over Tailscale (or `--bootstrap`), and
runs read-only SSH probes (`keys/root/*.pub` for root checks, `keys/agent/*.pub`
for execution-user checks) for every enabled component (D-058):

- Btrfs mounts and ownership, `dnf5-automatic.timer` (`reboot = never`),
  `nix-daemon` (flakes enabled, execution user untrusted), pending reboot
  status (`[note] reboot required: yes/no`, never failing verify per D-011),
  and each login's `authorized_keys` holding exactly the fleet's keys
  (D-066).
- `keel-node-tools`, `vim`, rootless `podman` + `podman-compose`, `kache` + Cargo
  config, `git`/`gh`/identity/credential helper/SSH signing (`0600` key),
  GNOME Keyring (`gnome-keyring-daemon`, `secret-tool`,
  `keel-keyring-unlock`, D-Bus systemd override, `default.target.wants` link,
  and active socket/service),
  enabled agent CLIs (`claude`, `codex`, `agy` with auto-update disabled),
  Maple Agent's version and user service on x86_64 (with a `[note]` when the
  feed has a newer version and a `[note]` when an upgrade is staged and
  waiting for a restart), Paseo's version, user
  service, `daemon.listen` against the node's Tailscale IPv4, enabled provider
  commands, and relay state (`[note] paseo relay: on/off`), opt-in Anytype's
  version, user service, and `127.0.0.1:31012` TCP listener, the opt-in
  desktop's three services, display `:1` at 1920x1080, a CPU (lavapipe) Vulkan
  device, and the AT-SPI registry on the session bus (checked inside
  `keel-gui-env`), the pinned `cua-driver`'s version, and a screenshot of
  `:1` through it (checked into a temp file that is deleted afterward), RPM
  Fusion's `ffmpeg` carrying the `libx264` encoder `cua-driver`'s recording
  needs, opt-in Playwright's browser runtime packages (`rpm -q` over the role's
  list, one line naming anything missing),
  `~/.config/capstan/backends.yaml` listing the same repositories as
  `capstan_backends` when it's set, `~/.config/capstan/self.yaml` on the
  primary host when `capstan` and `paseo` are enabled, and the `agentfiles`
  checkout, instruction links, `node.md`, and `keel-agentfiles-sync.timer`.

For nodes using the S3 cache, `keel verify` checks `[cache.remote]` and runs
`kache doctor --json` as the execution user. It requires `Remote` to match
`s3://<bucket>/<prefix>` and `Remote access` to pass. Kache gets short-lived
credentials from the EC2 instance profile over IMDSv2. The probe checks S3
reachability with a read. If the fleet has no `kache_bucket` output (or its
value is null), or the node sets `kache_remote: false`, verify checks for
`local_only = true` with no `[cache.remote]` and skips `kache doctor`.

`keel verify` exits `0` when all provisioned checks pass and non-zero if any
provisioned check or SSH connection fails. It ends each node with a manual
checklist (Tailscale status, `gh auth status`, `~/.ssh/id_ed25519_signing.pub`
when signing is enabled, whether the GNOME login keyring is unlocked, login
status/commands for enabled `claude`,
`codex`, `agy`, and Maple Agent, whether the Paseo password is set, and whether
`~/.config/capstan/anytype.yaml` exists when Anytype is enabled)
without failing on pending logins and without ever printing private keys,
tokens, password hashes, or auth-store contents.

### Sign in to Antigravity for Paseo

SSH to the node as the execution user. If the login keyring is locked or
uninitialized, run `keel-keyring-unlock` first. Then run:

```bash
env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY agy login
```

Append `--no-browser` to open the sign-in URL on another machine. Run
`keel verify` again to check the keyring sign-in. When `paseo: false`,
Keel checks the SSH token file instead and prompts for `agy login`.

### Fleet Hindsight

Hindsight gives every node in a fleet one shared long-term memory: a
self-hosted server on the primary, and the `hindsight-coding-agents` hooks in
each node's Claude Code, Codex, and Antigravity CLI pointing at it over
Tailscale (D-114). It's off by default. To turn it on:

1. Add your Maple API key to the fleet's Bitwarden Secrets Manager project as
   `hindsight_llm_api_key` (the same project that holds
   `tofu_state_passphrase`). With `hindsight_maple_proxy: false` and your own
   `hindsight_llm_base_url`, use that endpoint's key instead.
2. Set `hindsight: true` under `defaults` (or on the primary and the workers
   you want) in `keel.yaml`. The primary needs `podman: true` and, with the
   default `hindsight_maple_proxy: true`, `maple: true` (x86_64 Linux).
3. Run `keel configure`. The YubiKey touch that unlocks state also reads
   `hindsight_llm_api_key`; Keel hands it to `ansible-playbook` only in its
   environment, never in `inventory.json`, arguments, or SSH (D-116). Runs
   that don't configure a Hindsight primary (a worker alone, `hindsight:
   false`, or `--syntax-check`/`--list-*`) don't need the key.

On the primary, `hindsight_server` generates a Postgres password and a fleet
API token once under `~/.local/state/keel/hindsight/` (`0600`, never
overwritten), renders `db.env` and `server.env` there, and runs two rootless
Podman Quadlet containers from six files in `~/.config/containers/systemd/`
plus, by default, a host-side Maple Proxy user service (D-115):

- `keel-hindsight-db` (`pgvector/pgvector:pg18`), attached only to
  `keel-hindsight.network`, which is `Internal=true`: Postgres has no route
  out and no published port.
- `keel-hindsight-maple-proxy.service` (`hindsight_maple_proxy: true`, the
  default), a systemd user unit running `~/.local/bin/maple-agent proxy` on
  host loopback (`127.0.0.1:8889`) with no fallback API key and no CORS. It
  needs no display, login, or unlocked store, and forwards the caller's
  `Authorization` header to `https://enclave.trymaple.ai`. A Podman drop-in at
  `~/.config/containers/containers.conf.d/50-keel-hindsight.conf` configures
  `pasta` with `--map-gw` and `--map-host-loopback 169.254.1.3` so the API
  container reaches the loopback proxy through
  `AddHost=keel-hindsight-maple-proxy:169.254.1.3` without exposing the proxy
  on Tailscale or the LAN.
- `keel-hindsight` (the API-only `hindsight-api` image), on
  `keel-hindsight-egress.network` (for `PublishPort`, model downloads, custom
  LLM endpoints, and reaching `169.254.1.3` through `pasta`) and
  `keel-hindsight.network`, published only on `<primary Tailscale IPv4>:8888`
  and requiring the fleet API token. Its data lives in the
  `keel-hindsight-pgdata` and `keel-hindsight-cache` volumes on `@containers`.

Existing primaries that ran the older standalone `maple-proxy` container are
migrated automatically on the next `keel configure`: the old Quadlet and
`ghcr.io/mapleprivacylabs/maple-proxy` image are stopped and removed before the
host unit starts.

On every Hindsight node, `hindsight_client` installs the pinned
`@vectorize-io/hindsight-coding-agents`, links Keel's Node 22 to
`~/.local/bin/node`, wires the enabled harnesses, and merges `serverMode`,
`apiUrl`, `apiToken` (read from the primary in Ansible memory), and
`autoUpdate: false` into `~/.hindsight/coding-agent.json` (`0600`), leaving
your other keys alone (D-117).

`keel configure <worker>` still runs Ansible once: Keel adds the primary to
the inventory outside `keel_targets`, so the client play can read its
Tailscale IPv4 and token without configuring it. The primary must be online
and already configured for Hindsight. Like Paseo, Hindsight waits for
Tailscale on a fresh node and finishes in `keel configure`'s post-join pass.

`keel verify` checks, on the primary, that the services are active, the four
state files are `0600`, `<primary Tailscale IPv4>:8888/health` answers `200`,
and (with `hindsight_maple_proxy: true`) `http://127.0.0.1:8889/health` answers
`200`; and on every Hindsight node, that `node` loads `node:sqlite`, the pinned
client version is installed and linked, `coding-agent.json` is `0600` and
points at the primary, each enabled harness is wired, and an authenticated
`GET /v1/default/banks` answers `200`. The token is read inside Python on the
node and never printed or passed on a command line.

**Rotating the API token:** delete `~/.local/state/keel/hindsight/api-token`
on the primary, then run `keel configure` for the whole fleet. The primary
generates a new token and restarts the API, and every client picks it up.
**Rotating the LLM key:** replace `hindsight_llm_api_key` in Bitwarden and run
`keel configure <primary>`.

#### Upgrading Hindsight

The Postgres and Hindsight API images are pinned by tag and digest in
`keel/ansible/roles/hindsight_server/vars/main.yaml`. To bump one, set the new
tag and its multi-arch index digest (`podman manifest inspect` or the
registry's page), then run `keel configure <primary>`; the role restarts only
the containers whose unit changed. Maple Proxy comes from the installed
`maple-agent` binary and upgrades with Maple Agent (see
[Upgrade components](#upgrade-components)): `keel-hindsight-maple-proxy.service`
orders `After=maple-agent.service` so a reboot activates the staged bundle
first, and after a manual `systemctl --user restart maple-agent.service`,
restart `keel-hindsight-maple-proxy.service` too to pick up the new binary.

The client is pinned in `keel/ansible/roles/hindsight_client/files/hindsight/`
the same way as Paseo, and `keel verify` reads its version from there. With
the flake's npm (`nix shell .#keel-node`):

1. Set the exact new version of `@vectorize-io/hindsight-coding-agents` in
   `package.json` and regenerate the lockfile there with
   `npm install --package-lock-only --ignore-scripts`.
2. Run `npm ci --ignore-scripts` and `npm audit signatures` from the new
   lockfile in a scratch directory outside the repository, and record both in
   the commit.
3. Run `python3 -m unittest tests.test_keel_role_hindsight_client`, then
   `keel configure` for every Hindsight node. Changing the lockfile reruns
   `hindsight-coding-agents install` for the enabled harnesses.

### Anytype bot setup

Keel installs and runs the `anytype` CLI and its user service but never logs
it in; on a fresh node `keel verify` reports `[todo]` until the bot account
exists (D-092). Do this once per node, as the node's execution user over SSH:

```bash
anytype auth create <node>-bot        # prints the account key once; store it in Bitwarden
anytype auth status
anytype space join "<invite link from the Anytype app's share settings>"
anytype space list                    # the Space appears, after approval if the invite needs it
anytype auth apikey create <node> --space "<Space>" --read-only   # --read-write only for a Hamster node
mkdir -p ~/.config/capstan && chmod 700 ~/.config/capstan
read -rsp 'Anytype API key: ' KEY; echo
umask 077
cat > ~/.config/capstan/anytype.yaml <<YAML
url: http://127.0.0.1:31012
api_version: "2025-11-08"
spaces:
  <Space>:
    api_key: "$KEY"
YAML
unset KEY
```

- `anytype auth create` prints the account key exactly once. Store it in
  Bitwarden before moving on. Don't pass `--listen-address`: the CLI
  remembers it, and Keel expects the default `127.0.0.1:31012`.
- The invite link comes from the Anytype app's share settings for the Space
  (`anytype://invite/?cid=<cid>&key=<key>`). If the invite needs approval,
  `anytype space list` shows the Space only after it is approved.
- `--read-only` is enough for a worker node; only a shared PM/worker node
  (a Hamster node) gets `--read-write`.
- `api_version` is the version Capstan speaks; `capstan/README.md` documents
  the same value. Change both together if it ever moves.
- `read -s` keeps the key out of shell history; `umask 077` and the `chmod 700`
  keep it unreadable by anyone but the node's user.
- If `keel verify` still reports the port closed after this, restart the
  user service with `systemctl --user restart anytype.service`.

Capstan reads `anytype.yaml` to talk to the Space over the local HTTP API;
see [capstan/README.md](../capstan/README.md#ticket-backends) for what it does
with it.

### Upgrade components

Maple Agent follows its signed feed. `keel configure --upgrade maple [node]`
checks the feed exactly like a first install — pinned-key signature, trusted
comment, manifest identity, and the bundle's signed size and SHA-256 — and,
when the feed is newer than the installed version, builds the new
`maple-agent.app` under `~/.local/share/keel/maple-staged/` without stopping
the running host, so running tasks keep going. The staged version is applied
on the next start of `maple-agent.service` (a reboot, or a restart you choose
to do) by the unit's `ExecStartPre`, which never installs an older version
and keeps one previous app at `~/.local/maple-agent.app.previous` for a
manual rollback (D-081). An equal or older feed prints `UNCHANGED` and stages
nothing. Target one node with the node argument and several with an Ansible
limit:

```bash
keel configure --upgrade maple personal-1
keel configure --upgrade maple -- --limit personal-1,personal-2
```

`keel verify` shows where each node stands: a `[note]` when the feed has a
newer version and a `[note]` when an upgrade is staged and waiting for a
restart. `--upgrade` accepts only `maple` for now.

Everything else upgrades through its pins: Claude Code and Codex through
the shared `nixpkgs` input (`nix flake update nixpkgs`), Ansible by updating
the `nixpkgs-ansible` input in `flake.nix` and running
`nix flake update nixpkgs-ansible` (then checking fact
gathering on the default Fedora release and rebuilding `keel-tools`), Paseo by
bumping the npm pin (below), agy and Anytype by
bumping their pinned versions and digests in the role defaults, and CUA
Driver by updating the signed release pin in the `gui` role's vars. After a pin
bump, run `keel configure` for every node, one node, or several with
`-- --limit`, and the roles rebuild and relink (D-081). A Paseo pin bump
installs the new version and switches to it with a restart once no agent is
running. On a busy node it prints

```
Paseo 0.23.0 is installed but not switched: 2 agents are running on personal-1. Rerun `keel configure` when no agents are running to switch.
```

and the rerun only switches. A `keel-node` bump through `flake.lock` and a
lockfile refresh without a version change follow the same rule for the
restart; when busy, restart `paseo.service` yourself once the agents are done.

#### Upgrading Kache from 2.5.0 to 2.6.1

Keel overrides Kache's version and hashes in `flake.nix` using the existing
Nixpkgs pin. You can upgrade directly with Keel's existing Cargo and Kache
configs.

Keel disables `auto_clean_outdated_units` so a lockfile change won't delete
build outputs. It enables `seed_new_targets` so Cargo can reuse compatible
registry and Git dependencies in a fresh debug target. Keep a separate target
directory per worktree. Keel leaves incremental seeding off and keeps file
timestamps in build-script cache keys until projects that embed Git metadata
have verified their scripts track every input.

Before rollout, check whether any Rust builds read secrets with `env!` or
`option_env!` while using a shared cache. Older entries can contain those
values in compiler dependency files. Rotate any exposed secrets. The
[2.6.0 fix](https://github.com/kunobi-ninja/kache/releases/tag/v2.6.0)
leaves existing entries intact, and compiled binaries can still embed secrets.

Run `keel configure` and then `keel verify` on the affected nodes. The runtime
role stops the old daemon when the binary changes. The next build starts it
again. Expect a slower first build as workspace crates, path dependencies,
build scripts, integration tests, and benchmarks rebuild.

If a build script may have cached incorrect C or C++ objects (for example,
after a header symlink or an absolute path in a compiler define changed),
[2.6.1 can still restore that script's output](https://github.com/kunobi-ninja/kache/releases/tag/v2.6.1).
Only in that case, run `cargo clean` in the affected project and
`kache clean --cache` once on each affected node before rebuilding. The
latter empties the main local store for **all projects** using it. If you
also shared build-script runs remotely, remove the affected runs there
separately. Keel doesn't enable that sharing by default.

#### Upgrading Paseo

Keel pins Paseo in `keel/ansible/roles/paseo/files/paseo/`. Capstan pins
the matching client in `capstan/paseo/`. Both override dependencies that
Paseo 0.23.0 pins to versions with known vulnerabilities. The overrides
apply only to this release. On the next bump, remove them and rerun
`npm audit` in Keel's pin directory and `pnpm audit` in Capstan's client
directory after regenerating the locks. Keep only fixes still needed.

Use the flake's npm (`nix shell .#keel-node`) to update Keel.

1. Set the exact new version of `@getpaseo/cli` in Keel's `package.json` and
   regenerate the lockfile in that directory:

   ```bash
   cd keel/ansible/roles/paseo/files/paseo
   npm install --package-lock-only --ignore-scripts
   ```

2. Verify the release: run `npm ci --ignore-scripts` from the new lockfile in
   a scratch directory outside the repository, then `npm audit signatures`
   there, and check the CLI's SLSA provenance from `getpaseo/paseo` with
   `npm view @getpaseo/cli@<version> dist.attestations`. Record both commands
   and their output in the commit that bumps the pin.
3. Run `python3 -m unittest tests.test_keel_role_paseo`. Its reviewed list of
   packages with install scripts (`esbuild`, `node-pty`, `msgpackr-extract`)
   fails when the new lockfile adds one. Check that the newcomer works
   without its script, then add it with a comment saying why; one that truly
   needs its script means revisiting D-105.
4. Update the version mentioned in this README and run `keel configure` for
   the nodes.

### Connect with `keel ssh`

`keel ssh` needs a YubiKey touch to read the node's address from encrypted
state before it connects. It uses the local `tailscale status --json` when
Tailscale is `Running` and exactly one online peer's `HostName` matches the
node name, preferring the peer's Tailscale IPv4 address. Multiple online
matches fail; no match, no `tailscale` binary, or a backend that isn't running
falls back to `public_ip` with a note.

```bash
keel ssh personal-1                  # agent user over Tailscale
keel ssh personal-1 --user root      # root over Tailscale
keel ssh personal-1 --bootstrap      # force public_ip; fails once port 22 is closed
keel ssh personal-1 -- sudo -n true  # fails: no sudo
keel ssh personal-1 -- lsblk         # shows the data volume
```

### Watch a desktop with `keel view`

`keel view <node>` shows a `gui: true` node's desktop live, as the agents on it
see it. It resolves the node the way `keel ssh` does, forwards a free local
port to the node's `127.0.0.1:5901` over SSH as the execution user, opens
TigerVNC's `vncviewer` (from `keel-tools`, Linux only) through it, and closes
the tunnel when the viewer exits or on Ctrl-C. A node without `gui: true` is
refused before anything connects.

```bash
keel view personal-1
keel view personal-1 --bootstrap     # force public_ip
```

### Drive the desktop with CUA Driver

On a `gui: true` node, agents drive the shared desktop with the pinned
`cua-driver` CLI in `~/.local/bin`. Its daemon (`cua-driver serve`) runs as
`keel-gui-cua.service`; every `cua-driver call` goes through it, so the unit
must be active (`keel verify` checks that it is).

```bash
eval "$(keel-gui-env)"                       # DISPLAY=:1, the session bus, telemetry off
xfce4-terminal &                              # the app opens on the shared desktop
cua-driver call list_windows                 # find its window (pid and window_id)
cua-driver call get_window_state '{"pid":<pid>,"window_id":<id>,"session":"demo"}' \
  --screenshot-out-file shot.png            # look at it
cua-driver call click '{"pid":<pid>,"x":100,"y":200,"session":"demo","delivery_mode":"foreground"}'
cua-driver call type_text '{"pid":<pid>,"text":"hello","session":"demo","delivery_mode":"foreground"}'
cua-driver call press_key '{"pid":<pid>,"key":"return","session":"demo","delivery_mode":"foreground"}'
cua-driver call get_desktop_state --screenshot-out-file desktop.png '{}'
```

Input needs `"delivery_mode":"foreground"` for `click`, `type_text`, and
`press_key` alike. On the Xvnc desktop the background modes do not work:
some applications ignore background clicks, and background typing is
refused because Xtigervnc cannot hot-add a uinput device — cua's platform
matrix notes that background input on X11 depends on the toolkit. Key
names are lowercase (`"return"`, not `"Return"`).

One-shot `cua-driver call`s that act on a window must pass the same
`"session"` label as the `get_window_state` whose coordinates they use —
without it the driver answers `screenshot_context_missing`, because it
cannot tell which window state the coordinates came from.

#### Record a session

`cua-driver` records what happens on the desktop and renders it as a video.
The `--video` flag is what makes that work: `recording start` without it
writes only the action log, and `recording render` then fails. Rendering
needs the `libx264` encoder, which the role's RPM Fusion `ffmpeg` provides
(D-093) and `keel verify` checks.

```bash
eval "$(keel-gui-env)"
cua-driver recording start ~/recordings/demo --video
# ... drive the app with `cua-driver call`, as above ...
cua-driver recording stop
cua-driver recording render ~/recordings/demo ~/recordings/demo.mp4
```

Everything lands on the node, in the directory passed to `recording start`:
the session metadata always, and with `--video` the captured video as
`recording.mp4` when the recording stops. `recording render` writes its
own MP4 at the path it is given. Copy either off the node over SSH:

```bash
keel ssh <node> -- cat /home/<exec-user>/recordings/demo.mp4 > demo.mp4
```

`cua-driver list-tools` and `cua-driver describe <tool>` document every tool;
the upstream docs cover [the whole CLI and its MCP
tools](https://cua.ai/docs/cua-driver/reference/cli).

Telemetry is off through the driver's own switches, not by blocking network:
the `gui` role persists `cua-driver telemetry disable` for the execution user
(`"telemetry_enabled": false` in `~/.cua-driver/config.json`), and
`CUA_DRIVER_RS_TELEMETRY_ENABLED=false` — the driver's documented per-process
override — is set in `keel-gui-env` and in `keel-gui-cua.service`. See
[Telemetry and privacy in the Cua Driver
docs](https://cua.ai/docs/cua-driver/guides/operate#telemetry).

Keel pins the release by version and per-architecture SHA-256 in
`keel/ansible/roles/gui/vars/main.yaml`, the same model as Anytype's CLI
(D-089). Whoever bumps the pin verifies the release's `checksums.txt` digest
and its keyless Sigstore signature with `cosign verify-blob` (the certificate
identity and OIDC issuer are recorded in the vars comment). Keel never runs
upstream's `install.sh` — it edits `.bashrc`, registers MCP servers in Claude
and Codex configs, and turns telemetry on — and it never registers CUA as an
MCP server in any agent config; a project that wants that wires it itself.

### Tear down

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

### Add a Kache bucket to an existing AWS fleet

In `main.tf`, add the bucket module and replace `<commit>` with a pushed
agentfiles commit that includes `aws-kache-bucket`:

```hcl
module "kache_bucket" {
  source = "git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/aws-kache-bucket?ref=<commit>"

  name = var.fleet_name
}
```

Update the `?ref=` on each existing `aws-node` module block in `main.tf` to
a pushed commit that includes `enable_kache_profile`, then add these arguments:

```hcl
kache_bucket_arn     = module.kache_bucket.bucket_arn
enable_kache_profile = true
```

The explicit `true` lets OpenTofu plan the instance profile while the bucket
ARN is still unknown. The ARN becomes available once the bucket exists.

Add this block to `outputs.tf` so `keel configure` and `keel verify` can find
the bucket:

```hcl
output "kache_bucket" {
  description = "Fleet Kache S3 bucket coordinates read by keel configure and keel verify."
  value = {
    name   = module.kache_bucket.bucket_name
    arn    = module.kache_bucket.bucket_arn
    region = module.kache_bucket.bucket_region
  }
}
```

Run `keel init` to install the modules, then `keel plan`. AWS attaches
`iam_instance_profile` in place without replacing the EC2 instance. Confirm
the plan shows an in-place update for each existing node before running
`keel apply`, `keel configure`, and `keel verify`.
See the [AWS guide to attaching an instance profile](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/attach-iam-role.html).

### Restricted AWS accounts

Some accounts only allow IAM roles under a fixed path with a permissions
boundary, or forbid bucket policies. Pass these on each `aws-node` block and
on `module "kache_bucket"` as needed:

```hcl
module "node_1" {
  # ...
  iam_path                 = "/sandbox/<you>/"
  iam_permissions_boundary = "arn:aws:iam::<account>:policy/<boundary>"
}

module "kache_bucket" {
  # ...
  require_tls_policy = false
}
```

`iam_path` (default `"/"`) applies to the Kache role and instance profile, and
`iam_permissions_boundary` (default `null`) to the role. `require_tls_policy`
(default `true`) controls the bucket policy that refuses non-TLS requests.
Turn it off only where `s3:PutBucketPolicy` is denied; the bucket stays
private behind its public access block either way. The bucket name follows
the fleet name (`<fleet>-kache-…`), so an account that only allows a bucket
prefix such as `maple-kache-*` needs that fleet name.

## Fleet files, keys, and state

- **Keys (`keys/root/` and `keys/agent/`):** Each folder holds `<name>.pub`
  files (lowercase letters, digits, and `-`), read in sorted order for `root`
  and `agent` logins respectively. `keel ssh` passes `-o IdentitiesOnly=yes` and
  `-i` for every `.pub` in the matching folder so an SSH agent offers only the
  fleet's keys. To add a teammate, drop their `.pub` into `keys/root/`,
  `keys/agent/`, or both, then run `keel configure`: the `base` role rewrites
  both `authorized_keys` files to exactly the fleet's keys, with no rebuild
  (D-066). `keel verify` checks each node's `authorized_keys` against `keys/`.
- **Pinned module sources:** `main.tf` points each module at
  `git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/<module>?ref=<commit>`,
  defaulting to your `agentfiles` checkout's `HEAD`; `keel init --ref <ref>`
  pins a different commit. That commit must already be on a
  remote-tracking branch so OpenTofu can fetch it. Each module line carries its
  own `?ref=`, so `aws-network`, `aws-kache-bucket`, and `aws-node` can move
  independently. The fleet's `kache_bucket` output holds the generated bucket
  `name`, `arn`, and `region`.
- **`aws-node` Kache access (`kache_bucket_arn` and `enable_kache_profile`):**
  `kache_bucket_arn` scopes the node's IAM permissions to the cache bucket.
  `enable_kache_profile` controls whether `aws-node` creates the IAM role,
  policy, and instance profile. It defaults to `null`, which creates them
  when `kache_bucket_arn` is set. New fleet templates set
  `enable_kache_profile = true` and pass the bucket ARN. Setting the flag to
  `true` requires a non-null ARN. `iam_path` and `iam_permissions_boundary`
  place the role and profile where a restricted account allows them (see
  [Restricted AWS accounts](#restricted-aws-accounts)).
- **`aws-node` image selection (`fedora_release` and `ami_id`):** `aws-node`
  accepts `fedora_release` (number, default `45`) and matches only stable
  `Fedora-Cloud-Base-AmazonEC2.<arch>-<release>-<date>.<n>` images, failing the
  plan on any other name (such as ELN, Rawhide, or Beta). The release is pinned
  because Fedora must run on a Python version Keel's pinned `ansible-core`
  supports; `ami_id` still overrides the lookup when set. Existing fleets pick
  up the pinned lookup and cloud-init `python3-libdnf5` install by moving their
  `aws-node` `?ref=` (existing instances ignore AMI and user-data changes per
  D-065; new nodes get them).
- **State and gitignore:** Commit the `.tf` files, `terraform.tfvars`, optional
  `keel.yaml`, `keys/`, `.gitignore`, `.terraform.lock.hcl`, and encrypted
  `terraform.tfstate` to your private fleet repository. When scaffolding a fleet,
  `keel init` adds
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
  For `plan`, `apply`, `configure`, `verify`, `destroy`, `output`, and `ssh`,
  Keel requires onboarding
  and asks you to touch the YubiKey to unlock the token. It fetches the
  passphrase from Bitwarden at run time to configure OpenTofu state and plan
  encryption.

`keel --help` lists every subcommand and option.

## Post-merge live trial

`keel-base` passed its live AWS trial on 2026-12-14, `keel-tooling` on
2026-12-15, and `keel-polish` on 2026-12-16, each against a fresh Fedora AWS
fleet. The steps below are the `keel-tooling` trial; rerun them after changes
to the roles.

1. Build updated `keel-tools` and confirm `keel version` prints all seven
   tools (including `ansible-playbook` and `python3`):

   ```bash
   nix build .#keel-tools --out-link ~/.local/state/keel/tools
   keel version
   ```

2. Create a trial fleet with `keel init`, accepting the Git name, email, and
   signing prompts with signing on, enable all core tools in `keel.yaml`, then run
   `keel plan --bootstrap-ssh` and `keel apply`.
3. Run `keel configure -- --check --diff` over bootstrap SSH and confirm **0
   failed tasks** on the fresh node.
4. Run one `keel configure` over bootstrap SSH and confirm all eleven roles
   (`base`, `tailscale`, `nix`, `runtime`, `git`, `claude`, `codex`, `agy`,
   `maple`, `paseo`, `agentfiles`) succeed: `paseo` skips cleanly before
   Tailscale login, interactive Tailscale login and SSH verification succeed,
   the automatic `--tags paseo` second pass configures Paseo, and the port-22
   reminder prints.
5. Run `keel plan && keel apply` to close bootstrap port 22.
6. Log in and pair Maple Agent, then re-run `keel configure` over Tailscale.
   Once `maple-agent.service` is active, confirm **0 changed tasks** on a rerun.
7. Run `keel verify` and confirm exit `0`, `[ok]` on every provisioned check,
   `[note] reboot required: ...`, and the manual checklist (including `gh` PAT
   instructions, the SSH signing `.pub` key, and provider login commands).
8. Toggle one role off in `keel.yaml` (for example `agy: false`), re-run
   `keel verify`, and confirm it skips the disabled check without touching
   OpenTofu.
9. Run `keel destroy --yes` and remove the node from the Tailscale admin
   console.

### Fleet Hindsight trial (`keel-primary-hindsight`)

Run on a disposable two-node AWS fleet after the feature merges (D-118):

1. Add `hindsight_llm_api_key` to the fleet's Bitwarden project, set
   `hindsight: true` under `defaults`, and run `keel configure` on the fresh
   fleet. Confirm the post-join pass runs with `--tags paseo,hindsight`, one
   YubiKey touch covers the run, and the key appears nowhere in the output
   (also with `DEBUG=1`).
2. On the primary, check `systemctl --user status keel-hindsight-db
   keel-hindsight-maple-proxy keel-hindsight`, that `ss -ltn` shows `:8888`
   only on the Tailscale IPv4 and `:8889` only on `127.0.0.1`, and that
   `podman network inspect keel-hindsight` reports `internal: true`.
3. Run `keel verify` and confirm every `hindsight server` and `hindsight
   client` line is `[ok]` on both nodes.
4. Start a Claude Code or Codex session on the worker, do a little work, end
   it, and confirm the memory shows up from the primary's session (retain and
   recall through Maple Proxy to `deepseek-v4-1-flash-1214`). Note the latency.
5. Watch `free -m` on the primary during a retain; record whether a
   `t3.medium` has the headroom for Postgres, the API's local models, and an
   agent.
6. Run `keel configure personal-2` alone and confirm one `ansible-playbook`
   run that doesn't touch the primary. Rotate the API token as described
   above and confirm `keel verify` passes on both nodes afterward.
7. Run `keel configure` again and confirm **0 changed tasks**, then
   `keel destroy --yes`.

### Fleet Kache S3 trial (`keel-kache-s3`)

1. Use the merged agentfiles checkout to [create a disposable AWS fleet](#stand-up-a-node)
   or [upgrade an existing trial fleet](#add-a-kache-bucket-to-an-existing-aws-fleet).
   Use two nodes with matching Rust toolchains, architecture, and cache prefix.
   To add a second node to a new fleet, copy `module "node_1"` in `main.tf`
   as `module "node_2"` with `name = "${var.fleet_name}-2"`, and add its
   entry to `nodes` in `outputs.tf` before planning the nodes.
2. Keep `kache` and `kache_remote` enabled on both nodes. Run `keel configure`
   and `keel verify`. Leave static AWS credentials unset on the nodes so the
   `kache doctor --json` probe exercises IMDSv2. Confirm verify exits `0` and
   the Kache check shows the expected `s3://<bucket>/<prefix>` on both nodes.
   Record the `name` from `keel output -- -json kache_bucket`.
3. Run `cargo build` on the first node and confirm the bucket contains cache
   objects under the prefix. Build the same revision with the same flags and
   checkout path on the second node, starting with an empty target directory
   and a cold local Kache cache. Run `kache stats --last-build --root "$PWD"`
   there and confirm the build recorded remote hits.
4. With artifacts still in the bucket, run `keel destroy --yes` and confirm
   the bucket has been removed in the AWS console. The bucket module defaults
   `force_destroy` to `true`, so OpenTofu removes the objects during teardown.
