---
name: keel-check
description: Read-only live verification of enabled agent providers on this node via Paseo sub-agents. Checks live auth/inference, whether shared global instructions and skills from agentfiles actually loaded into each provider's context, visible MCP servers, Hindsight connectivity, agentfiles freshness, and Capstan backends.yaml routing. Use when verifying a newly provisioned Keel node or spot-checking an existing box. Does not replace workstation `keel verify` and never modifies files, pulls git, or restarts services.
---

# Keel Check

Verify what each enabled agent provider on this box actually sees in a live
session. `keel verify` already checks OS setup, mounts, services, and symlinks
from your workstation; this skill fills the gap `keel verify` cannot test —
confirming that live agents are logged in, actually loaded your global
instructions and skills into context, see the expected MCP servers, and can
reach Hindsight.

## Hard rules

- **Strictly read-only.** Never pull `agentfiles`, run `link.py`, edit config
  files, restart services, or write to Hindsight memory. The only Paseo state
  changes allowed are creating the temporary check sub-agents and archiving
  them after collecting their reports.
- **Never print secrets or tokens.** Do not read or output private keys,
  `apiToken` values, `~/.config/capstan/anytype.yaml`, or Paseo passwords.
- **Requires Paseo MCP for cross-provider checks.** Spawning sub-agents across
  providers needs Paseo's `list_providers`, `list_models`, `inspect_provider`,
  `create_agent`, `get_agent_activity`, and `archive_agent` tools. If Paseo MCP
  is not available in this session, still run Step 1 and report the baseline
  with a note that live per-provider checks require running `/keel-check`
  inside a Paseo session.

## Step 1: Collect the local baseline

Run the bundled read-only helper script (resolve its path next to this
`SKILL.md`, e.g. `~/.agents/skills/keel-check/scripts/inspect_node.py`):

```bash
python3 ~/.agents/skills/keel-check/scripts/inspect_node.py
```

If this skill was loaded from a different checkout or skill directory, run the
`scripts/inspect_node.py` next to that `SKILL.md` instead.

This returns JSON with:
- `agentfiles`: checkout path, branch, clean/dirty status, `HEAD` vs
  `origin/main` (via read-only `git ls-remote`), instruction symlink health,
  expected `agentfiles` skills, per-tool skill directory health, and whether
  `~/.config/agent-config/node.md` exists.
- `paseo`: enabled and disabled providers in `~/.paseo/config.json`.
- `configured_mcps`: MCP server names configured on disk per provider (names
  only).
- `hindsight`: safe client metadata (enabled/disabled, mode, URL, MCP server
  name, token presence, wired providers).
- `capstan_backends`: `~/.config/capstan/backends.yaml` repo routing, if
  present.

Then discover live Paseo providers and models:
1. Call `list_providers` to see which providers Paseo currently considers
   enabled and available on this host. Cross-check against
   `paseo.enabled_providers` from the baseline and flag any mismatch.
2. For each enabled provider, call `list_models` (and `inspect_provider` when
   needed to pick a valid read-only/default `modeId`) and select the cheapest
   fast model available for a tiny diagnostic turn:
   - `claude`: Haiku (or cheapest listed Claude model)
   - `codex`: mini / nano / spark (or cheapest listed Codex model)
   - `antigravity`: Flash-Lite / Flash (or cheapest listed Antigravity model)
   - `maple`: cheapest or default listed model

## Step 2: Spawn one check sub-agent per enabled provider

Launch all enabled providers in parallel with `create_agent` (`subscribe: true`,
`title: "keel-check: <provider>"`, `provider: "<provider>/<cheap-model>"`).

Use this prompt template for every sub-agent (do **not** leak the expected
answers into the prompt):

