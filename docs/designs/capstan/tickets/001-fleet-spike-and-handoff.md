---
id: "001"
status: ready for review
depends_on: []
blockers: []
---

# 001 — Paseo fleet spike, host tooling, and handoff

## Outcome

On `agent-node` I can register a worker with `capstan-host-add`, ask
`capstan-match` which host should take a heavy job for a given OS, see live fleet
load with `capstan-status`, and hand a feature from an Architect session to a
detached Hamster with `capstan-handoff`.

## Scope

Starts with a time-boxed spike, because the design leans on Paseo features nobody
has checked yet. The spike must produce a short written answer, with the commands
and output it ran, for each of:

- Does `paseo host add` accept `--meta key=value`, and does `list_hosts` (CLI and
  MCP) return those tags?
- Can a launched agent carry a `workload=heavy` label that `list_agents` returns
  per host, across all hosts?
- Does `paseo agent detach <id>` exist, and after it, does the launching agent
  stop receiving updates?
- Does a no-wait launch with `notifyOnFinish=false` stay silent toward the
  launcher when the agent finishes?

If any answer is no, stop and bring Alex the gap and a proposed workaround before
building the scripts that depend on it.

Then build:

- `capstan-host-add <label>`: for a host Alex already connected with
  `paseo host add`, read its available providers through `capstan-paseo`,
  propose `os`, `arch`, `max_heavy`, `reserve_for`, and `checkout_root`, confirm
  interactively in Alex's terminal, then save them as the host's metadata.
- `capstan-match --os <os> [--json]`: pick a host for one heavy job. Counts every
  active `workload=heavy` agent per host against `max_heavy`, prefers general
  Linux hosts, and keeps one slot free on hosts with `reserve_for` unless the job
  needs that OS. Exits non-zero with a reason when nothing fits.
- `capstan-status [--json]`: hosts, heavy slots used and free, and active Capstan
  agents per feature.
- `capstan-handoff <feature>`: launch Hamster in the current workspace without
  waiting and with finish notifications off, then `paseo agent detach` it.
- Tag the Mac mini (connected by Alex on 2026-12-04) with `capstan-host-add`,
  and write `~/.config/capstan/self.yaml` for `agent-node`.

