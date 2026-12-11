# Ticket backends decisions

Significant accepted choices for [Capstan ticket backends](design.md).
Proposals stay in the design's open questions until accepted.

## D-001 — Built-in backends with `repo-files` as implicit default

Accepted: 2026-12-10

**Choice:** Implement ticket backends explicitly in `capstan/lib/backends/`
selected per repository via `~/.config/capstan/backends.yaml`, with no external
plugin protocol and no `default:` config block—unconfigured repositories
implicitly use `repo-files`.

**Why:** Capstan is a personal harness; a small Python interface with explicit
built-in adapters (`repo-files`, `anytype`, and later `linear` or `shortcut`)
avoids designing and versioning a stdio plugin protocol while keeping existing
repositories working with zero config.

**Tradeoff:** Adding a new tracker backend requires a code change in
`agentfiles` rather than dropping in an external script.

## D-002 — Use Anytype as the centralized E2EE backend

Accepted: 2026-12-10

**Choice:** Build `anytype` as the centralized multi-project backend instead of
a centralized Git planning repository.

**Why:** A centralized Git repo clashes with org-scoped worker PATs (Maple
nodes won't have access to a personal GitHub planning repo, and Maple's org
shouldn't host a personal planning repo) and turns Git into a hacky multi-node
database with rebase/push retry loops or branch-visibility tradeoffs. Anytype
provides end-to-end encryption, Space-level isolation (`Personal` vs `Maple`)
under one account, multi-node CRDT sync, and a headless CLI with a local HTTP
API.

**Tradeoff:** Planning docs no longer live as plain `.md` files on disk, so
filesystem tools like `qmd`, `rg`, and `git diff` don't operate on them
directly, and fleet nodes run an `anytype-cli` user service.

## D-003 — Workers pull from local `anytype-cli` via `capstan-ticket`

Accepted: 2026-12-10

**Choice:** Run `anytype-cli` on each fleet worker host with a Space-scoped
read-only API key and have workers fetch their ticket, design, and decisions
on demand through `capstan-ticket` rather than inlining documents into the
launch prompt.

**Why:** Keeps worker prompts lean, lets workers inspect related project
decisions or sibling tickets as needed, gives dedicated worker nodes real
Space-level read-only isolation (a Maple node's bot account only joins the
`Maple` Space), and keeps the worker read interface uniform across future
backends like Linear.

**Tradeoff:** Adding a worker host requires installing `anytype-cli`, joining
its Space(s), and placing a read-only API key in `~/.config/capstan/anytype.yaml`.

## D-004 — Anytype Space schema

Accepted: 2026-12-10

**Choice:** Model each project inside an Anytype Space with four typed objects:
`Project` (`capstan_project`), `Feature` (`capstan_feature`, whose Markdown
body is the design doc), `Decisions` (`capstan_decisions`, one per feature plus
optional project-level doc), and `Ticket` (`capstan_ticket`, linked to its
`Feature` and `Project` with `depends_on` object relations). Closing out a
feature marks its `status` as `closed` in place rather than moving or archiving
it.

**Why:** Maps directly onto Capstan's existing mental model without exploding
every `D-001` entry into separate objects or splitting designs away from
features, while giving each Space clean multi-project separation and native
backlog/board views.

**Tradeoff:** Requires a one-time Space bootstrap (`init-space`) to register
the four types and their properties/tags before using a new Space.

## D-005 — Start on Anytype's hosted E2EE sync network

Accepted: 2026-12-10

**Choice:** Target Anytype's hosted E2EE sync network initially rather than
self-hosting `any-sync` from day one.

**Why:** Avoids operating MongoDB/Redis/S3 or `any-sync-bundle` upfront while
still getting end-to-end encryption across laptop, phone, and fleet nodes.
Capstan talks only to `anytype-cli`'s local HTTP API, so migrating to a
self-hosted `any-sync` network later requires no Capstan code changes.

**Tradeoff:** Sync availability and free-tier storage limits depend on
Anytype's hosted relay until self-hosting is set up.

## D-006 — Assume worker access and fail closed

Accepted: 2026-12-10

**Choice:** Assume configured worker hosts have access to their target repo's
Anytype Space; `prepare_worker` checks availability before launch and bubbles
failures up to Alex rather than probing Spaces during host matching.

**Why:** Keeps host matching simple and makes misconfigured or unsynced nodes
immediately visible instead of silently routing around them.

**Tradeoff:** A misconfigured worker host fails dispatch until fixed rather
than automatically falling back to another host.

## D-007 — Relax ticket IDs for non-file backends

Accepted: 2026-12-10

**Choice:** Relax ticket ID validation in `capstan/lib/tickets.py` from
digits-only to alphanumeric characters and `-` (such as `001` or `ENG-142`),
while continuing to reject reserved feature-check IDs (`qa-linux`, `qa-macos`,
`final-review`, and `-N` reruns).

**Why:** External trackers like Linear and Shortcut use prefixed IDs
(`ENG-142`, `sc-123`); relaxing the validator now avoids breaking the backend
abstraction when the first external tracker is added.

**Tradeoff:** `repo-files` filenames still need to match their ticket ID prefix
so file lookup remains unambiguous.

## D-008 — Return project and feature decisions together

Accepted: 2026-12-10

**Choice:** `capstan-ticket doc decisions --feature <feature>` outputs both the
project-level Decisions doc (when present) and the feature-level Decisions doc
together, clearly headed.

**Why:** Workers shouldn't have to remember a separate flag to pick up
project-wide conventions, and combining them in one command keeps the worker
read checklist short.

**Tradeoff:** Slightly larger output for projects with long project-level
decision logs.

## D-009 — Deterministic `capstan-ticket` write subcommands

Accepted: 2026-12-10

**Choice:** Provide full deterministic write subcommands on `capstan-ticket`
(`feature-create`, `ticket-create`, `ticket-update`, `doc-set`, `status`,
`close`) rather than relying on Anytype's MCP server for Architect writes.

**Why:** Deterministic CLI commands behave identically across every model
provider and every backend without requiring MCP configuration, and enforce
Capstan's property/schema rules directly in code instead of relying on prompt
instructions.

**Tradeoff:** Slightly larger CLI surface to implement and test compared to a
read-plus-status-only wrapper.

## D-010 — Use the v2 HTTP API for Space-scoped keys

Accepted: 2026-12-11, by the user

**Choice:** The `anytype` backend talks to `anytype-cli`'s local HTTP API v2
(`/v2/...`), not v1.

**Why:** On `anytype-cli` v0.5.4, v1 refuses any key limited to specific
Spaces or to read-only access (`403 v1_not_available_for_scoped_keys`), while
`/v2/spaces` accepts such a key and lists only its granted Spaces. Per-Space
keys are what keep a Maple worker out of `Personal`
([D-004](#d-004--anytype-space-schema), the design's isolation model), so v1
would force all-Spaces keys on every node. Verified live against the
`Capstan Test` Space on `agent-node`, 2026-12-11.

**Tradeoff:** The design's original payload notes came from v1 docs; ticket
003 re-derives request and response shapes from the running service's
`/docs/openapi.json` and live calls.

## D-011 — Answers to the final review's open questions

Accepted: 2026-12-11, by the user

The first final review left these open. Each is now decided; ticket 005
builds the ones marked *fix*.

- **Feature-only decisions read (fix).** `capstan-ticket doc decisions
  --feature-only` prints only the feature's decisions. Close-out writes back
  from it, so project decisions are never copied into a feature log.
- **No `--tickets` on `capstan-gate` or `capstan-ticket` (won't do).** Gates
  never read tickets. A `repo-files` plan outside the default layout uses the
  explicit forms (`capstan-plan <dir>`, `--tickets` on dispatch and merge,
  working-copy status edits).
- **Close-out chosen by the handoff prompt's wording (keep, fix).** A unit
  test pins the two sentences `hamster_prompt` emits, so changing them breaks
  a test instead of silently changing which close-out the Hamster skill picks.
- **Paragraph breaks through Anytype (fix if broken).** Verify live that a
  decisions doc with several paragraphs survives `doc-set` then `doc`
  unchanged. If paragraphs merge, fix the read or write side. The duplicated
  feature title in the Anytype app is cosmetic and stays.
- **Worker PATH for the pre-flight (doc).** A worker host's Paseo daemon must
  have `~/.local/bin` on its PATH so `paseo run` finds `capstan-ticket`;
  without it, dispatch fails closed. No macOS host serves an Anytype repo yet.
- **Empty ticket directory (fix).** `capstan-plan <dir>` with no ticket files
  in `<dir>` is an error, not "Nothing available."
- **Pre-flight is bounded by time (fix).** About 15 seconds overall with a
  few attempts, not 15 full `paseo run` attempts.
- **Case-insensitive routing (fix).** `backends.yaml` matches host, owner,
  and repository case-insensitively, as GitHub does.
- **`doc-set` block limit (accepted).** Bodies over about 511 blocks fail
  with a 400 because one PATCH takes at most 512 operations. The batch is
  atomic, so nothing is lost; designs run around 150 blocks.
- **Read-only keys on `POST /search` (deferred).** Verified when the first
  worker-only node gets a read-only key; the spec describes search as a read.

