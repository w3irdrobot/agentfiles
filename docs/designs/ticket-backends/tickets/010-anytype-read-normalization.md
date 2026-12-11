---
id: "010"
status: planned
depends_on: ["009"]
blockers: []
os: linux
workload: light
---

# 010 — Normalize Anytype read-back and fix the third final review's findings

## Outcome

Every page `capstan-ticket` writes to Anytype reads back through
`capstan-ticket`, including tables with blank trailing cells, paragraphs that
end in spaced inline code, and pages with empty paragraphs from app edits, per
[D-017](../decisions.md#d-017--normalize-anytypes-own-serialization-on-read).
The docs match the CLI's frontmatter refusal and Anytype's inline escaping.

## Scope

Included:

1. **Tables.** `_table_from_anyblock` (`capstan/lib/backends/anytype.py`)
   takes the expected width from `block["columns"]` when present (a non-empty
   list), treats a row without `cells` as `[]`, and right-pads rows with `""`
   to that width. It still fails closed on non-list `cells`, non-text cells,
   and rows with more cells than columns.
2. **Paragraph whitespace.** `_non_list_from_anyblock` strips paragraph text,
   as table cells already are.
3. **Empty paragraphs.** Reading skips a paragraph block whose text is absent
   or empty after stripping.
4. **Tests.** `AnytypeStub.materialize_block` mirrors the live behavior
   (trailing empty cells trimmed, `cells` omitted for all-empty rows, spaces
   moved out of inline code edges). Add a sanitized live fixture with a
   trailing-empty-cell row, an all-empty row, a paragraph ending in
   `` `# ` ``, and an empty paragraph, and unit tests for each case plus the
   fail-closed shapes.
5. **Docs.**
   - `skills/capstan-architect/SKILL.md` and
     `skills/capstan-architect/references/templates.md`: all five body-writing
     commands (`feature-create`, `ticket-create`, `ticket-update`, `doc-set`,
     `doc-append`) refuse a body whose first non-empty line is `---`,
     including after a UTF-8 BOM. Say "HTML blocks", not "raw HTML".
   - `capstan/README.md`: one line that Anytype re-serializes inline Markdown
     on read (escapes such as `\<feature>`, `__init__` becoming `**init**`),
     renders the same, and is stable on later cycles; and that empty
     paragraphs and trimmed table cells are normalized (D-017).

Excluded:

- Undoing Anytype's inline Markdown escaping.
- Changing `repo-files` behavior, or `doc decisions` without `--feature-only`
  on a missing feature.
- GFM table alignment syntax (`:---`), which stays refused.

## Validation

1. On `agent-node` against `Capstan Test` only (never print or copy
   `~/.config/capstan/anytype.yaml` or its key; delete every object created):
   write a design containing `| a | b | c |` / `| --- | --- | --- |` /
   `| x | y | |` and `| | | |`, a paragraph `Headings start with` followed by
   inline code `` `# ` ``, then read it back with `capstan-ticket doc design`
   and `--json` and confirm it succeeds with the blank cells kept.
2. Add an empty paragraph to a Capstan Test page through the v2 API (as the
   app would), and confirm the page still reads.
3. `nix develop -c python3 -m unittest discover -s tests -v </dev/null`.

## Acceptance criteria

- The live writes above read back without error, and tables keep their full
  width with `""` in the trimmed cells.
- Unit tests cover each normalization and each fail-closed table shape.
- The Architect skill, its template, and the README say what the CLI does.
- The suite passes under `nix develop`.
