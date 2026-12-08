# Capstan tickets

Follow-up tickets for [Capstan](../design.md). Each file's frontmatter is
canonical over this list.

Feature `secret-approvals`, designed in
[secret approvals](../secret-approvals.md). All three edit `capstan/lib/cli.py`,
so they run in order.

1. [001 — capstan-guard and capstan-merge honor a feature's approvals](001-guard-honors-approvals.md) — planned.
2. [002 — Hamster records approvals with capstan-approve](002-capstan-approve.md) — planned; depends on 001.
3. [003 — capstan-cleanup deletes a feature's approvals](003-cleanup-approvals.md) — planned; depends on 002.
