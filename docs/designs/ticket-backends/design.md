# Capstan ticket backends

Decouple Capstan from in-repo ticket directories with a small built-in backend
layer built around one structured document model. Today's in-repo Markdown
workflow (`repo-files`) stays the implicit default; the `anytype` backend
centralizes projects, backlogs, designs, decisions, and tickets in end-to-end
encrypted Anytype Spaces separated by organization (such as `Personal` and
`Maple`).

Status: built on `feat/ticket-backends` and passed final review on
2026-12-11. The first build exchanged raw Markdown across the backend
boundary; after the second final review it moved to the structured model,
native Anytype v2 blocks, and append-only close-out
([D-012](decisions.md#d-012--structured-internal-document-model-across-all-backends)
through [D-017](decisions.md#d-017--normalize-anytypes-own-serialization-on-read)).
Live Anytype v2 `anyblock` behavior is captured as sanitized test fixtures.

## The problem

Capstan originally assumed every feature's design, decisions, and tickets lived
inside the target code repository under `docs/designs/<feature>/`, committed to
`feat/<feature>`, with Hamster holding `status:` updates as uncommitted edits
in its local checkout and deleting `tickets/` in a retirement commit before the
PR.

That breaks down as work spans multiple projects, machines, and organizations:

- Planning state is fragmented across code repositories and tied to the
  checkout Hamster happens to run in. There is no single place to manage
  backlogs, active plans, and project decisions across projects.
- Target repositories carry temporary ticket commits and retirement commits
  that don't belong in product history.
- A centralized Git planning repo doesn't survive org-scoped worker credentials:
  a Maple worker node with a Maple-only GitHub PAT can't clone a personal
  planning repo, and Maple's GitHub org shouldn't host a high-churn personal
  planning repo. Multi-node concurrent status writes also force rebase/push
  retry loops or branch-visibility tradeoffs.
- Plugging in an organization's own tracker later (such as Linear or Shortcut)
  isn't possible while Capstan's commands and worker briefs assume local files
  inside the code repo.

The first build (`001`–`005`) also exposed a deeper design flaw: the backend
interface leaked `repo-files`'s Markdown-and-frontmatter format (`read_ticket`
returned a whole Markdown file; `read_doc` and `doc_set` exchanged raw Markdown
strings). That forced the Anytype backend to impersonate a directory of `.md`
files through Anytype's lossy Markdown export (`format=md`) and server-side
Markdown importer, which dropped blank lines and code-fence languages, split
wrapped list items into indented child blocks, triggered a ~160-line hand-built
Markdown rebuilder on reads, and caused a 404 on body replacement whenever an
object held indented child blocks.

## What using it looks like

Unconfigured repositories keep working with `repo-files`. For repositories
mapped to `anytype` in `~/.config/capstan/backends.yaml`:

1. Your Anytype account holds separate E2EE Spaces per org boundary—for
   example, `Personal` and `Maple`—each containing projects (`Project`
   objects), their backlogs, project-level decisions, active `Feature` objects
   (whose blocks hold the design), feature `Decisions` docs, and `Ticket`
   objects with `depends_on` relations.
2. Each fleet node runs `anytype-cli` headlessly (`127.0.0.1:31012`). A Maple
   worker node uses its own `anytype-cli` bot account invited *only* to the
   `Maple` Space, with a Space-scoped `--read-only` API key—it can never
   decrypt or view the `Personal` Space, matching its Maple-only GitHub PAT.
3. In an Architect session, you design the feature and write the `Feature`,
   `Decisions`, and `Ticket` records through `capstan-ticket` using either the
   strict Markdown subset (default) or model JSON (`--format json`).
   `capstan-plan --repo <checkout> --feature <feature>` validates the plan
   through the backend without touching the target code repo.
4. When you approve the plan, Architect runs
   `capstan-handoff <feature> --repo <checkout>`. Hamster pushes
   `feat/<feature>` off the code repo's base branch and starts dispatching
   available tickets.
5. `capstan-dispatch` runs a bounded 15-second pre-flight check on the matched
   worker host to confirm the ticket has synced to that host's local
   `anytype-cli`, then launches the worker with concise `capstan-ticket` read
   commands.
6. Agents get the exact same output from `capstan-ticket` regardless of storage
   backend: default text output comes from one shared Markdown renderer, and
   `--json` emits the structured model directly.
7. As tickets progress, Hamster calls `capstan-ticket status`. Anytype's CRDT
   sync propagates status changes across nodes without locks or merge
   conflicts.
8. When final review passes, there is no retirement commit on `feat/<feature>`.
   Hamster appends build decisions and open gaps directly with
   `capstan-ticket doc-append`—never reading and rewriting the whole page—and
   marks the `Feature` closed in place with `capstan-ticket close`.

Example CLI flow (illustrative):

```bash
# Write a design or ticket using strict-subset Markdown (or --format json)
capstan-ticket feature-create --feature my-feat --title "My feature" --body-file design.md
capstan-ticket ticket-create --feature my-feat --id 001 --title "First slice" --body-file 001.md

# Read identically across repo-files, anytype, or future backends
capstan-ticket show 001 --feature my-feat            # rendered Markdown
capstan-ticket show 001 --feature my-feat --json     # structured TicketRecord JSON
capstan-ticket doc design --feature my-feat --json   # structured DesignRecord JSON

# Close-out appends without round-tripping existing content
capstan-ticket doc-append decisions --feature my-feat --file new-decisions.md
capstan-ticket doc-append design --feature my-feat --file open-gaps.md
capstan-ticket close --feature my-feat
```

## Boundaries and trust

**Who writes inputs and who we trust:**

- The user (via Git, `capstan-ticket`, or the Anytype desktop/mobile app) and
  Capstan's Architect and Hamster agents on trusted PM nodes are trusted
  authors. Workers on fleet hosts are trusted to run `capstan-ticket` read
  commands; on shared PM + worker nodes (`agent-node`), workers share the same
  Unix user as Hamster and are kept from mutating tickets by `common.md`, the
  same trust boundary as `git push feat/*`.
- Dedicated org-scoped worker nodes (such as a Maple worker) are untrusted with
  other organizations' data: they run a separate bot account invited only to
  that org's Space with a Space-scoped read-only API key.

**What this feature holds up against (QA and Final Review enforce these):**

- **Secret and Space isolation:** API keys in `~/.config/capstan/anytype.yaml`
  (mode `0600`) must never leak into logs, error messages, command output, or
  Git diffs. A Space-scoped key works through API v2 without requesting access
  to other Spaces.
- **No silent content loss or guessing:** Unsupported Markdown constructs
  outside the documented strict subset, stray frontmatter headers in body
  inputs (even after blank lines or a UTF-8 BOM), unsupported Anytype block
  types, malformed nesting, unknown backend names, ambiguous routing, or
  unsynced worker daemons must fail closed with clear, actionable errors.
- **Exact round-trip inside the model:** Every document the model can express
  satisfies `parse(render(doc)) == doc` and survives native Anytype v2 block
  write/read without losing paragraphs, list nesting, checkboxes, code fence
  languages, quotes, or tables.

**What this deliberately leaves out:**

- Full CommonMark or GitHub Flavored Markdown parsing, inline span ASTs,
  footnotes, HTML blocks, reference links, horizontal rules, headings beyond
  level 3, or third-party Markdown libraries (unless the strict-subset parser
  proves unworkable in practice).
- Rich Anytype-only blocks (`image`, `callout`, `toggle`, `bookmark`, `embed`,
  `dataview`, `equation`, etc.). Reading a page that contains one fails closed
  with the object and block details rather than trying to render or preserve
  it.
- Self-hosting `any-sync`, building `linear` or `shortcut` adapters, or
  migrating existing repositories off `repo-files`.
- Live verification of read-only `POST /search` keys and cross-node CRDT sync
  timing on a second host (deferred until a worker-only node gets `anytype-cli`
  and a read-only key, per [D-011](decisions.md#d-011--answers-to-the-final-reviews-open-questions)).

## Current behavior

On `feat/ticket-backends` at `62af2c6`, tickets `001`–`005` are implemented:

- `capstan/lib/backends/__init__.py` resolves backends from
  `~/.config/capstan/backends.yaml` (case-insensitive exact match, then longest
  `host/owner/*` pattern, else `repo-files`).
- `capstan/lib/tickets.py` validates relaxed ticket IDs (alphanumeric and `-`),
  rejects reserved feature-check names, and checks plan graphs.
- `capstan/lib/cli.py` routes `capstan-plan`, `capstan-dispatch`,
  `capstan-merge`, `capstan-handoff`, and `capstan-ticket` through the backend
  resolver.
- `capstan/lib/backends/base.py`, `repo_files.py`, and `anytype.py` currently
  exchange raw Markdown strings. `anytype.py` (1,041 lines) uses `format=md`
  plus a ~160-line Markdown rebuilder (`export_chunks`, `render_chunks`,
  `restore_code_languages`) on read and `insert_blocks(markdown=...)` on write.

Four issues from the second final review remain open on `62af2c6` and are
addressed alongside the redesign:

1. `anytype.py`'s `replace_body_ops` deletes every block recursively including
   children, returning 404 whenever an object has an indented block.
2. `tickets.body_starts_with_frontmatter` only checks line one, so a leading
   blank line or UTF-8 BOM followed by `---` slips through.
3. `repo_files.py`'s `read_doc(..., "decisions", feature_only=True)` returns
   `""` and exits 0 when the feature directory doesn't exist, instead of
   raising `BackendError` like `anytype` does.
4. `tests/test_capstan_handoff.py` pins `cli.py`'s close-out sentences without
   checking `skills/capstan-hamster/SKILL.md`, where the quoted sentence also
   dropped the backticks around `` `capstan-ticket close` ``.

## The approach

### Structured document and record model

One module (`capstan/lib/document.py`, stdlib + PyYAML only) defines the
JSON-serializable model shared by every backend and CLI command
([D-012](decisions.md#d-012--structured-internal-document-model-across-all-backends)).

A `Document` holds an ordered list of typed `blocks` drawn from six fixed block
kinds—every one chosen because real Capstan designs, decisions, and tickets use
it and Anytype v2 represents it natively:

| Block `type` | Fields | Inline text? | Anytype v2 block |
| --- | --- | --- | --- |
| `heading` | `level` (`1`–`3`), `text` | Yes (single line) | `heading_1`..`heading_3` |
| `paragraph` | `text` | Yes (single line) | `paragraph` |
| `list` | `style` (`bullet`, `ordered`, `task`), `items` (`[{text, checked?, children}]`) | Yes (single line per item) | `bulleted_list_item`, `numbered_list_item`, `checkbox` (+ preorder `indent`) |
| `code` | `language` (`str`, `""` when bare), `text` (verbatim multiline) | No (literal) | `code` (`language`, `text`) |
| `quote` | `text` | Yes (single line) | `quote` |
| `table` | `headers` (`list[str]`), `rows` (`list[list[str]]`, matching width) | Yes (single line per cell) | `table` (`rows` with `is_header`) |

Key rules of the model:

- **Inline formatting stays plain Markdown strings inside `text` and table
  cells** (`**bold**`, `*italic*`, `` `code` ``, `~~strike~~`, `[label](url)`).
  Anytype v2 uses the same inline markup directly on block `text`, so no inline
  AST is needed.
- **List nesting is recursive on `ListItem.children`.** Each item carries its
  own single-line `text` (and boolean `checked` when `style == "task"`) plus
  optional nested child blocks (`list`, `paragraph`, `code`, or `quote`).
  Consecutive same-style lists at the same level merge into one `list` block so
  document shapes stay canonical.
- **Domain records wrap fields and `Document` bodies:**
  - `TicketRecord`: `id`, `title`, `status`, `depends_on`, `blockers`, `os`,
    `workload`, `preserve_commits`, `body: Document` (body sections only—no
    duplicate `# Title` heading).
  - `DesignRecord`: `feature`, `title`, `status` (`str | None`), `body: Document`.
  - `DecisionsRecord`: `feature`, `project: Document | None`,
    `project_source: str | None`, `feature_doc: Document | None`,
    `feature_source: str | None` ([D-015](decisions.md#d-015--plain-block-document-for-decisions-and-append-only-close-out)).

**Strict Markdown subset parser and one-way renderer:**

- **Accepted syntax:** ATX headings `# ` through `### `; paragraphs (contiguous
  plain lines joined with single spaces); unordered (`- ` or `* `), ordered
  (`1. `, `2. `, ...), and task (`- [ ] `, `- [x] `, `- [X] `) lists with
  wrapped continuation lines joined onto the item's `text` and indented child
  blocks (`list`, `paragraph`, `code`, `quote`); backtick-fenced code blocks
  (3 or more backticks, optional language tag, matching closing fence);
  blockquotes (`> `, contiguous lines joined with spaces); and pipe tables
  (`| ... |` header + `| --- |` separator + matching-width rows, with `\|`
  escaping literal pipes).
- **Explicitly rejected (with line number and clear message):** leading YAML
  frontmatter (`---` as the first non-empty line, including after blank lines or
  a UTF-8 BOM—telling authors to pass settings via flags), headings deeper than
  `###`, setext headings, horizontal rules (`---`, `***`, `___`), indented
  top-level code blocks, unclosed or tilde code fences, raw HTML blocks,
  reference-style link definitions, malformed tables, and headings or tables
  nested inside list items.
- **One-way renderer:** renders any `Document` to canonical Markdown (wrapping
  fences with more backticks when a `code` block's text contains ```` ``` ````
  so fenced snippets round-trip cleanly). `render_ticket`, `render_design`, and
  `render_decisions` produce the single fixed CLI text output across all
  backends.
- **Tested invariant:** `parse_markdown(render_markdown(doc)) == doc` for every
  representable document, and every existing file in this repo's `docs/designs/`
  parses cleanly under the subset.

### Built-in backend interface

Backends live in `capstan/lib/backends/` with no dynamic plugin loader
([D-001](decisions.md#d-001--built-in-backends-with-repo-files-as-implicit-default)).
Every backend speaks only structured records and `Document`s; no method takes
or returns raw Markdown or YAML frontmatter.

Proposed backend contract (illustrative signatures):

```python
class TicketBackend(ABC):
    name: str
    retires_in_repo: bool   # True for repo-files; False for external backends
    wants_entry: bool       # True when the backend needs its backends.yaml entry

    def read_plan(self, repo_key: str, feature: str) -> tuple[list[tuple], list[str]]:
        """Return `(documents, read_errors)` for `tickets.build_plan` (metadata only)."""

    def read_ticket(self, repo_key: str, feature: str, ticket_id: str) -> TicketRecord:
        """Return one ticket's fields and structured body."""

    def read_design(self, repo_key: str, feature: str) -> DesignRecord:
        """Return the feature's design record and structured body."""

    def read_decisions(
        self, repo_key: str, feature: str, *, feature_only: bool = False
    ) -> DecisionsRecord:
        """Return project and/or feature decisions; fail if the feature doesn't exist."""

    def set_status(self, repo_key: str, feature: str, ticket_id: str, status: str) -> None:
        """Persist a ticket's status transition."""

    def close_feature(self, repo_key: str, feature: str) -> None:
        """Mark a feature closed once its PR is ready/merged (no-op for repo-files)."""

    def docs_ref(self, repo_key: str, feature: str) -> str:
        """Human/agent-readable description of where this feature's docs live."""

    def prepare_worker(
        self, host, repo_key: str, feature: str, ticket: Ticket, placement: dict
    ) -> list[str]:
        """Verify worker access on `host` and return `## This job` read lines."""

    def feature_create(
        self, repo_key: str, feature: str, title: str, design: Document,
        decisions: Document | None = None
    ):
        """Create a feature with its design and optional initial decisions."""

    def ticket_create(self, repo_key: str, feature: str, ticket: TicketRecord):
        """Persist a new ticket record."""

    def ticket_update(
        self, repo_key: str, feature: str, ticket_id: str,
        fields: dict, body: Document | None = None
    ):
        """Update ticket metadata fields, and replace its body when given."""

    def doc_set(self, repo_key: str, feature: str, kind: str, doc: Document):
        """Replace the feature's `design` or `decisions` document."""

    def doc_append(self, repo_key: str, feature: str, kind: str, doc: Document):
        """Append blocks to the feature's `design` or `decisions` without rewriting existing blocks."""

    def list_projects(self, repo_key: str) -> list[dict]:
        """List projects served by this backend."""
```

Three deliberate boundaries keep this clean:

- **Validation stays in `tickets.py`.** `read_plan` returns lightweight
  `(source, title, metadata)` tuples (so Anytype can serve `plan` and `list`
  from a single `POST /search` without fetching every ticket's blocks).
  `tickets.py` validates relaxed IDs ([D-007](decisions.md#d-007--relax-ticket-ids-for-non-file-backends))
  and plan graphs.
- **Parsing and rendering live at the edges.** The CLI parses author input
  (strict Markdown subset or model JSON) before calling the backend and renders
  backend records for output. `repo-files` uses the same parser and renderer to
  read and write its files on disk.
- **Concurrency stays inside each backend.** The interface has no lock concept:
  Anytype uses CRDT sync, Linear/Shortcut handle writes server-side, and
  `repo-files` stays local to the checkout.

### Config and credentials

Non-secret repo routing lives in `~/.config/capstan/backends.yaml` on each node
that runs Capstan commands. If the file doesn't exist or doesn't match a repo,
Capstan implicitly uses `repo-files`—there is no `default:` block.

```yaml
# ~/.config/capstan/backends.yaml
repos:
  github.com/w3irdrobot/*:
    backend: anytype
    space: Personal

  github.com/maple-org/*:
    backend: anytype
    space: Maple

  # Optional per-repo override when project slug shouldn't match repo name:
  # github.com/w3irdrobot/some-repo:
  #   backend: anytype
  #   space: Personal
  #   project: custom-slug
```

Matching rules: exact `repo_key` match first, then longest `host/owner/*` glob
(both case-insensitive per [D-011](decisions.md#d-011--answers-to-the-final-reviews-open-questions)),
then implicit `repo-files`.

Node-local Anytype connection details and API keys live separately in
`~/.config/capstan/anytype.yaml` (mode `0600`, never committed to Git):

```yaml
# ~/.config/capstan/anytype.yaml (0600, node-local)
url: http://127.0.0.1:31012
api_version: "2025-11-08"
spaces:
  Personal:
    api_key: "..."
  Maple:
    api_key: "..."
```

### Built-in backends

### `repo-files` (implicit default)

Stores YAML frontmatter + strict-subset Markdown on disk under
`docs/designs/<feature>/` ([D-014](decisions.md#d-014--repo-files-stores-strict-subset-markdown)):

- `read_plan`: reads `NNN-*.md` frontmatter from
  `<repo>/docs/designs/<feature>/tickets` (or an explicit `--tickets` override).
- `read_ticket`: parses frontmatter, extracts the leading `# <title>` heading,
  and parses the remaining body through `document.parse_markdown` into a
  `TicketRecord`.
- `read_design` / `read_decisions`: parses `design.md` and/or `decisions.md`
  (plus `<repo>/docs/decisions.md` when not `feature_only`) through
  `document.parse_markdown`. When the feature directory doesn't exist,
  `read_decisions(..., feature_only=True)` raises `BackendError` (matching
  `anytype`); when the feature exists without a `decisions.md` yet,
  `feature_doc` is `None`.
- `ticket_create` / `ticket_update` / `doc_set`: writes rendered Markdown
  through `document.render_markdown` / `ticket_files`.
- `doc_append`: appends `render_markdown(doc)` onto an existing `design.md` or
  `decisions.md` (creating `decisions.md` if absent) separated by a blank line,
  without rewrapping untouched paragraphs above it so Git close-out diffs stay
  minimal.
- `set_status`: updates `status:` in YAML frontmatter in place (uncommitted).
- `prepare_worker`: returns `- Read: <repo-relative-path> (relative to the repository root)`.
- `retires_in_repo = True`.

### `anytype` (centralized E2EE multi-project workspace)

Uses the local HTTP API v2 (`http://127.0.0.1:31012/v2/...`,
[D-010](decisions.md#d-010--use-the-v2-http-api-for-space-scoped-keys)) exposed
by `anytype-cli`, synced initially over Anytype's hosted E2EE network
([D-002](decisions.md#d-002--use-anytype-as-the-centralized-e2ee-backend),
[D-005](decisions.md#d-005--start-on-anytypes-hosted-e2ee-sync-network)).

**Object schema inside each Space ([D-004](decisions.md#d-004--anytype-space-schema), unchanged):**

No Space schema migration is needed for the structured document model; the four
Types bootstrapped by `capstan-ticket init-space` stay identical:

| Type (`type_key`) | Key properties | Native Anytype blocks |
| --- | --- | --- |
| `capstan_project` | `name`, `repo_key` (`text`), `decisions` (`objects` -> optional project Decisions) | Project overview |
| `capstan_feature` | `name`, `slug` (`text`), `project` (`objects`), `status` (`select`: `backlog`, `designing`, `active`, `closed`, `abandoned`), `decisions` (`objects`) | Feature design `Document` |
| `capstan_decisions` | `name`, `project` (`objects`), `feature` (`objects`, empty for project-level) | Append-only decisions `Document` |
| `capstan_ticket` | `name`, `ticket_id` (`text`), `project` (`objects`), `feature` (`objects`), `status` (`select`), `depends_on` (`objects`), `blockers` (`text`, one per line), `os` (`select`), `workload` (`select`), `preserve_commits` (`checkbox`) | Ticket body `Document` |

**Native v2 `anyblock` translation ([D-013](decisions.md#d-013--native-anytype-v2-blocks-with-fail-closed-reads)):**

- **Reads (`GET /v2/spaces/{space_id}/objects/{object_id}`, default `format=anyblock`):**
  One GET fetches both `properties` and `blocks`; `format=md` and the Markdown
  rebuilder are removed completely. Blocks are walked in preorder using
  `indent` (default `0`):
  - `heading_1`..`heading_3` -> `heading` (`level` 1–3); `heading_4`/`header_4`
    fail closed like any unsupported block ([D-016](decisions.md#d-016--cap-headings-at-level-3))
  - `paragraph` -> `paragraph`
  - `bulleted_list_item` / `numbered_list_item` / `checkbox` -> `list`
    (`bullet` / `ordered` / `task`, coalescing consecutive same-style items at
    the same depth)
  - `code` -> `code` (`language`, `text`)
  - `quote` -> `quote`
  - `table` -> `table` (header row + data rows; fails closed if a table has no
    header row or non-text cell blocks)
  - Any block with `indent > 0` attaches to the preceding `ListItem.children`;
    an indented block whose parent isn't a list item (or whose indent skips a
    level) fails closed naming the object and block ID.
  - Any unsupported Anytype block type (such as `image`, `callout`, `toggle`,
    `bookmark`, `divider`, `embed`) fails closed with a `BackendError` naming
    the object, block ID, and block type.
- **Writes (`create_object`, `doc_set`, `ticket_update`, `doc_append`):**
  - `Document` flattens into Anytype v2 block dicts in preorder with
    `relative_indent` (each `ListItem`'s children sit at `parent_indent + 1`),
    chunked into `insert_blocks` ops of at most 256 blocks per op (Anytype v2's
    per-op cap) inside one atomic PATCH (up to 512 ops).
  - Replacing a body (`doc_set`, `ticket_update` with `body`) emits
    `delete_block` (`recursive: true`) **only for top-level blocks**
    (`block.get("indent", 0) == 0`), avoiding the 404 caused by deleting child
    blocks that a parent's recursive delete already removed.
  - `doc_append` sends a single `PATCH` with `insert_blocks` (`blocks: [...]`,
    default `position: "last"`) and never reads or deletes existing blocks. If
    the feature has no `Decisions` object yet, `doc_append` creates and links
    it first.

**Space/key isolation and worker read path:**

Unchanged from [D-003](decisions.md#d-003--workers-pull-from-local-anytype-cli-via-capstan-ticket),
[D-006](decisions.md#d-006--assume-worker-access-and-fail-closed), and
[D-011](decisions.md#d-011--answers-to-the-final-reviews-open-questions):
dedicated worker hosts use Space-scoped `--read-only` keys, `prepare_worker`
checks access on the worker host within a 15-second end-to-end deadline, and
workers read via `capstan-ticket show` / `list` / `doc`.

### Future built-in backends (`linear`, `shortcut`)

Not built in this feature; fit the same structured `TicketBackend` interface by
translating tracker issue/doc bodies through `document.py` (or native rich-text
blocks) and mapping tracker states to Capstan statuses.

### CLI and skill updates

- **`capstan-ticket` read commands:**
  - `list [--json]`, `projects [--json]` (existing)
  - `show <id> [--json] [--check]`: default prints `document.render_ticket`;
    `--json` prints `TicketRecord` JSON.
  - `doc <design|decisions> [--feature-only] [--json]`: default prints
    `document.render_design` / `render_decisions`; `--json` prints
    `DesignRecord` / `DecisionsRecord` JSON.
- **`capstan-ticket` write commands:**
  - `feature-create`, `ticket-create`, `ticket-update`, `doc-set`, and new
    `doc-append <design|decisions>` all take `--format {markdown,json}`
    (default `markdown`). Markdown inputs parse through
    `document.parse_markdown` (rejecting frontmatter headers and unsupported
    syntax); JSON inputs deserialize directly into `Document`.
  - `status`, `close`, `init-space`, `init-project` remain deterministic CLI
    commands ([D-009](decisions.md#d-009--deterministic-capstan-ticket-write-subcommands)).
- **Skills and docs:**
  - `skills/capstan-architect/SKILL.md`, `capstan/README.md`, and
    `capstan/tickets.md` document the strict Markdown subset, `--json` /
    `--format json`, and `doc-append`.
  - `skills/capstan-hamster/SKILL.md` switches external-backend close-out from
    read-edit-`doc-set` to `doc-append` (recording each completed append in
    `<state>/hamster.md` so resume doesn't double-append), and fixes the
    quoted `capstan-ticket close` handoff sentence so
    `tests/test_capstan_handoff.py` pins both `cli.py` and the skill text.

## Tradeoffs

- **Strict Markdown subset vs. full CommonMark library:** Writing a focused
  parser for six block types keeps `capstan-tools` free of extra dependencies
  and lets Capstan reject ambiguous syntax instead of guessing, at the cost of
  requiring authors (and in-repo docs managed through `capstan-ticket`) to stay
  within the documented subset.
- **Native Anytype blocks vs. Markdown export:** Eliminates the lossy export
  and hand-rolled rebuilder and gives rich pages in the Anytype app, at the
  cost of failing closed if someone drops an unsupported block type (like an
  image or callout) onto a Capstan page in the app.
- **`repo-files` storing Markdown vs. JSON:** Keeps `design.md` and
  `decisions.md` readable on GitHub and in PR diffs (since they stay in the
  repo after merge) while guaranteeing exact round-trip through the shared
  parser/renderer, rather than trading readability for raw JSON files.
- **Plain `Document` for decisions vs. structured `DecisionEntry`:** Keeps one
  document model across tickets, designs, and decisions and makes `doc-append`
  work uniformly for both designs and decisions, at the cost that `--json` on
  `doc decisions` returns block documents rather than parsed `D-NNN` objects.
- **Append-only close-out vs. read-edit-replace:** Avoids rewriting whole
  documents and keeps Git diffs and Anytype edits minimal, at the cost that
  `doc-append` isn't idempotent on blind retry (Hamster tracks completion in
  `<state>/hamster.md`).

## Open questions

1. **Read-only key `POST /search` and cross-node CRDT sync (deferred per
   [D-011](decisions.md#d-011--answers-to-the-final-reviews-open-questions)):**
   Verify once a second worker-only node (such as `mac-mini`) has `anytype-cli`
   and a read-only Space key.
2. **Edge whitespace outside paragraphs on Anytype.** Anytype moves spaces at
   the edges of inline code outside the backticks, so `` `# ` `` reads back as
   `` `#` ``. Paragraphs and table cells are stripped
   ([D-017](decisions.md#d-017--normalize-anytypes-own-serialization-on-read)),
   but a list item, quote, or heading ending that way keeps a trailing space.
   It reads without error and is stable on rewrite. Stripping those too would
   be the consistent choice.
3. **Inline re-serialization on Anytype.** Besides escaping, links inside bold
   spans come back split into separate bold pieces. Stable across cycles;
   not checked in the Anytype app.
4. **`doc decisions` on a missing feature differs by backend.** Without
   `--feature-only`, `repo-files` returns the project decisions and exits 0
   when `docs/designs/<feature>` doesn't exist; `anytype` raises
   `BackendError`.
5. **GFM table alignment.** The parser refuses `| :--- | ---: |` separators.
   It fails closed with a line-numbered error, matching the documented subset.
6. **Small authoring rough edges seen in QA.** `doc-append decisions` with an
   empty document creates an empty decisions document. `ticket-create --title`
   with a body starting with a different `# ` heading keeps both headings. A
   hand-authored ticket with a paragraph before its title heading shows
   different titles in `list` and `show`. A design stored without a level-1
   heading gains one on read.

## Supporting documents

- [Ticket backends decisions](decisions.md)
- [Capstan design](../capstan/design.md)
- [Capstan decisions](../capstan/decisions.md)
- [Capstan ticket schema](../../../capstan/tickets.md)
