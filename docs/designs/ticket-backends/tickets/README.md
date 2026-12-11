# Ticket backends tickets

The ticket plan for [Capstan ticket backends](../design.md). Each file's
frontmatter is canonical over this list. Hamster starts every available ticket
once the user approves the plan.

Expected size: about 8,500 changed lines for the whole feature, tests included
(6,558 already on `feat/ticket-backends` through ticket 005, plus about 1,900
net lines for tickets 006–009 after deleting Anytype's Markdown rebuilder;
ticket retirement removes about 1,400 lines before the PR).

1. [001 — Add backend interface, config resolver, relaxed ticket IDs, and `repo-files` adapter](001-backend-interface-and-repo-files.md) — done.
2. [002 — Wire Capstan CLI commands and worker prompts through backends and add `capstan-ticket`](002-cli-and-worker-backend-wiring.md) — done; depends on 001.
3. [003 — Implement `anytype` backend, Space bootstrap, and worker pre-flight check](003-anytype-backend-and-bootstrap.md) — done; depends on 002.
4. [004 — Update Capstan skills, worker role briefs, and docs for ticket backends](004-skills-roles-and-docs.md) — done; depends on 003.
5. [005 — Fix final-review findings and settle open questions](005-final-review-fixes.md) — done; depends on 004.
6. [006 — Add structured document model, strict Markdown-subset parser, and Markdown renderer](006-structured-document-model.md) — planned; depends on 005.
7. [007 — Switch backend interface, `repo-files`, and `capstan-ticket` CLI to the structured model](007-backend-contract-and-cli-model.md) — planned; depends on 006.
8. [008 — Translate Anytype v2 native blocks directly and drop the Markdown rebuilder](008-anytype-native-blocks.md) — planned; depends on 007.
9. [009 — Update Capstan skills, docs, and handoff test for the structured model and `doc-append`](009-docs-skills-and-handoff-test.md) — planned; depends on 008.
10. [010 — Normalize Anytype read-back and fix the third final review's findings](010-anytype-read-normalization.md) — planned; depends on 009.