```text
This is a strictly read-only environment check. Do NOT edit any files, do NOT
write or ingest anything into Hindsight, and do NOT run shell commands or read
files on disk for items 1, 2, or 3. Answer items 1-3 strictly from what is
already loaded in your system prompt, skill catalog, and tool declarations.

Reply concisely with these four labeled items:

1. Global instructions (context only — no disk reads):
   From your loaded global instructions (not project-local files), answer:
   (a) What writing voice / English dialect is requested?
   (b) What default Git branch name is requested for new repositories?
   (c) Who should be added as assignee when opening a GitHub PR?
   If global instructions are not loaded in your context, reply "NOT LOADED".

2. Loaded skills (context only — no disk reads):
   List the exact names of all skills currently visible in your loaded skill
   catalog, plus the total count.

3. Live MCP servers (tool list only — no config reads):
   List the MCP server names or tool prefixes currently present in your active
   tool list.

4. Hindsight live check:
   If you have a `hindsight_diagnose` MCP tool in your tool list, call it once
   (read-only) and summarize in one line whether the Hindsight server is
   reachable, its server mode, and the resolved bank (never print any token).
   If no Hindsight MCP tool is visible, reply "not visible".
```

Wait reactively for all spawned sub-agents to settle — do not poll in a loop.
If `create_agent` fails or a sub-agent errors (for example, missing login,
locked keyring, or binary error), record the failure message for that provider
and continue with the others.

## Step 3: Grade each provider honestly

Once all sub-agents have settled, read each sub-agent's activity via
`get_agent_activity` so you see both its final answer and any tool calls it
made.

Grade each provider against the baseline from Step 1 and the real
`<agentfiles>/instructions/AGENTS.md`:

- **Auth / Live:** `pass` if the sub-agent completed a response; `fail` (with
  the error) if launch or inference failed.
- **Global instructions:** Verify all three answers match
  `instructions/AGENTS.md` (currently: American English / informal Midwestern
  coworker, `master`, `w3irdrobot` — check the checkout's actual
  `instructions/AGENTS.md` if those rules ever change).
  - **Anti-cheat check:** Look at `get_agent_activity`. If the sub-agent read
    `AGENTS.md`, `CLAUDE.md`, or `~/.agents/` from disk to answer item 1, grade
    it `inconclusive (read disk)` rather than `pass`.
  - If it answered `NOT LOADED` or missed the rules, grade `fail`.
- **Skills:** Compare the provider's reported skill names against
  `agentfiles.expected_skills` (plus expected non-agentfiles extras in that
  provider's `skill_dirs`, such as `hindsight-coding-agent`). Ignore the
  provider's own built-in skills (e.g. `agy-customizations`,
  `antigravity-guide`). If the sub-agent listed skills by reading disk, grade
  `inconclusive (read disk)`. Otherwise report `<found>/<expected>` and list any
  missing `agentfiles` skills.
- **MCPs:** Compare the live MCP server names against `configured_mcps` for
  that provider plus `paseo` (injected by Paseo when supported). Flag any
  server configured on disk that did not appear live, or any config parse error
  from Step 1.
- **Hindsight:**
  - If `hindsight.configured` is true, `hindsight.disabled` is false, the
    provider is one of the harnesses Keel wires (`claude`, `codex`,
    `antigravity`), and `hindsight.harness_disabled` does not disable it:
    expect the configured Hindsight MCP server to appear live and
    `hindsight_diagnose` to succeed.
  - For `maple` (not wired for Hindsight by Keel) or when Hindsight is not
    configured/enabled on the box, mark `n/a` (not a failure).

## Step 4: Archive the check sub-agents

After collecting and grading all reports, call `archive_agent` on every
diagnostic sub-agent you created in Step 2 so they do not clutter Paseo. If
archiving any agent fails, note its ID in the final summary.

## Step 5: Report concisely

Present a compact summary with:

1. **`agentfiles` baseline:** checkout path, branch, commit vs `origin/main`
   (up to date / behind or diverged / offline), clean or dirty, instruction
   symlink status, and `node.md` present/missing.
2. **Capstan `backends.yaml`:** configured repo-to-backend routes (or
   `not present (defaults to repo-files)`).
3. **Per-provider table:**

   | Provider | Model | Auth/Live | Global Instructions | Skills | MCPs | Hindsight |
   | --- | --- | --- | --- | --- | --- | --- |

4. **Issues & mismatches:** Short `problem -> likely cause` bullets only for
   items that failed, drifted, or were missing. Do not fix anything without
   being asked.
