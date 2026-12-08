---
id: "012"
status: ready for review
depends_on: ["009", "010", "011"]
blockers: []
os: linux
workload: heavy
---

# 012 — Paseo on a node, with its providers registered

## Outcome

A node whose file selects `paseo` runs the Paseo daemon as the execution user
and knows about every agent tool Keel installed there. `keel-verify` lists what
I still do to connect it to my fleet.

## Scope

Included: the `paseo` role with checks and manual steps.

Left out: adding the node as a host on the master node and Capstan's tags, which
are the Capstan step the design defers.

## Dependencies and decisions

Tickets 009, 010, and 011. Read the design's "Configuring a node" and "Capstan"
sections and [Paseo's provider docs](https://paseo.sh/docs/providers.md). How
the daemon is installed as a service and how providers are registered without
an interactive session is an open question: answer it from Paseo's docs and the
daemon's own configuration, and record it in Results. If registration can only
be done interactively, make it a manual step with the exact commands instead of
scripting around the UI.

## Implementation plan

1. Install Paseo at a pinned version, by the rule in ticket 009.
2. Run the daemon as a systemd user service with lingering.
3. Register each of `codex`, `claude`, `agy`, and `maple` that the node selects,
   using Paseo's supported configuration. Registering is idempotent, and a tool
   the node doesn't select isn't registered.
4. Checks: daemon active, and Paseo's own listing shows exactly the selected
   providers. Manual steps: whatever pairing or login the daemon needs, and
   `paseo host add` on the master node, printed with this node's name.

## Acceptance criteria

- [ ] `run-role paseo` passes with a no-change second run in a container that
      has the provider roles applied, and Paseo lists exactly the selected
      providers.
- [ ] Removing a tool from the node's selection and rerunning doesn't leave it
      listed, or Results explains why Paseo can't do that and `keel-verify`
      reports the mismatch.
- [ ] `keel-verify` prints the remaining manual steps with real commands.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role paseo`, `ansible-lint`. Not covered: starting a
real agent through Paseo with a logged-in provider, and a second host
connecting to this daemon.

## Results

**Build:** agent-node. Implementer claude/claude-opus-5-5 stopped on a weekly usage limit; antigravity/gemini-4-neon picked up its uncommitted work and finished it. Deslop maple/inkling-2-small (fresh); Ticket QA maple/glm-5-3. 1 QA round. QA passed 6248f72; squash-merged as 0967168.

**Checked:** `run-role paseo` with the nix, codex, claude, agy, and maple roles applied first: first run changed=57, second changed=0, verify changed=0. Paseo enables exactly the selected providers, including after agy and maple are dropped. `run-role base`; ansible-lint 0 failures; the `host-add` manual-step test. Negative probes: a missing or string `keel_tools`, a drifted unit with the daemon running (refused, with the stop command), stale providers, and a bogus `ghost` ACP entry each fail.

**QA findings fixed:** none.

**Choices:** Paseo 0.18.1 from pinned nixpkgs (478c831). It runs as a lingering systemd user service, `paseo daemon run --home %h/.paseo`, which needs procps-ng for tree-kill. Providers are registered non-interactively with `paseo daemon config set agents.providers`. Maple is a custom ACP provider (`maple-agent acp`), and Antigravity gets `SSH_CONNECTION=paseo`. A deselected custom provider (Maple) is removed entirely; a deselected first-class provider (Antigravity) stays listed but disabled, and the README says so. The node needs no pairing or login, since the master connects over SSH; the manual step is `paseo host add ssh://...` on the master. `ConditionUser=` in the unit is a harmless no-op.

**Not covered:** starting a real agent through Paseo with a logged-in provider; a second host connecting to the daemon.
