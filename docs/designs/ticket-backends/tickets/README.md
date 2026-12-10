# Ticket backends tickets

The ticket plan for [Capstan ticket backends](../design.md). Each file's
frontmatter is canonical over this list. Hamster starts every available ticket
once Alex approves the plan.

1. [001 — Add backend interface, config resolver, relaxed ticket IDs, and `repo-files` adapter](001-backend-interface-and-repo-files.md) — planned.
2. [002 — Wire Capstan CLI commands and worker prompts through backends and add `capstan-ticket`](002-cli-and-worker-backend-wiring.md) — planned; depends on 001.
3. [003 — Implement `anytype` backend, Space bootstrap, and worker pre-flight check](003-anytype-backend-and-bootstrap.md) — planned; depends on 002 (blocked on `anytype-cli` setup on `agent-node`).
4. [004 — Update Capstan skills, worker role briefs, and docs for ticket backends](004-skills-roles-and-docs.md) — planned; depends on 003.
