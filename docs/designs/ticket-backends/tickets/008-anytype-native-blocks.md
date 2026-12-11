---
id: "008"
status: planned
depends_on: ["007"]
blockers: []
os: linux
workload: light
---

# 008 — Translate Anytype v2 native blocks directly and drop the Markdown rebuilder

## Outcome

The `anytype` backend reads and writes native Anytype v2 `anyblock` JSON
directly for all six Capstan block types, deletes the Markdown export and
hand-rolled Markdown rebuilder completely, fixes the 404 when replacing bodies
containing indented child blocks, implements `doc_append` as a single
`insert_blocks` PATCH without reading existing blocks, and fails closed on
unsupported Anytype block types—verified live against `Capstan Test` on
`agent-node` with sanitized fixtures captured from the real daemon.

## Scope

Included:

- Delete all `format=md` reads, `insert_blocks(markdown=...)` writes, the
  temporary bridge from ticket `007`, and the entire Markdown rebuilder
  (`export_chunks`, `render_chunks`, `restore_code_languages`,
  `clean_markdown`, and obsolete `decisions_markdown.json` /
  `ticket_markdown.json` fixtures).
- Implement native Anytype v2 `anyblock` <-> `document.Document` translation:
  - `heading` (1–4) <-> `heading_1`..`heading_4` (accepting `header_4` alias on
    read)
  - `paragraph` <-> `paragraph`
  - `list` (`bullet`, `ordered`, `task`) + recursive `ListItem.children` <->
    preorder `bulleted_list_item`, `numbered_list_item`, `checkbox` (with
    `checked`) using `indent` on read and `relative_indent` on `insert_blocks`
  - `code` <-> `code` (`language`, `text`)
  - `quote` <-> `quote`
  - `table` <-> `table` (`rows` with `is_header` and cell text; fail closed on
    headerless tables or non-text cell blocks)
- Single GET per object read (`GET /v2/spaces/{space_id}/objects/{object_id}`
  default `format=anyblock`) returning both properties and blocks.
- Fail closed on read with a `BackendError` naming the object, block ID, and
  block type when an Anytype page contains an unsupported block type (such as
  `image`, `callout`, `toggle`, `bookmark`, `divider`, `embed`) or an indented
  block whose parent isn't a list item (or whose `indent` skips a level).
