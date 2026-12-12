# Keel decisions

Significant accepted choices for [Keel](design.md). Proposals stay in the
design's open questions until accepted.

## D-001 — Name it Keel

Accepted: 2026-12-04

**Choice:** Node creation and setup tooling lives under one prefix, `keel`, in
agentfiles.

**Why:** The node skills and scripts were spread across unrelated names. One
prefix makes them findable, the way `capstan` did for the build harness.

**Tradeoff:** None worth recording.

## D-002 — Scripts I run, with no agent in the loop

Accepted: 2026-12-05

**Choice:** Keel is a set of scripts run from my own terminal. It validates its
input and does the work itself. The agent-driven node skills are removed once
Keel replaces them.

**Why:** Setup needs secrets, and no secret goes into a prompt. A script also
does the same thing on every run, which the prose skills couldn't promise.

**Tradeoff:** I write node files by hand and read validation errors instead of
being interviewed.

## D-003 — One private fleet repository, a directory per fleet

Accepted: 2026-12-05

**Choice:** Node definitions for every fleet live in one private repository,
with a directory per fleet. Tooling stays in agentfiles.

**Why:** One place to look, and personal and work share a workflow without
sharing infrastructure. Keel takes a fleet directory, so splitting later costs
nothing.

**Tradeoff:** A machine with the repository checked out can read another
fleet's node files and encrypted state. It can't act on them without that
fleet's token.

## D-004 — Local OpenTofu state, encrypted and committed

Accepted: 2026-12-05

**Choice:** Each fleet is one OpenTofu root with a local state file, encrypted
with OpenTofu's state and plan encryption and committed to the fleet repository.
The passphrase comes from Bitwarden at run time.

**Why:** Keel can't assume an S3 bucket or any AWS account exists. Committing
the state means a lost workstation doesn't orphan the infrastructure.

**Tradeoff:** No locking, which is fine for one operator. This departs from my
usual shared-bucket default.

## D-005 — OpenTofu creates, Ansible configures

Accepted: 2026-12-04

**Choice:** OpenTofu creates Proxmox and EC2 nodes. Ansible installs and
configures everything on them, one role per tool. Existing machines such as the
Mac mini are adopted: they skip OpenTofu and go straight to Ansible.

**Why:** Both tools are built for their half. Ansible gives idempotent reruns,
per-OS handling, and per-tool selection that Bash would need written by hand.

**Tradeoff:** Two more tools to pin and maintain.

## D-006 — A YubiKey-encrypted Bitwarden token per fleet, per machine

Accepted: 2026-12-05

**Choice:** Secrets live in Bitwarden Secrets Manager. Each fleet has its own
machine account, and each workstation gets its own access token for it, stored
as a separate `age` file encrypted to my YubiKey, on that machine only. It is
never committed. `keel-onboard <fleet>` sets a machine up for one fleet. Node and
fleet files hold references, not values.

**Why:** A touch-bound token is something an agent running as my user can't use.
Per-fleet tokens let my personal machine manage the personal fleet with no access
to work secrets, and per-machine tokens can be revoked one at a time.

**Tradeoff:** A touch on every run, and a same-user process could still read
Keel's memory while it runs.

## D-007 — No LUKS in the guest

Accepted: 2026-12-05

**Choice:** New nodes don't use LUKS. EC2 volumes are gp3 with EBS encryption;
Proxmox guests rely on the host.

**Why:** LUKS root can't come from a cloud image and needs me at the console on
each boot. Most of the work is public, and the real exposure, tokens on disk, is
better handled by an unprivileged user, file modes, and narrow tokens.

**Tradeoff:** Someone with the Proxmox host's disks can read a guest.

## D-008 — The data volume is always Btrfs; the root is whatever ships

Accepted: 2026-12-05

**Choice:** Every node has a separate Btrfs data volume with subvolumes for
projects, caches, Cargo, Nix, and container storage, matching `agent-node`. The
root filesystem is left as the image provides it.

**Why:** Kache reflinks need the cache and build outputs on one Btrfs
filesystem, and both are on the data volume. It also keeps a Debian node
possible despite its ext4 cloud root.

**Tradeoff:** No root snapshots on images that don't ship Btrfs.

## D-009 — Bootstrap over SSH, then close the port

Accepted: 2026-12-05

**Choice:** Every node joins the tailnet through an interactive login, with no
auth key. An EC2 node starts with port 22 open to my IP; Keel removes that rule
once the node answers over the tailnet. EC2 nodes sit in a public subnet whose
security group allows no other inbound traffic.

