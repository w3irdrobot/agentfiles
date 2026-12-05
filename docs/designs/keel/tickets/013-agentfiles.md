---
id: "013"
status: planned
depends_on: ["007"]
blockers: []
os: linux
workload: heavy
---

# 013 — Agentfiles installed on a node, with the pull timer

## Outcome

A configured node has agentfiles cloned and linked for the tools it runs, a
`node.md` describing the machine, and, when the node file asks for it, a timer
that keeps the checkout within six hours of `main`.

## Scope

Included: the `agentfiles` role with checks.

Left out: Capstan host registration.

## Dependencies and decisions

Ticket 007. Read the design's "Configuring a node" section,
[D-012](../decisions.md#d-012--agentfiles-is-installed-with-an-optional-pull-timer),
`link.py`, `examples/node.md`, and how `capstan-sync --pull` works.

## Implementation plan

1. Clone agentfiles over HTTPS into the node's checkout root at
   `<root>/github.com/w3irdrobot/agentfiles`, at `main` or a revision the fleet
   file pins.
2. Run `link.py` with the node's selected tools, plus `--capstan` and `--keel`.
   A link conflict fails the role with `link.py`'s own message.
3. Render `~/.config/agent-config/node.md` from a template based on
   `examples/node.md`, filled from the node and fleet files: what the machine is
   and who tasks run as, the checkout root, the data volume and subvolume
   layout, build limits, which tools are installed, how Git is authenticated,
   and where agentfiles is checked out. It holds no secrets. Keep a marked
   section the role never rewrites, for notes I add by hand.
4. With `agentfiles.pull_timer: true`, a systemd user timer runs
   `capstan-sync --pull` every six hours. It only fast-forwards and skips a
   dirty checkout.
5. Checks: links resolve into the checkout, `node.md` exists, and the timer's
   state matches the node file.

## Acceptance criteria

- [ ] `run-role agentfiles` passes with a no-change second run, and the linked
      instruction and skill paths resolve into the checkout.
- [ ] `node.md` in the container names the node's tools and checkout root, and
      text added in the hand-written section survives a rerun.
- [ ] The timer exists only when asked for, and running its unit once with a
      new commit upstream fast-forwards; with a dirty checkout it changes
      nothing and exits cleanly.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`keel/ansible/tests/run-role agentfiles`, `ansible-lint`. Test the timer's
fast-forward against a local bare repository standing in for GitHub. Not
covered: a fresh agent session discovering the instructions on a real node.

## Results

Not started.