- Fix Final Review 2 failure: `replace_body_ops` emits `delete_block`
  (`recursive: true`) **only for top-level blocks** (`block.get("indent", 0) ==
  0`), followed by `insert_blocks` op(s) chunked at most 256 blocks per op
  (Anytype v2's per-op limit).
- Implement `doc_append` as a single `PATCH` with `insert_blocks` (`blocks`
  chunked at <=256, omitting `after`/`before`/`inside` so Anytype appends at
  the end without reading or rewriting existing blocks). Create and link the
  feature `Decisions` object if `doc_append(..., "decisions", ...)` runs before
  one exists.
- Live verification on `agent-node` against `Capstan Test` (ONLY `Capstan
  Test`—never touch `Personal`, `Maple`, or the unnamed Space; never print,
  log, or copy `~/.config/capstan/anytype.yaml` or its API key; delete test
  objects created during verification afterward).
- Capture sanitized `anyblock` JSON fixtures from the live daemon (including a
  document with nested lists / indented child blocks, checkboxes, code blocks
  with languages, quotes, headings, and a table) into `tests/fixtures/anytype/`
  and test against them in `tests/test_capstan_anytype.py`.

Out of scope:

- Any change to the four Anytype Types or property schema from `D-004` /
  `init-space` (existing `Capstan Test` types stay unchanged).
- Read-only `POST /search` or cross-node CRDT sync verification (deferred per
  `D-011`).
- Skill and reference doc updates (ticket `009`).

## Dependencies and decisions

- Depends on `007`.
- Follows [design.md](../design.md) ("`anytype`" and "Open questions") and
  [D-010](../decisions.md#d-010--use-the-v2-http-api-for-space-scoped-keys),
  [D-013](../decisions.md#d-013--native-anytype-v2-blocks-with-fail-closed-reads),
  [D-015](../decisions.md#d-015--plain-block-document-for-decisions-and-append-only-close-out).

## Implementation plan

1. Verify live Anytype v2 `anyblock` behavior on `Capstan Test` (`127.0.0.1:31012`)
   for: empty-object default blocks, `insert_blocks` with `blocks` and
   `relative_indent`, `heading_1..4`, `paragraph`, nested `bulleted_list_item`
   / `numbered_list_item` / `checkbox` (`checked`), child `paragraph`/`code`/
   `quote` under list items, `code` with and without `language`, `quote`,
   `table`, top-level-only `delete_block(recursive=True)` when children exist,
   and `insert_blocks` append at document end. Clean up created test objects.
2. Replace `anytype.py`'s Markdown export, rebuilder, and markdown-based
   writes with native `blocks_to_document` and `document_to_anyblocks`
   translators, single-GET object reads, top-level-only recursive deletes, and
   append-only `doc_append` with 256-block chunking.
3. Capture sanitized `anyblock` responses from the live daemon into
   `tests/fixtures/anytype/` and remove the obsolete `*_markdown.json`
   fixtures.
4. Update `tests/test_capstan_anytype.py` with unit tests covering all six
   block types, nested lists and indented child blocks, top-level-only
   recursive delete against a real indented-block fixture, `doc_append`
   emitting only `insert_blocks` (no GET/delete of existing blocks), >256-block
   chunking, fail-closed errors naming object/block ID/type on unsupported
   Anytype blocks and invalid indent parents, and API key redaction.
5. Run a live end-to-end smoke round-trip in `Capstan Test` (`feature-create`,
   `ticket-create`, `doc-set` replacing a body containing indented blocks,
   `doc-append` on `design` and `decisions`, `show`, `doc`, `doc --json`,
   `close`), verify exact `Document` equality on read-back, and clean up the
   temporary objects.

## Acceptance criteria

- [ ] `capstan/lib/backends/anytype.py` contains no `format=md` requests, no
      `insert_blocks` with `"markdown"`, and none of the old Markdown rebuilder
      functions (`export_chunks`, `render_chunks`, `restore_code_languages`,
      `clean_markdown`).
- [ ] All six Capstan block types—including nested lists, checkboxes, code
      blocks with languages, quotes, headings 1–4, tables, and indented child
      blocks—round-trip losslessly through `anytype.py` against real sanitized
      `anyblock` fixtures AND live `Capstan Test` on `agent-node`.
- [ ] Replacing a body that contains indented child blocks (`doc-set` and
      `ticket-update --body-file`) emits `delete_block` (`recursive: true`)
      only for `indent == 0` blocks, tested both against a real fixture with
      indented blocks and live against `Capstan Test` (no 404).
- [ ] `doc_append` sends only `insert_blocks` PATCH op(s) without reading or
      deleting existing blocks (except creating/linking `Decisions` when absent),
      and appends cleanly in live `Capstan Test`.
- [ ] Reading an Anytype object with an unsupported block type (e.g. `image`,
      `callout`, `toggle`) or invalid indent parenting raises `BackendError`
      naming the object, block ID, and block type.
- [ ] No API key or `~/.config/capstan/anytype.yaml` contents appear in git
      diff, fixtures, or command output; live verification only touched
      `Capstan Test` and cleaned up its test objects.
- [ ] Full test suite passes inside `nix develop`, code is clean and readable
      to a maintainer, one concern per commit.

## Validation plan

Run on `agent-node` (`os: linux`) inside `nix develop`:

- `nix develop -c python3 -m unittest tests/test_capstan_anytype.py`
- Live smoke round-trip against `Capstan Test` on `127.0.0.1:31012` exercising
  all six block types, indented-block replacement (`doc-set` / `ticket-update`),
  and `doc-append`, followed by cleanup of created test objects.
- `nix develop -c python3 -m unittest discover -s tests`

## Results

Not started.