**Why:** I can't rely on being issued an auth key for the work tailnet, and I
need to reach every node to maintain it. A public subnet avoids paying for a NAT
gateway.

**Tradeoff:** A brief, single-IP SSH exposure during setup.

## D-010 — Fedora first, macOS adopt-only next

Accepted: 2026-12-05

**Choice:** v1 creates Fedora nodes only. macOS follows as adopt-only.
`agent-node` stays on Debian and outside Keel for now.

**Why:** Fedora is what I run now, and one OS keeps the first roles small.

**Tradeoff:** The existing node isn't reproducible by Keel until Debian is
added.

## D-011 — OS updates install automatically and never reboot

Accepted: 2026-12-05

**Choice:** Nodes install OS updates on their own. They don't reboot themselves;
Keel reports when a reboot is pending.

**Why:** A reboot kills running agents, and some nodes will need me there to
bring them back.

**Tradeoff:** Kernel fixes wait until I reboot.

## D-012 — Agentfiles is installed, with an optional pull timer

Accepted: 2026-12-04

**Choice:** Setting up agentfiles on a node is a full install: clone, link, and
optionally a timer that fast-forwards the checkout every six hours.

**Why:** Nodes stay within six hours of `main` without a master node pushing to
them.

**Tradeoff:** Whatever lands on `main` is live on every node within six hours.

## D-013 — Tools come from Nix where reasonable

Accepted: 2026-12-05

**Choice:** Keel's own tools and the tools it installs on nodes come from Nix
when that works. A tool that Nix serves poorly gets a version-pinned, verified
vendor install instead, decided per tool.

**Why:** Nix pins exact versions without touching the system, and it's already
required on every node for Capstan.

**Tradeoff:** Two install styles on a node.

## D-014 — MCP servers are out of scope

Accepted: 2026-12-04

**Choice:** Keel doesn't configure MCP servers.

**Why:** I barely use them outside Hindsight on my home machine, and that setup
needs cleaning up first.

**Tradeoff:** None for now.

## D-015 — Built without live accounts, proven on my first run

Accepted: 2026-12-05

