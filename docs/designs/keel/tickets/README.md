# Keel tickets

The ticket plan for [Keel](../design.md). Each file's frontmatter is canonical
over this list. Hamster starts every available ticket once Alex approves the
plan.

Workers build and test Keel without cloud accounts, a Proxmox host, a YubiKey,
or a Bitwarden token ([D-015](../decisions.md#d-015--built-without-live-accounts-proven-on-my-first-run)).
Each ticket says what its tests could not cover. Keel's commands target a Linux
workstation and Fedora nodes, so macOS QA covers the unit tests and `keel-check`
only.

1. [001 — `keel-check` validates a fleet directory](001-keel-check.md) — planned.
2. [002 — `keel-onboard` stores a fleet token and Keel can fetch secrets](002-onboard-and-secrets.md) — planned; depends on 001.
3. [003 — `keel-create` plans and applies an EC2 node with encrypted state](003-create-aws.md) — planned; depends on 002.
4. [004 — `keel-create` handles Proxmox nodes](004-create-proxmox.md) — planned; depends on 003.
5. [005 — `keel-configure` sets up the base of an adopted node](005-configure-base.md) — planned; depends on 002.
6. [006 — `keel-verify` checks a node and prints what's left for me](006-verify.md) — planned; depends on 005.
7. [007 — Nix, Podman, and Kache on a node](007-nix-and-runtime.md) — planned; depends on 006.
8. [008 — Git identity, `gh`, and a signing key on a node](008-git.md) — planned; depends on 006.
9. [009 — Codex and Claude Code on a node](009-codex-and-claude.md) — planned; depends on 007.
10. [010 — Antigravity on a node](010-agy.md) — planned; depends on 007.
11. [011 — Maple Agent on a node](011-maple.md) — planned; depends on 007.
12. [012 — Paseo on a node, with its providers registered](012-paseo.md) — planned; depends on 009, 010, 011.
13. [013 — Agentfiles installed on a node, with the pull timer](013-agentfiles.md) — planned; depends on 007.
14. [014 — A created node goes from first boot to tailnet-only](014-created-node-bootstrap.md) — planned; depends on 004, 006.
15. [015 — Final review hardening](015-hardening.md) — planned; depends on 005, 007, 013, 014.
16. [016 — Second final review fixes](016-review-fixes.md) — planned; depends on 015.
17. [017 — Data mounts outside the home, and input checks](017-mounts-and-input-checks.md) — planned; depends on 016.
18. [018 — Verify after the mount move](018-verify-after-mount-move.md) — planned; depends on 017.
