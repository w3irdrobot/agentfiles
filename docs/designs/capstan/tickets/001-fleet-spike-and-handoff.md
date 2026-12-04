---
id: "001"
status: planned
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

- `capstan-host-add <host>`: probe over SSH (OS, arch, `git`, `python3`, `nix`,
  installed Paseo providers), propose `max_heavy`, `reserve_for`, and
  `checkout_root`, confirm interactively, then run `paseo host add --meta ...`.
- `capstan-match --os <os> [--json]`: pick a host for one heavy job. Counts every
  active `workload=heavy` agent per host against `max_heavy`, prefers general
  Linux hosts, and keeps one slot free on hosts with `reserve_for` unless the job
  needs that OS. Exits non-zero with a reason when nothing fits.
- `capstan-status [--json]`: hosts, heavy slots used and free, and active Capstan
  agents per feature.
- `capstan-handoff <feature>`: launch Hamster in the current workspace without
  waiting and with finish notifications off, then `paseo agent detach` it.
- Register the Mac mini with `capstan-host-add` as the first remote worker.
  It needs Tailscale, SSH from `agent-node`, and Paseo with its providers; report
  anything missing rather than installing it unasked.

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
   PyYAML; 004 adds gitleaks) and the shim convention for `capstan/bin/`.
3. `capstan/lib/hosts.py`: parse host tags and agent labels from Paseo's JSON
   output, and a pure `choose_host(hosts, active_agents, job_os)` function.
4. `capstan/bin/capstan-match` and `capstan-status` as thin CLIs over it.
5. `capstan/bin/capstan-host-add`: SSH probe, confirmation prompt, registration.
6. `capstan/bin/capstan-handoff`.
7. `tests/test_capstan_hosts.py` for `choose_host`.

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

Not started.