Superseded by: [D-019](#d-019--ship-keel-in-small-features-proven-live-starting-with-aws)

**Choice:** Keel is implemented and tested with no cloud account, Proxmox host,
YubiKey, or Bitwarden token. Credentials are first needed when I set up a real
fleet, and that first run is the live trial.

**Why:** It lets the whole build be handed off, and nothing about writing the
scripts needs my accounts.

**Tradeoff:** Everything that touches a real provider, key, or disk is unproven
until I run it, so the first node will take a round of fixes.

## D-016 — The tailnet is trusted to name nodes

Accepted: 2026-12-07

**Choice:** Keel finds a node by the hostname its tailnet peer reports, and
SSH accepts a new host key on first contact. There is no out-of-band check
that the peer claiming a node's name is the node Keel created.

**Why:** The tailnet is the addressing scheme for the whole fleet, and
checking keys against a second source would mean building and maintaining a
second trust store for a personal network whose members are all mine.

**Tradeoff:** Any device on the tailnet that claims a node's name before the
real node joins receives root SSH and the secrets keel-configure installs.
That is accepted on a personal tailnet. On a shared work tailnet the risk is
higher; pinning host keys from create time, when the true key is known, is
the fix if that is ever needed.

## D-017 — Single `keel` CLI entry point

Accepted: 2026-12-11

**Choice:** Keel exposes one user-facing CLI binary, `keel` (`keel/bin/keel`,
linked into `~/.local/bin/keel`), with discoverable subcommands (`keel --help`,
`keel init`, `keel plan`, `keel apply`, `keel destroy`, `keel output`,
`keel ssh`, and later `onboard`, `configure`, `verify`), rather than separate
`keel-*` commands on `PATH`. Under the hood it is a thin Bash wrapper that can
dispatch to focused helper scripts as Keel grows.

**Why:** One command is easy to discover and remember, while keeping the
implementation thin instead of a multi-thousand-line Python control plane.

**Tradeoff:** Subcommand dispatch lives in a shell wrapper instead of separate
entry points per task.

## D-018 — Fleet and node definitions stay in OpenTofu `.tf` files

Accepted: 2026-12-11

**Choice:** Each fleet directory in the private fleet repository is a plain
OpenTofu root whose `.tf` files call Keel's modules directly with non-secret
node definitions. Keel does not define a custom `fleet.yaml` / `nodes/*.yaml`
schema or YAML-to-Tofu compiler. Later Ansible inventory is derived from
`tofu output -json`.

**Why:** OpenTofu already validates inputs and composes modules. Removing the
extra YAML abstraction eliminated thousands of lines of glue and mocked tests
that made the first attempt hard to review.

**Tradeoff:** Fleet operators write HCL for machine definitions, and
Ansible-only configuration lives beside OpenTofu rather than in one YAML file.

## D-019 — Ship Keel in small features proven live, starting with AWS

Accepted: 2026-12-11

Supersedes: [D-015](#d-015--built-without-live-accounts-proven-on-my-first-run)

**Choice:** Build and merge Keel one small Capstan feature at a time, running
each against a real machine before designing the next. Start with `keel-aws`
(single `keel` CLI + AWS OpenTofu modules + example fleet root) to boot and SSH
into a real Fedora EC2 node; add Bitwarden/YubiKey onboarding and encrypted
state, Ansible `base` + Tailscale, tooling roles, and Proxmox in follow-up
features.

**Why:** Building two providers, adoption, secrets, and ten Ansible roles in one
branch produced ~22,000 lines before a single real node booted, making
foundational infrastructure too large to audit.

**Tradeoff:** More PRs and a real AWS trial between features, and `keel-aws`
starts with plain local state until the secrets feature lands.

## D-020 — Trust operator and fleet inputs; enforce a plain non-sudo execution user

Accepted: 2026-12-11

**Choice:** Keel trusts the operator, the workstation running Keel, the private
fleet repository's files, and peers on the personal tailnet. On every node, Keel
applies simple least-privilege OS hygiene: a dedicated unprivileged execution
user for agents with no root or sudo privileges, key-only SSH, and tight
permissions (`0700`/`0600`) on SSH and secret files. Active defense focuses on
keeping plaintext secrets out of Git/logs/prompts and keeping port 22 closed to
the public internet.

**Why:** Without an explicit trust boundary, cold reviewers hardened Keel
against hostile fleet files and local root-escape symlink attacks that are
outside its job.

**Tradeoff:** Keel does not protect against a malicious fleet file or an
adversarial local user trying to trick `root` on the same machine.

## D-021 — Keel runs from a Linux workstation for now

Accepted: 2026-12-11

**Choice:** Keel is built and tested for my Linux workstation only. `flake.nix`
still exposes `keel-tools` for `aarch64-linux` and `aarch64-darwin`, but neither
has been built or tested, and macOS QA is skipped.

**Why:** Every Keel run for the foreseeable future happens on my Linux machine,
so macOS coverage would cost time and buy nothing.

**Tradeoff:** Running `keel` from a Mac, including under its stock Bash 3.2, is
unproven until a feature needs it.

## D-022 — Bootstrap SSH stays open until Tailscale closes it

Accepted: 2026-12-11

**Choice:** `--bootstrap-ssh` opens port 22 to this machine's `/32`, and that
rule stays until the Tailscale feature replaces it. `keel` sets
`TF_VAR_bootstrap_ssh_cidr` only when `--bootstrap-ssh` or `--ssh-cidr` is
passed, and it doesn't clear one I exported myself.

**Why:** Port 22 is only meant to be reachable from my IP while there is no
tailnet, and `keel-aws` stops at creating the box. Managing an inherited
variable would complicate the CLI for a case that doesn't arise in that flow.

**Tradeoff:** If I export `TF_VAR_bootstrap_ssh_cidr` by hand, a later
`keel apply` without flags keeps port 22 open to that CIDR.

## D-023 — Commands work on the current directory

Accepted: 2026-12-11

**Choice:** Every `keel` subcommand works on the current directory as the
fleet. `--fleet <dir>` points it at another one. The positional fleet argument
from `keel-aws` goes away: `keel ssh personal-1`, not
`keel ssh fleets/personal personal-1`.

**Why:** I work from inside a fleet directory, and typing its path on every
command added nothing.

**Tradeoff:** Running `keel` from the wrong directory acts on the wrong fleet,
or fails because there's no fleet there.

## D-024 — `keel init` writes new fleets, pinned to a pushed commit

Accepted: 2026-12-11

**Choice:** In a directory with no `.tf` files, `keel init` writes a fleet from
`keel/templates/aws-fleet/`, asking for anything I don't pass as a flag. Module
sources are `git::https://github.com/w3irdrobot/agentfiles.git//...?ref=<commit>`,
with the commit taken from my agentfiles checkout's `HEAD` (or `--ref`). It
refuses a commit no remote-tracking branch contains. Each module line keeps its
own commit. The template replaces `keel/examples/aws-fleet/`.

**Why:** Copying an example and rewriting its paths was steps I won't
remember, and the obvious rewrite put my home directory into a committed file.
A Git source names the exact module code with nothing machine-specific in it.
Agentfiles stays at that GitHub URL for now. Separate commits per module let me
test one module change without moving the other.

**Tradeoff:** The checkout must be pushed before `keel init`, and trying an
unpushed module change means editing a `source` line by hand.

**Amended 2026-12-12 (keel-ux build):** `--ref` takes any Git revision, and
`keel init` resolves it to the full commit hash before checking and writing it.
The first final review found `--ref HEAD` written as-is, which OpenTofu
resolved against the remote's default branch instead of the commit Keel
checked.

## D-025 — Login keys are public-key files in the fleet

Accepted: 2026-12-11

**Choice:** A fleet holds `keys/root/*.pub` and `keys/agent/*.pub`. Every
`.pub` in a folder is authorized for that login, read in sorted order. Files
are named `<person>.pub` (lowercase letters, digits, `-`). `keel init` writes my
own keys there from my SSH agent. `keel ssh` offers the keys from the folder
matching the login with `-o IdentitiesOnly=yes` and one `-i` per file.

**Why:** My private keys live in a Bitwarden SSH agent. `keel ssh` used to run
a bare `ssh user@ip`, so my SSH config never applied, and the first login was
rejected until I named the key by hand. Pointing `-i` at a public key makes the
agent sign with that key. Separate folders keep root and agent keys apart, and
files per person leave room for teammates' keys without another format.

**Tradeoff:** Anyone who can commit to the fleet repository can add a login.
That's the same trust D-020 already places in fleet files.

## D-026 — One fleet name drives node names and tags

Accepted: 2026-12-11

**Choice:** A fleet has one `fleet_name`. Its network is named after it, and
its first node is `<fleet_name>-1`: the AWS `Name` tag, the key in the `nodes`
output, and what I pass to `keel ssh`. Every resource carries `keel:fleet` and `keel:managed-by = keel` from the
provider's `default_tags`, and node resources add `keel:node`,
`keel:os = fedora`, and an optional `keel:purpose`.

**Why:** The example hardcoded `keel-example` and `builder-1`, so every fleet
looked the same in AWS. A random suffix on names was considered and dropped:
AWS identifies resources by its own IDs and doesn't require unique `Name` tags,
and the only named resource that must be unique, the Kache IAM role, already
gets an AWS-generated name. Tags group resources when nodes with different
purposes arrive later.

**Tradeoff:** Two fleets given the same name in one account look alike in the
console until I check their `keel:fleet` tags or IDs.

## D-027 — Apply runs only a saved plan

Accepted: 2026-12-11

**Choice:** `keel plan` always runs `tofu plan -out=tfplan`. `keel apply` runs
`tofu apply tfplan` and refuses when there is no `tfplan`. `tfplan` is
gitignored. `--bootstrap-ssh` and `--ssh-cidr` move to `plan`. `keel destroy`
stays a direct `tofu destroy`, prompting unless `--yes` (`-y`) passes
`-auto-approve`.

**Why:** What I review in `plan` should be exactly what `apply` does. OpenTofu
already rejects a stale saved plan, so Keel doesn't need its own check.
Destroying is a single deliberate step, and `--yes` makes it scriptable.

**Tradeoff:** Applying a saved plan doesn't prompt, so `keel plan` is the only
review step.

## D-028 — The execution user is `agent`, and root has its own keys

Accepted: 2026-12-11

**Choice:** The `aws-node` module's execution user defaults to `agent`, still
with no sudo, and takes separate key lists: `root_ssh_public_keys` and
`exec_ssh_public_keys`. This replaces the default `w3irdrobot` and the single
`ssh_public_keys` list.

**Why:** A generic name fits a node that others may use later, and separate
lists let the admin key differ from the keys agents' users log in with. This
keeps D-020's shape: one unprivileged execution user, plus `root` for
administration.

**Tradeoff:** Fleets created by `keel-aws` don't carry over. I destroy the one
trial fleet and run `keel init` again.

## D-029 — `keel-ux` builds without a live-trial gate

Accepted: 2026-12-11

**Choice:** `keel-ux` has no ticket waiting on a live trial. I run the new flow
against AWS once after it merges.

**Why:** The AWS path is proven, and this feature changes the CLI and naming
rather than what gets created.

**Tradeoff:** Anything wrong in the renamed resources, the tags, or the
key-file wiring shows up only on that first run after merge.
