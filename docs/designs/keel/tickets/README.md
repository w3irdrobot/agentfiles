# Keel AWS tickets

The ticket plan for the first Keel feature (`keel-aws`), built against
[Keel's design](../design.md) and [decision log](../decisions.md). Each file's
frontmatter is canonical over this list. Hamster starts every available ticket
once the user approves the plan.

This feature is the thin live-trial path through AWS (Capstan D-034): just
enough to create a Fedora EC2 node, SSH in as the non-sudo execution user and
as `root`, and destroy it. Secrets/state encryption, Ansible roles, and Proxmox
follow in separate features after the user runs this live.

Expected size: about 900 changed lines for the whole feature, tests included.

1. [001 — Pinned Keel tools and single `keel` CLI](001-keel-tools-and-cli.md) — planned.
2. [002 — AWS network and Fedora node OpenTofu modules](002-aws-tofu-modules.md) — planned; depends on 001.
3. [003 — Example AWS fleet root and documentation](003-example-fleet-and-docs.md) — planned; depends on 001, 002.
4. [004 — Consistent `--help` on every `keel` subcommand](004-keel-help.md) — planned; fix ticket from final review; depends on 001–003.
