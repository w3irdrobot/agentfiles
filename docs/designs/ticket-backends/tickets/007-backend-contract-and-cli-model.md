---
id: "007"
status: planned
depends_on: ["006"]
blockers: []
os: any
workload: light
---

# 007 — Switch backend interface, `repo-files`, and `capstan-ticket` CLI to the structured model

## Outcome

`TicketBackend` speaks only structured records and `Document` objects (no raw
Markdown or YAML frontmatter across the backend boundary); `repo-files` reads
and writes strict-subset Markdown files through `document.py` and implements
`doc_append`; and `capstan-ticket` renders text uniformly through `document.py`,
supports `--json` on `show` and `doc`, accepts `--format markdown|json` on all
write commands, and gains `doc-append`.

## Scope

Included:

- Update `capstan/lib/backends/base.py`:
  - Replace `read_ticket -> str` with `read_ticket -> document.TicketRecord`.
  - Replace `read_doc -> str` with `read_design -> document.DesignRecord` and
    `read_decisions(..., feature_only=False) -> document.DecisionsRecord`.
  - Update `feature_create`, `ticket_create`, `ticket_update`, and `doc_set` to
    accept `document.Document` / `document.TicketRecord` (no raw Markdown
    strings); add `doc_append(repo_key, feature, kind, doc)`.
  - Remove `TicketBackend.validate_body` and `tickets.body_starts_with_frontmatter`
    if unused (frontmatter rejection now lives in `document.parse_markdown`).
- Update `capstan/lib/backends/repo_files.py`:
  - Read ticket, design, and decisions files into structured records using
    `document.parse_markdown` (extracting the ticket's leading `# <title>` into
    `TicketRecord.title`, leaving body sections in `TicketRecord.body`).
  - Fix Final Review 2 finding: `read_decisions(..., feature_only=True)` raises
    `BackendError` when the feature directory (`docs/designs/<feature>`) does
    not exist (matching `anytype`); when the feature exists without a
    `decisions.md`, `feature_doc` is `None`.
  - Write tickets and docs via `document.render_markdown` / `render_ticket`.
  - Implement `doc_append`: append `render_markdown(doc)` onto an existing
    `design.md` or `decisions.md` separated by a blank line (preserving
    untouched lines above it so Git close-out diffs stay minimal), or create
    `decisions.md` if the feature exists without one; fail if `design.md` or
    the feature directory is missing.
- Update `capstan/lib/cli.py` (`capstan-ticket`):
  - `show <id> [--json] [--check]`: print `document.render_ticket(record)` by
    default or `json.dumps(record.to_dict(), indent=2)` with `--json`.
  - `doc <design|decisions> [--feature-only] [--json]`: print
    `document.render_design` / `render_decisions` by default or model JSON with
    `--json`. Raise `BackendError` if `doc decisions` (without
    `--feature-only`) has neither project nor feature decisions.
  - Add `--format {markdown,json}` (default `markdown`) to `feature-create`,
    `ticket-create`, `ticket-update`, `doc-set`, and new
    `doc-append <design|decisions> --file <path|->`. Parse Markdown with
    `document.parse_markdown` (wrapping `DocumentError` in `BackendError`) or
    JSON with `document.Document.from_dict`.
  - Map `DocumentError` in `cli.main()` error handling cleanly.
- Bridge `capstan/lib/backends/anytype.py` minimally so it conforms to the new
  `TicketBackend` method signatures and keeps existing tests passing until
  ticket `008` replaces its body read/write path with native Anytype v2 blocks.
- Update `tests/test_capstan_backends.py`, `tests/test_capstan_ticket_cli.py`,
  and `tests/test_capstan_anytype.py` for the structured interface.

Out of scope:

- Rewriting `anytype.py` to native v2 blocks, deleting the Markdown rebuilder,
  or fixing Anytype's indented-block recursive delete 404 (ticket `008`).
- Updating skills and user docs (ticket `009`).

## Dependencies and decisions

- Depends on `006`.
- Follows [design.md](../design.md) ("Built-in backend interface",
  "`repo-files`", "CLI and skill updates") and
  [D-012](../decisions.md#d-012--structured-internal-document-model-across-all-backends),
  [D-014](../decisions.md#d-014--repo-files-stores-strict-subset-markdown),
  [D-015](../decisions.md#d-015--plain-block-document-for-decisions-and-append-only-close-out).

## Implementation plan

1. Update `capstan/lib/backends/base.py` to the structured `TicketBackend`
   signatures (`read_ticket`, `read_design`, `read_decisions`, `feature_create`,
   `ticket_create`, `ticket_update`, `doc_set`, `doc_append`).
2. Update `capstan/lib/backends/repo_files.py` to parse and render through
   `document.py`, implement `doc_append`, and raise `BackendError` in
   `read_decisions(..., feature_only=True)` when the feature directory is
   missing.
3. Update `capstan/lib/cli.py` for `--json` on `show` and `doc`, `--format
   markdown|json` on write commands, and the `doc-append` subcommand; keep
   `capstan-plan`, `capstan-dispatch`, `capstan-merge`, and `capstan-handoff`
   working unchanged.
4. Keep `capstan/lib/backends/anytype.py` conforming to the new `TicketBackend`
   signatures with a small temporary bridge over `document.py` (replaced in
   `008`).
5. Update and add unit tests in `tests/test_capstan_backends.py`,
   `tests/test_capstan_ticket_cli.py`, and `tests/test_capstan_anytype.py`.

## Acceptance criteria

- [ ] No method on `TicketBackend` (`capstan/lib/backends/base.py`) accepts or
      returns raw Markdown strings or YAML frontmatter.
- [ ] `capstan-ticket show --json` and `capstan-ticket doc <design|decisions>
      --json` emit valid JSON matching `TicketRecord`, `DesignRecord`, and
      `DecisionsRecord`; default output renders through `document.py`.
- [ ] `feature-create`, `ticket-create`, `ticket-update`, `doc-set`, and
      `doc-append` accept both strict-subset Markdown (`--format markdown`,
      default) and model JSON (`--format json`), and reject leading frontmatter
      (including after a blank line or UTF-8 BOM) and unsupported Markdown.
- [ ] `repo-files` `doc decisions --feature-only` raises `BackendError` (CLI
      exits non-zero) when the feature directory doesn't exist, and
      `doc-append` appends cleanly to `design.md` and `decisions.md` without
      rewriting untouched paragraphs above the append point.
- [ ] Full test suite passes inside `nix develop`, code is clean and readable
      to a maintainer, one concern per commit.

## Validation plan

Run inside `nix develop`:

- `nix develop -c python3 -m unittest tests/test_capstan_backends.py tests/test_capstan_ticket_cli.py tests/test_capstan_anytype.py`
- `nix develop -c python3 -m unittest discover -s tests`

## Results

Not started.
