# Agentfiles

My shared instructions and skills for coding agents (Claude Code, Codex,
OpenCode, Maple), plus tooling for the machines they run on. It works the same
on my workstation and on worker nodes, and doesn't depend on my dotfiles.

```text
instructions/AGENTS.md   # Global rules every tool reads
skills/                  # One directory per skill, each with a SKILL.md
git/ignore               # Global gitignore for secrets and local clutter
link.py                  # Links the above into each tool's home; also capstan-sync
capstan/                 # Capstan, the multi-node agent harness (docs/designs/capstan)
keel/                    # Keel, the fleet provisioning tool (docs/designs/keel)
flake.nix                # Capstan's and Keel's pinned tools: Python, Node, pnpm, gitleaks, OpenTofu, Ansible
SETUP.md                 # Workflow for an agent deploying this to a node
examples/node.md         # Template for per-machine guidance
scripts/, docs/, tests/  # Worker-node tooling (node-cleanup, cargo-metrics)
```

## Install

Clone it somewhere stable and link the tools that machine uses. For Paseo, run
the linker on the daemon host as the user that runs its providers. Select those
providers in `--tools`. This example configures Codex and Claude Code for Paseo
and keeps OpenCode's native links available. [Paseo provider docs](https://paseo.sh/docs/providers.md)

```bash
git clone git@github.com:w3irdrobot/agentfiles.git ~/projects/github.com/w3irdrobot/agentfiles
cd ~/projects/github.com/w3irdrobot/agentfiles
./link.py --tools codex,claude,opencode --dry-run
./link.py --tools codex,claude,opencode
```

`link.py` also links [git/ignore](git/ignore) as Git's global ignore file on
every run, so `.env` files and keys stay out of every repository there.

Pick only the tools a machine actually runs; a worker might be just
`--tools maple,codex`. Run it as the user that runs the agents. Links point into
this checkout, so editing a skill or the instructions is live immediately; keep
the checkout where it is. Rerun `link.py` after adding a skill.

To have an agent deploy this to a worker node, point it at [SETUP.md](SETUP.md)
or the `deploy-agent-config` skill.

## Where things land

| Tool | Instructions | Skills |
| --- | --- | --- |
| Maple | `~/.agents/AGENTS.md` | `~/.agents/skills/<name>` |
| Codex | `~/.codex/AGENTS.md` | `~/.agents/skills/<name>` |
| Claude Code | `~/.claude/CLAUDE.md` | `~/.claude/skills/<name>` |
| OpenCode | `~/.config/opencode/AGENTS.md` | `~/.config/opencode/skills/<name>` |

`~/.agents` and `~/.config/git/ignore` are always linked. Skills are linked one by one, so skills other
installers put in those directories stay put.

## How link.py behaves

- It never replaces a regular file, a foreign link, or a dangling link; it
  reports the conflict and stops. Move the file aside after reviewing it, then
  rerun. Existing correct links are left alone, so reruns are safe.
- It refuses custom `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, or `XDG_CONFIG_HOME`
  locations, and a Codex `AGENTS.override.md`, which would shadow the shared
  instructions. It also refuses a Git `core.excludesFile` setting, since Git
  would then ignore `~/.config/git/ignore`; an existing `~/.config/git/ignore`
  is a conflict like any other file.
- It doesn't prune. Deleting a skill here leaves its old links dangling; remove
  them by hand.
- `--home /some/test-home` rehearses against a scratch home.

## Per-machine guidance

Optional, non-secret notes for a specific machine go in
`~/.config/agent-config/node.md`; start from [examples/node.md](examples/node.md).
The shared instructions tell agents to read it. It's guidance, not config, so
check in a fresh session that the agent actually read it.

## Capstan

[Capstan](docs/designs/capstan/design.md) runs a designed feature across several
machines: `capstan-architect` writes the plan with me and `capstan-hamster`
coordinates the workers. The [command reference](capstan/README.md) lists
every `capstan-*` command and what it does. Every Capstan host needs Nix
with flakes. Set one up once with `--capstan`, which also links the `capstan-*`
commands and `capstan-sync` into `~/.local/bin`, then build its tools:

```bash
./link.py --tools codex,claude --capstan
~/.local/bin/capstan-sync
```

`capstan-sync` builds the flake's tools to `~/.local/state/capstan/tools`,
installs the Paseo helper's packages, and relinks the tools this checkout is
already linked for. `capstan-sync --pull` first fast-forwards a clean checkout of
`main` to `origin/main` (or `--rev <sha>`, a commit on `origin/main`), and stops on local changes or a
diverged branch. `--pull --all-hosts` then brings every other connected Capstan
host to the same commit the same way, through Paseo; each needs the one-time
setup above first.

## Updating a worker

Pulling new commits into a linked checkout deploys them. Check the checkout's
status first, fast-forward only, and never reset or stash a node's local edits.
Then rerun `link.py --dry-run` and `link.py` to pick up new skills. On a Capstan
host, `capstan-sync --pull` does all of that. After
deploying, start a fresh session in each tool and confirm the instructions and
skills loaded. In Paseo, check the skill suggestions in the composer for each
provider you use. In standalone Claude Code, use `/context` and `/skills`.

## Skills waiting to be retired

These still work and are still linked. Delete each group once its condition is
met, then remove the dangling links by hand.

- `design-workflow` and `program-pm`: replaced by
  [Capstan](docs/designs/capstan/design.md). They go when the long-running
  designs on `agent-node` that use them finish.
- `setup-execution-node`, `provision-execution-node`, `configure-node-runtime`,
  `configure-node-git`, `install-codex`, `install-claude-code`,
  `install-maple-agent`, and `deploy-agent-config`, with the node contract and
  `SETUP.md`: replaced by [Keel](docs/designs/keel/design.md). They go once Keel
  has built its first real node end to end.

## Worker-node tooling

- [docs/node-build-metrics.md](docs/node-build-metrics.md): node-cleanup reports
  and Cargo build metrics, and where they're installed on a node.
- [docs/cargo-metrics.md](docs/cargo-metrics.md): installing the Cargo/Nix
  wrapper.
- Tests: `python3 -m unittest discover -s tests -v`.