Also add the agentfiles flake that pins Capstan's Python
([D-018](../decisions.md#d-018--an-agentfiles-flake-supplies-capstans-tools)).

Not in scope: the dispatch lock (003 takes it around match-and-launch), the
Hamster skill itself (005; handoff can launch a placeholder prompt until then).

## Dependencies and decisions

None. Implements [D-004](../decisions.md#d-004--hub-and-spoke-with-agent-node-as-the-hub),
[D-005](../decisions.md#d-005--handoff-detaches-hamster-from-the-architect), and
[D-011](../decisions.md#d-011--live-fleet-wide-slot-counting-with-a-scarce-os-reserve).

## Implementation plan

All paths are proposed.

1. Run the spike against the local Paseo daemon; record findings in this ticket's
   Results.
2. `flake.nix` and `flake.lock` with a `capstan-tools` package (Python 3 with
   PyYAML, Node, and the built `capstan-paseo`; 004 adds gitleaks) and the shim
   convention for `capstan/bin/`.
3. `capstan/paseo/`: `capstan-paseo` in TypeScript with pnpm, opening with a
   comment on why it's TypeScript. Subcommands for 001: `snapshot` (self, hosts
   with metadata, active agents with labels per host, as JSON), `launch`,
   `detach`, and `set-meta`. Reads the daemon address from Paseo's config rather
   than hard-coding it.
4. `capstan/lib/hosts.py`: parse host tags and agent labels from Paseo's JSON
   output, and a pure `choose_host(hosts, active_agents, job_os)` function.
5. `capstan/bin/capstan-match` and `capstan-status` as thin CLIs over it.
6. `capstan/bin/capstan-host-add`: provider probe, confirmation prompt, metadata.
7. `capstan/bin/capstan-handoff`.
8. `tests/test_capstan_hosts.py` for `choose_host`.

## Acceptance criteria

- [ ] Spike answers are written down with the commands and output behind them.
- [ ] `capstan-match` never returns a host at or over `max_heavy`, counting heavy
      agents from every feature.
- [ ] With one Linux slot and one Mac slot free, a Linux job goes to Linux; with
      only the reserved Mac slot left, a Linux job gets "no host" and a macOS job
      gets the Mac.
- [ ] `capstan-host-add` registers nothing until confirmed.
- [ ] The Mac mini shows up in `capstan-status` with its `--meta` tags, and
      `capstan-match --os macos` picks it.
- [ ] After `capstan-handoff`, the Architect session receives no updates when
      Hamster finishes a turn, checked in a real Paseo workspace.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- One test file, for `choose_host` only, since oversubscribing a host is the
  quiet failure here: slot counting across features, Linux preference, and the
  Mac reserve. It runs on plain data under the existing
  `python3 -m unittest discover -s tests -v`; CI doesn't change.
- Manual: `capstan-host-add` against `agent-node` itself and the Mac mini,
  `capstan-match` and `capstan-status` with one real heavy-labeled agent running,
  and one real handoff.

## Results

### Spike, 2026-12-04

Against Paseo 0.19.1 on `agent-node`, with the Mac mini (also 0.19.1) added by
Alex over Tailscale (`ws://` connection, not SSH).

- **Host metadata works.** Alex ran `paseo host add ... --meta os=macos --meta
  arch=arm64 --meta max_heavy=1 --meta reserve_for=macos`; MCP `list_hosts`
  returns them as a `metadata` map of strings on the host entry, with `status`,
  `version`, and `serverId`. `paseo host update` can change or remove tags.
- **`self` has no metadata.** `agent-node` appears as `self` in `list_hosts`
  and `--meta` only exists on registrations of other daemons. Its tags go in
  `~/.config/capstan/self.yaml`
  ([D-020](../decisions.md#d-020--the-pm-nodes-own-tags-live-in-a-capstan-file)).
- **Agent labels work.** `paseo run --label key=value` sets them, `paseo ls
  --json` returns a `labels` object and `workspaceId` per agent, and
  `paseo ls --label k=v` filters (add `-a` for archived). `paseo inspect --json`
  has neither field (capitalized keys, plus `ParentAgentId`), so read labels from
  `ls`.
- **Detach works.** Alex launched two Sonnet probes from this session's agent
  scope (`PASEO_AGENT_ID`, `PASEO_WORKSPACE_ID`) with `paseo run --no-wait`. Both
  ran in this session's workspace, `paseo agent detach` reported `detached`,
  afterward `ParentAgentId` was null and no `paseo.parent-*` labels remained, and
  the probe answered a follow-up `paseo send`.
- **No notifications reached the launching session**, for either probe's first
  reply (before detach) or second reply (after). So the CLI launch path appears
  not to notify the parent at all; this can't tell whether detach alone would
  have silenced it. Either way `paseo run --no-wait` plus detach keeps the
  Architect quiet, which is what handoff needs. MCP `create_agent` has an
  explicit `notifyOnFinish`.
- **Remote probing:** the Mac connection is Paseo's own `ws://` link, and the
  MCP `list_providers` tool has no `serverId`, so `capstan-host-add` can't read a
  remote host's providers through MCP. Alex adds hosts himself (the connection
  may need a password), so `capstan-host-add` should run in his terminal.

- **Gap: the CLI can't reach registered hosts.** `paseo host ls --json` returns
  the Mac's metadata, but `paseo ls --host` only takes an endpoint (`ws://...`,
  `ssh://...`), not a registration or server ID, and connecting directly would
  need the Mac's credentials. MCP `list_agents` with the Mac's `serverId` works
  (returned an empty list). So a script can read host tags but can't count the
  Mac's agents or launch on it; only an agent with Paseo's MCP tools can.

- **The SDK closes the gap.** A read-only check with `@getpaseo/client` 0.19.1,
  connecting to the local daemon with `~/.paseo/local-credential` (the daemon
  listens on its configured `daemon.listen`, here the Tailscale address), listed
  the Mac's metadata, the Mac's agents through `hosts.client(serverId)`, and local
  agents with their `labels`. So Capstan talks to Paseo through a TypeScript
  helper ([D-021](../decisions.md#d-021--a-typescript-helper-talks-to-paseo-through-its-sdk)).
  Upstream ask for a CLI route:
  [getpaseo/paseo#11976](https://github.com/getpaseo/paseo/discussions/11976).

Still open: whether agents listed on the Mac carry labels the same way, checked
once something runs there.

### Build, 2026-12-04

Choices settled while building:

- `capstan-handoff` launches Hamster through `capstan-paseo`, whose SDK client
  isn't an agent, so Hamster starts with no parent. Nothing tracks it or notifies
  the Architect, and there's nothing to detach. This meets D-005's intent without
  the detach step.
- Heavy slots count agents labeled `workload=heavy` whose status is
  `initializing` or `running`. Idle agents waiting between QA rounds don't hold a
  slot.
- A host whose agents can't be listed is never chosen.
- `capstan-paseo` runs `src/main.ts` directly with Node 22's type stripping, so
  there's no build step and checkout edits are live. Its dependencies are pinned
  exactly in `capstan/paseo/pnpm-lock.yaml`.

Added: `flake.nix`/`flake.lock` (nixpkgs `478c8314`, 2026-12-01; Python 3.14.10
with PyYAML 6.0.3, Node 22.23.5, pnpm 12.9.0), `capstan/paseo/` (SDK 0.19.1),
`capstan/lib/{hosts,fleet,cli}.py`, `capstan/bin/capstan-command` with links for
`capstan-paseo`, `-match`, `-status`, `-host-add`, and `-handoff`, and
`tests/test_capstan_hosts.py`.

Checks run:

- `nix build .#capstan-tools --out-link ~/.local/state/capstan/tools` built.
- `pnpm typecheck` (TypeScript 7.0.2) clean; `shellcheck` and `shfmt -d` clean on
  the shim; `ruff check --select E,F,W --line-length 100` clean on the Python.
- `python3 -m unittest discover -s tests`: the 8 new host-choice tests pass, and
  the reserve test fails when the reserve logic is removed. Two existing tests
  (`test_public_destination_fails_open`, `test_public_or_symlinked_history_is_refused`)
  fail in this session on a clean `main` too, because the session umask is
  `0077`; all 56 pass with `umask 022`.
- Live, against the real fleet: `capstan-paseo snapshot` and `providers --server`
  on the Mac; `capstan-status`; `capstan-match` picking `agent-node` for any/linux
  and `mac-mini` for macos, and refusing with reasons before `agent-node` was
  tagged; `capstan-host-add agent-node` wrote `~/.config/capstan/self.yaml`
  (linux, x86_64, `max_heavy` 2, checkout root `~/projects`), with values taken
  from this node's guidance; `capstan-host-add mac-mini` read its providers
  (claude, codex, antigravity) and saved nothing when declined.

- Alex ran a real `capstan-handoff spike-001` with a Sonnet probe from this
  session's workspace: it launched in `wks_add7c490304c94d2` with the hamster
  labels, `capstan-status` showed it running, it answered, and it has no
  `ParentAgentId`. This session got no notification. Alex noted the command took
  a while to return; `agents.create` probably waits for the provider session to
  start, which is fine for a one-off handoff but worth timing before dispatch
  relies on it.
- Alex tagged the Mac with `capstan-host-add mac-mini`: `max_heavy` 2,
  `reserve_for` macos, `checkout_root` `/Users/alex/projects`. `capstan-match`
  then picked `agent-node` for any-OS jobs and `mac-mini` for macOS.

### Review, 2026-12-04

Built by Claude Opus 5.5 (this session); reviewed cold by Codex `gpt-6.2-sol`
(high thinking) against `de-slop`, read-only, over three rounds.

- Round 1, fail: 9 findings. Linux preference for any-OS jobs, duplicate host
  labels, clearing and validating tags in `host-add`, per-command flags in
  `capstan-paseo` (a stray flag could wipe a host's metadata), stable agent
  paging, `status --json` missing self tags, plus readability splits. All fixed.
- Round 2, fail: 4 findings. Edit metadata by registration ID, not server ID;
  fall back to registration ID for unlabeled, never-connected hosts; validate
  tags at match time too; full tag map in `status --json`. All fixed.
- Round 3, pass with fixes: status shouldn't attribute agents to a stale
  duplicate registration, and `host-add` should refuse a host that hasn't
  connected yet. Both fixed in this session and checked by hand; no fourth
  round, per the three-round cap.

After the fixes: 10 host-choice tests pass (the preference and reserve tests fail
when their logic is reverted); ruff, `pnpm typecheck`, ShellCheck, and shfmt are
clean; status, match, and host-add rerun against the real fleet, and a no-op
`set-meta` on the Mac by registration ID left its tags identical.

Not yet checked:

- `capstan-match` with real heavy agents running, and labels on agents listed
  from the Mac. Both need dispatch (003).
- Alex's review.
