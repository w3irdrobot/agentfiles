# Ticket backends tickets

The ticket plan for [Capstan ticket backends](../design.md). Each file's
frontmatter is canonical over this list. Hamster starts every available ticket
once Alex approves the plan.

1. [001 — Add backend interface, config resolver, relaxed ticket IDs, and `repo-files` adapter](001-backend-interface-and-repo-files.md) — planned.
2. [002 — Wire Capstan CLI commands and worker prompts through backends and add `capstan-ticket`](002-cli-and-worker-backend-wiring.md) — planned; depends on 001.
3. [003 — Implement `anytype` backend, Space bootstrap, and worker pre-flight check](003-anytype-backend-and-bootstrap.md) — planned; depends on 002 (blocked on `anytype-cli` setup on `agent-node`).
4. [004 — Update Capstan skills, worker role briefs, and docs for ticket backends](004-skills-roles-and-docs.md) — planned; depends on 003.
5. [005 — Fix final-review findings and settle open questions](005-final-review-fixes.md) — planned; depends on 004.

Expected size: about 3,000 changed lines. The user accepted going past twice that (about 6,200) for ticket 005 on 2026-12-11; retirement removes about 1,000 lines of these design docs.
