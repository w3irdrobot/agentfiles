---
id: "006"
status: planned
depends_on: ["005"]
blockers: []
os: any
workload: light
---

# 006 — Add structured document model, strict Markdown-subset parser, and Markdown renderer

## Outcome

Capstan has one JSON-serializable structured document and record model
(`capstan/lib/document.py`) using only Python stdlib + PyYAML, with a strict
Markdown-subset parser and a one-way Markdown renderer that round-trips every
representable document (`parse_markdown(render_markdown(doc)) == doc`) and
parses every existing design, decision log, and ticket in this repository.

## Scope

Included:

- Typed block dataclasses and `Document` container with `to_dict()` /
  `from_dict()` JSON serialization and validation (`DocumentError`):
  - `HeadingBlock(level: int, text: str)` (`level` in `1..4`)
  - `ParagraphBlock(text: str)`
  - `ListBlock(style: str, items: list[ListItem])` (`style` in
    `("bullet", "ordered", "task")`; `ListItem(text, checked=None, children=())`
    where `checked` is `bool` iff `style == "task"` and `children` holds
    nested `list`, `paragraph`, `code`, or `quote` blocks)
  - `CodeBlock(language: str, text: str)`
  - `QuoteBlock(text: str)`
  - `TableBlock(headers: list[str], rows: list[list[str]])` (every row matches
    `len(headers)`, at least one header column)
- Domain records with `to_dict()` / `from_dict()`:
  - `TicketRecord` (`id`, `title`, `status`, `depends_on`, `blockers`, `os`,
    `workload`, `preserve_commits`, `body: Document`)
  - `DesignRecord` (`feature`, `title`, `status`, `body: Document`)
  - `DecisionsRecord` (`feature`, `project: Document | None`,
    `project_source: str | None`, `feature_doc: Document | None`,
    `feature_source: str | None`)
- Strict Markdown-subset parser (`parse_markdown(text) -> Document`):
  - Accepts ATX headings `# `..`#### `, paragraphs (contiguous plain lines
    joined with spaces), unordered (`- ` / `* `), ordered (`1. `, ...), and
    task (`- [ ] `, `- [x] `, `- [X] `) lists with wrapped continuation lines
    and indented nested child blocks (`list`, `paragraph`, `code`, `quote`),
    backtick-fenced code blocks (3+ backticks, optional language, matching
    closing fence), blockquotes (`> ` lines joined with spaces), and pipe
    tables (`| ... |` + separator row + matching-width rows, supporting `\|`).
  - Rejects with a line-numbered `DocumentError`: leading YAML frontmatter
    (`---` as first non-empty line, including after blank lines or a UTF-8
    BOM), headings deeper than `####`, setext headings, horizontal rules
    (`---`, `***`, `___`), indented top-level code blocks, unclosed or tilde
    fences, raw HTML blocks, reference link definitions, malformed tables, and
    headings or tables nested inside list items.
  - Coalesces adjacent same-style lists at the same nesting level so every
    parsed `Document` is canonical.
- One-way Markdown renderer (`render_markdown(doc) -> str`, plus
  `render_ticket(record)`, `render_design(record)`, and
  `render_decisions(record, feature_only=False)`):
  - Uses a longer backtick fence when a `CodeBlock.text` contains ```` ``` ````.
  - Escapes literal `|` inside table cells as `\|`.
- Comprehensive unit tests in `tests/test_capstan_document.py`.

Out of scope:

- Wiring `backends/base.py`, `repo_files.py`, `anytype.py`, or `cli.py`
  (tickets `007` and `008`).
- Adding any third-party Markdown dependency.

## Dependencies and decisions

- Depends on `005` (`done`).
- Follows [design.md](../design.md) ("Structured document and record model" and
  "Boundaries and trust") and
  [D-012](../decisions.md#d-012--structured-internal-document-model-across-all-backends),
  [D-015](../decisions.md#d-015--plain-block-document-for-decisions-and-append-only-close-out).

## Implementation plan

1. Create `capstan/lib/document.py` (proposed) with `DocumentError`, the six
   block types, `ListItem`, `Document`, `TicketRecord`, `DesignRecord`,
   `DecisionsRecord`, `to_dict`/`from_dict` validation, `parse_markdown`,
   `render_markdown`, `render_ticket`, `render_design`, and `render_decisions`.
2. Reuse `ticket_files.frontmatter_line` (or shared YAML line rendering) in
   `render_ticket` so frontmatter output stays identical to existing ticket
   files.
3. Add `tests/test_capstan_document.py` (proposed) covering:
   - Every block type, inline formatting passthrough, nested lists, indented
     child paragraphs/code/quotes inside list items, wrapped list-item
     continuations, code blocks containing triple backticks, and tables with
     escaped pipes.
   - Round-trip invariant `parse_markdown(render_markdown(doc)) == doc` and
     JSON round-trip `from_dict(to_dict())` for `Document` and all three
     records.
   - Rejection tests for every out-of-subset construct, explicitly including
     leading `---` after a blank line and after a UTF-8 BOM (`\ufeff`).
   - Corpus test parsing every real Markdown file under `docs/designs/` in
     this repository (stripping YAML frontmatter + leading `# Title` on ticket
     files first) and asserting `parse_markdown(render_markdown(doc)) == doc`
     on every one.

## Acceptance criteria

- [ ] `capstan/lib/document.py` defines `Document`, all six block types,
      `TicketRecord`, `DesignRecord`, `DecisionsRecord`, `parse_markdown`,
      `render_markdown`, `render_ticket`, `render_design`, and
      `render_decisions` using only Python stdlib and PyYAML.
- [ ] `parse_markdown(render_markdown(doc)) == doc` passes for documents
      exercising every block type, nested lists with child blocks, code fences
      containing ```` ``` ````, and tables with `\|`.
- [ ] `parse_markdown` rejects leading `---` on line 1, after leading blank
      lines, and after a UTF-8 BOM (`\ufeff`), as well as `#####` headings,
      setext headings, horizontal rules, top-level 4-space indented code,
      unclosed/tilde fences, raw HTML blocks, reference links, and malformed
      tables.
- [ ] A test in `tests/test_capstan_document.py` parses every `.md` file under
      `docs/designs/` in this repo and verifies each round-trips identically
      through `render_markdown` and `parse_markdown`.
- [ ] Full test suite passes inside `nix develop`, code is clean and readable
      to a maintainer, one concern per commit.

## Validation plan

Run inside `nix develop`:

- `nix develop -c python3 -m unittest tests/test_capstan_document.py`
- `nix develop -c python3 -m unittest discover -s tests`

## Results

Not started.
