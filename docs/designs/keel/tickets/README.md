# Keel UX tickets

The ticket plan for `keel-ux`, built against [Keel's design](../design.md) and
[decision log](../decisions.md) (D-023 through D-029). Each file's frontmatter
is canonical over this list. Hamster starts every available ticket once the user
approves the plan.

This feature reworks the `keel-aws` CLI around what its first live run showed.
It adds no AWS capability, and no ticket waits on a live trial (D-029). The user
runs the new flow once after merge.

Expected size: about 1150 changed lines for the whole feature, tests included.

1. [001 — Commands default to the current fleet; apply runs a saved plan](001-cli-fleet-and-plan-flow.md) — planned.
2. [002 — Node module: `agent` user, separate root keys, tags](002-node-users-names-tags.md) — planned.
3. [003 — `keel ssh` offers the fleet's key files](003-ssh-key-files.md) — planned; depends on 001.
4. [004 — `keel init` writes a new fleet from a pinned template](004-init-scaffold.md) — planned; depends on 001, 002, 003.
5. [005 — README and help match the new flow](005-docs.md) — planned; depends on 004.
6. [006 — `keel init` checks key files and pins the resolved commit](006-init-key-and-ref-checks.md) — planned; depends on 004. Fix ticket from the first final review.
