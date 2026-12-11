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
- **Paragraph breaks through Anytype (fix if broken; superseded by
  [D-012](#d-012--structured-internal-document-model-across-all-backends) and
  [D-013](#d-013--native-anytype-v2-blocks-with-fail-closed-reads)).** Verify
  live that a decisions doc with several paragraphs survives `doc-set` then
  `doc` unchanged. If paragraphs merge, fix the read or write side. The
  duplicated feature title in the Anytype app is cosmetic and stays.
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

## D-012 — Structured internal document model across all backends

Accepted: 2026-12-11, by the user
Supersedes: D-011 (paragraph-breaks item)

**Choice:** Represent tickets, designs, and decisions with one JSON-serializable
internal model whose body is a structured `Document` of six typed block kinds
(`heading` levels 1–4, `paragraph`, `list` with `bullet`/`ordered`/`task`
styles and nested child blocks, `code` with `language`, `quote`, and `table`).
`TicketBackend` methods accept and return only this model, never raw Markdown
or YAML frontmatter. `capstan-ticket` renders text through one one-way Markdown
renderer, emits model JSON with `--json`, and accepts author input as either a
strict Markdown subset (parsed by one stdlib + PyYAML parser that rejects
anything outside the subset) or model JSON (`--format json`), with
`parse(render(doc)) == doc` as a tested invariant.

**Why:** Passing raw Markdown strings across the backend boundary forced
`anytype` to impersonate a folder of `.md` files through a lossy Markdown
export and a ~160-line hand-rolled Markdown rebuilder. Modeling documents as
typed blocks once in Capstan gives every agent identical output regardless of
storage and keeps backend adapters focused on native storage mapping without
adding a new Python dependency unless the strict-subset parser proves
unworkable.

**Tradeoff:** Authors writing Markdown for `capstan-ticket` must stay within
the documented six-block subset (no `h5+`, HTML blocks, reference links,
horizontal rules, or indented code blocks), and maintaining the subset parser
is our own code.

## D-013 — Native Anytype v2 blocks with fail-closed reads

Accepted: 2026-12-11, by the user
Supersedes: D-011 (paragraph-breaks item)

**Choice:** Translate Capstan's `Document` blocks one-to-one to and from
Anytype v2's native `anyblock` JSON (`heading_1`..`heading_4`, `paragraph`,
`bulleted_list_item`, `numbered_list_item`, `checkbox`, `code`, `quote`,
`table`), removing all `format=md` reads, `insert_blocks(markdown=...)` writes,
and the Markdown rebuilder. Body replacement deletes only top-level
(`indent == 0`) blocks recursively so indented child blocks never cause a 404.
Reading an Anytype page that contains an unsupported block type or invalid
indent nesting fails closed with an error naming the object, block ID, and
block type.

**Why:** Anytype stores pages natively as typed blocks; mapping directly gives
clean pages in the Anytype app, preserves edits made in the app, cuts out the
rebuilder and double-GET workaround, and eliminates the wrapped-list-item
splitting and recursive-delete 404 found in the second final review. Failing
closed on unknown block types prevents silently dropping content someone added
in the app.

**Tradeoff:** Dropping an unsupported block (such as an image, bookmark,
callout, or toggle) onto a Capstan page in the Anytype app blocks Capstan from
reading that page until the block is removed or explicitly added to the model.

## D-014 — `repo-files` stores strict-subset Markdown

Accepted: 2026-12-11, by the user

**Choice:** Keep `repo-files` storing YAML frontmatter + Markdown for tickets
and Markdown for `design.md` and `decisions.md`, read and written through the
shared strict-subset parser and renderer, rather than switching on-disk files
to JSON.

**Why:** Design and decision docs stay in the target repository after merge and
are read on GitHub and in PR diffs, where long prose in JSON is painful to
review. Running `repo-files` through the same parser and renderer guarantees
exact round-tripping by construction and keeps existing `docs/designs/` layouts
working without format migration.

**Tradeoff:** In-repo docs read or written through `capstan-ticket` must stay
inside the strict Markdown subset rather than using arbitrary CommonMark.

## D-015 — Plain block `Document` for decisions and append-only close-out

Accepted: 2026-12-11, by the user

**Choice:** Model both `design` and `decisions` bodies as plain block
`Document`s (with `DecisionsRecord` keeping `project` and `feature` documents
separate for `--feature-only`), and add `doc_append` / `capstan-ticket
doc-append` so close-out appends build decisions and open gaps without reading
or rewriting existing blocks.

**Why:** Using one `Document` shape for tickets, designs, and decisions avoids
a second decision-entry parser that would break on freeform human edits in the
Anytype app, and one `doc-append` operation covers both build decisions
(`decisions`) and open gaps (`design`). On Anytype it is a single
`insert_blocks` PATCH with no read-modify-write; on `repo-files` it appends
cleanly without reformatting untouched paragraphs.

**Tradeoff:** `--json` on `doc decisions` exposes block documents rather than
parsed `D-NNN` entry objects, and `doc-append` is not idempotent if blindly
retried, so Hamster records completed appends in `<state>/hamster.md` before
resuming.


## D-016 — Cap headings at level 3

Accepted: 2026-12-11, by the user
Supersedes: the heading levels in D-012 and D-013

**Choice:** The `heading` block allows levels 1–3 only. `parse_markdown`
rejects `####` and deeper with a line-numbered error on every backend, and the
Anytype backend writes `heading_1`..`heading_3` and fails closed on reading
`heading_4` or `header_4` like any other unsupported block.

**Why:** Ticket 008's live check showed `anytype-cli` v0.5.4 stores
`heading_4`, `header_4`, and `####` as `heading_3` on read-back, because
Anytype's text styles stop at H3. Allowing H4 would silently drop a level for
real designs (this design used `####` three times), against the exact
round-trip promise.

**Tradeoff:** Authors get three heading levels instead of four, and existing
documents with `####` must be rewritten before `capstan-ticket` accepts them.

## D-017 — Normalize Anytype's own serialization on read

Accepted: 2026-12-11, by the user

**Choice:** When reading native blocks, the Anytype backend undoes three
things `anytype-cli` v0.5.4 does to content Capstan wrote or a person edited in
the app: it pads table rows that Anytype trimmed of trailing empty cells (or
stored without `cells`) out to the width given by the block's `columns`; it
strips leading and trailing whitespace from paragraph text; and it skips empty
paragraph blocks. Malformed shapes (non-list `cells`, non-text cells, more
cells than columns) still fail closed per
[D-013](#d-013--native-anytype-v2-blocks-with-fail-closed-reads).

**Why:** The third final review found pages that `capstan-ticket` wrote
successfully but could never read back: a table row with a blank last cell,
and a paragraph ending in spaced inline code such as `` `# ` ``, which Anytype
returns with the space moved outside the backticks. Pressing Enter twice in
the Anytype app leaves an empty paragraph that blocked the whole page. None of
these carries content, so normalizing them loses nothing.

**Tradeoff:** Anytype still re-serializes inline Markdown on read (for
example `<feature>` comes back as `\<feature>` and `__init__` as `**init**`).
The result renders the same and is stable on later cycles, so it is documented
rather than undone.
