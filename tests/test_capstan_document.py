"""Structured document serialization and Capstan's Markdown subset."""

import json
from pathlib import Path
import sys
from textwrap import dedent
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "capstan/lib"))
from document import (  # noqa: E402
    CodeBlock,
    DecisionsRecord,
    DesignRecord,
    Document,
    DocumentError,
    HeadingBlock,
    ListBlock,
    ListItem,
    ParagraphBlock,
    QuoteBlock,
    TableBlock,
    TicketRecord,
    parse_markdown,
    render_decisions,
    render_design,
    render_markdown,
    render_ticket,
)
import ticket_files  # noqa: E402


class MarkdownTests(unittest.TestCase):
    def assert_round_trip(self, doc):
        self.assertEqual(parse_markdown(render_markdown(doc)), doc)

    def test_parses_all_blocks_and_keeps_inline_markup(self):
        text = dedent(r"""
            # Design
            ## Details
            ### Implementation

            A **bold**, *slanted*, and ~~deleted~~ word.
            See `a()` and [the plan](plan.md).

            * a bullet
            * another bullet

            1. first
            2. second

            - [ ] open
            - [x] done
            - [X] also done

            ````
            ```sh
            echo hi
            ```
            ````

            > top-level quote
            > continued

            | Key | Value |
            | --- | --- |
            | `a\|b` | escaped \| pipe |
        """).lstrip("\n")
        expected = Document([
            HeadingBlock(1, "Design"),
            HeadingBlock(2, "Details"),
            HeadingBlock(3, "Implementation"),
            ParagraphBlock("A **bold**, *slanted*, and ~~deleted~~ word. "
                           "See `a()` and [the plan](plan.md)."),
            ListBlock("bullet", [ListItem("a bullet"), ListItem("another bullet")]),
            ListBlock("ordered", [ListItem("first"), ListItem("second")]),
            ListBlock("task", [
                ListItem("open", checked=False),
                ListItem("done", checked=True),
                ListItem("also done", checked=True),
            ]),
            CodeBlock("", "```sh\necho hi\n```"),
            QuoteBlock("top-level quote continued"),
            TableBlock(["Key", "Value"], [["`a|b`", "escaped | pipe"]]),
        ])
        self.assertEqual(parse_markdown(text), expected)
        self.assert_round_trip(expected)
        self.assertEqual(Document.from_dict(json.loads(json.dumps(expected.to_dict()))), expected)

    def test_parses_nested_blocks_inside_list_items(self):
        text = dedent(r"""
            - parent
              with a wrapped line

              A child paragraph.
              It also wraps.

              > a child quote
              > on two lines

              ```sh
              echo child
              ```

              * child bullet
                1. grandchild ordered item
                2. another ordered item

            * a second parent
        """).lstrip("\n")
        children = (
            ParagraphBlock("A child paragraph. It also wraps."),
            QuoteBlock("a child quote on two lines"),
            CodeBlock("sh", "echo child"),
            ListBlock("bullet", [
                ListItem("child bullet", children=(
                    ListBlock("ordered", [
                        ListItem("grandchild ordered item"),
                        ListItem("another ordered item"),
                    ]),
                )),
            ]),
        )
        expected = Document([
            ListBlock("bullet", [
                ListItem("parent with a wrapped line", children=children),
                ListItem("a second parent"),
            ]),
        ])
        self.assertEqual(parse_markdown(text), expected)
        self.assert_round_trip(expected)

    def test_wrapped_list_item_can_continue_at_the_marker_column(self):
        doc = parse_markdown("- An item\ncontinued here.\n\nA separate paragraph.\n")
        self.assertEqual(doc.blocks, [
            ListBlock("bullet", [ListItem("An item continued here.")]),
            ParagraphBlock("A separate paragraph."),
        ])

    def test_adjacent_lists_coalesce_inside_an_item(self):
        doc = parse_markdown("- Parent\n  - First child\n\n  * Second child\n")
        items = [ListItem("First child"), ListItem("Second child")]
        self.assertEqual(doc.blocks, [
            ListBlock("bullet", [ListItem("Parent", children=(ListBlock("bullet", items),))]),
        ])
        self.assert_round_trip(doc)

    def test_rejects_mixed_indentation_between_child_blocks(self):
        cases = (
            ("- Parent\n\n    First paragraph\n\n  Second paragraph\n", 5, 4, 2),
            ("- Parent\n    - First child\n  - Second child\n", 3, 4, 2),
            ("- Parent\n    > First quote\n  > Second quote\n", 3, 4, 2),
            ("- Parent\n\n  First paragraph\n\n      Second paragraph\n", 5, 2, 6),
        )
        for text, line, expected, actual in cases:
            with self.subTest(text=text):
                message = (
                    rf"line {line}: mixed list child indentation "
                    rf"\(expected {expected} spaces, got {actual}\)"
                )
                with self.assertRaisesRegex(DocumentError, message):
                    parse_markdown(text)

    def test_consistent_child_indentation_can_exceed_the_marker_width(self):
        text = "- Parent\n\n    Child paragraph\n\n    > Child quote\n\n- Sibling\n"
        children = (ParagraphBlock("Child paragraph"), QuoteBlock("Child quote"))
        expected = Document([
            ListBlock("bullet", [ListItem("Parent", children=children), ListItem("Sibling")]),
        ])
        self.assertEqual(parse_markdown(text), expected)
        self.assert_round_trip(expected)

    def test_bullet_marker_preserves_text_that_looks_like_task_or_rule(self):
        doc = Document([ListBlock("bullet", [ListItem("[x] literal"), ListItem("---")])])
        self.assertEqual(render_markdown(doc), "* [x] literal\n* ---\n")
        self.assert_round_trip(doc)

    def test_empty_bullet_text_can_have_children(self):
        doc = Document([ListBlock("bullet", [ListItem("", children=(QuoteBlock("A quote"),))])])
        self.assert_round_trip(doc)

    def test_leading_inline_code_span_is_plain_text(self):
        doc = Document([ParagraphBlock("```inline``` code stays inline.")])
        self.assert_round_trip(doc)

    def test_code_preserves_blank_lines_spaces_and_longer_backtick_runs(self):
        code = "\n    inside\n````\n  \n"
        doc = Document([ListBlock("ordered", [ListItem("Example", children=(
            CodeBlock("sh", code),
            CodeBlock("", ""),
        ))])])
        self.assertIn("   `````sh\n", render_markdown(doc))
        self.assert_round_trip(doc)

    def test_table_preserves_empty_cells_and_backslashes(self):
        doc = Document([TableBlock([""], [[r"\|"], ["path\\"], ["|"]])])
        self.assertIn(r"| \| |", render_markdown(doc))
        self.assert_round_trip(doc)

    def test_empty_body_is_an_empty_document(self):
        doc = Document([])
        self.assertEqual(parse_markdown("\ufeff\n \t\n"), doc)
        self.assertEqual(render_markdown(doc), "")
        self.assert_round_trip(doc)

    def test_rejects_frontmatter_at_first_nonempty_line(self):
        for lead, line in (("", 1), ("\n \n", 3), ("\ufeff", 1), ("\ufeff\n", 2)):
            with self.subTest(lead=lead):
                with self.assertRaisesRegex(DocumentError, rf"line {line}: .*frontmatter"):
                    parse_markdown(lead + "---\nstatus: planned\n---\n")

    def test_rejects_unsupported_blocks_at_their_source_lines(self):
        cases = (
            ("Title\n#### Too deep\n", 2, "headings"),
            ("Title\n##### Too deep\n", 2, "headings"),
            ("Title\n=====\n", 2, "setext"),
            ("Title\n--\n", 2, "setext"),
            ("Text\n---\n", 2, "horizontal rule"),
            ("\n***\n", 2, "horizontal rule"),
            ("\n___\n", 2, "horizontal rule"),
            ("\n    x = 1\n", 2, "indented code"),
            ("\n\tx = 1\n", 2, "indented code"),
            ("\n```sh\necho hi\n", 2, "unclosed"),
            ("\n````\n```\n", 2, "unclosed"),
            ("\n~~~sh\necho hi\n~~~\n", 2, "tilde"),
            ("\n<div>HTML</div>\n", 2, "HTML"),
            ("\n<!-- comment -->\n", 2, "HTML"),
            ("\n<widget data-test='x' />\n", 2, "HTML"),
            ("\n[ref]: /path\n", 2, "reference"),
            ("\n[^note]: Explanation\n", 2, "reference"),
            ("\n+ item\n", 2, "list marker"),
            ("\n1) item\n", 2, "list marker"),
            ("- Parent\n  # Heading\n", 2, "inside list items"),
            ("- Parent\n  | Header |\n  | --- |\n", 2, "inside list items"),
        )
        for text, line, reason in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(DocumentError, rf"line {line}: .*{reason}"):
                    parse_markdown(text)

    def test_rejects_malformed_tables(self):
        cases = (
            ("| Missing end\n| --- |\n", 1),
            ("|\n| --- |\n", 1),
            ("| Header |\n", 1),
            ("| Header |\n| Not a separator |\n", 2),
            ("| Header |\n| --- | --- |\n", 2),
            ("| Header |\n| --- |\n| Too | wide |\n", 3),
            ("| Header |\n| --- |\n| Unclosed\n", 3),
            ("A | B\n--- | ---\n", 2),
        )
        for text, line in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(DocumentError, rf"line {line}: .*table"):
                    parse_markdown(text)

    def test_existing_design_corpus_round_trips(self):
        corpus = sorted((ROOT / "docs/designs").rglob("*.md"))
        self.assertTrue(corpus)
        for path in corpus:
            with self.subTest(path=path.relative_to(ROOT)):
                text = path.read_text(encoding="utf-8")
                if ticket_files.TICKET_FILE.fullmatch(path.name) and text.startswith("---\n"):
                    _, lines = ticket_files.parse_frontmatter(text, path)
                    title, _, text = "\n".join(lines).lstrip("\n").partition("\n")
                    self.assertTrue(title.startswith("# "), title)
                self.assert_round_trip(parse_markdown(text))


class SerializationTests(unittest.TestCase):
    def test_list_items_use_json_arrays_and_task_booleans(self):
        data = {
            "blocks": [{
                "type": "list",
                "style": "task",
                "items": [{
                    "text": "Task",
                    "checked": False,
                    "children": [{"type": "quote", "text": "Context"}],
                }],
            }],
        }
        doc = Document([ListBlock("task", [
            ListItem("Task", checked=False, children=(QuoteBlock("Context"),)),
        ])])
        self.assertEqual(doc.to_dict(), data)
        self.assertEqual(Document.from_dict(data), doc)

    def test_invalid_document_data_raises_document_error(self):
        bad_blocks = (
            {"type": []},
            {"type": "image"},
            {"type": "heading", "level": 4, "text": "Too deep"},
            {"type": "heading", "level": 5, "text": "Too deep"},
            {"type": "heading", "level": True, "text": "Boolean"},
            {"type": "heading", "level": 1},
            {"type": "paragraph", "text": "two\nlines"},
            {"type": "paragraph", "text": "## Changes block kind"},
            {"type": "paragraph", "text": "Unknown field", "align": "center"},
            {"type": "list", "style": "custom", "items": [{"text": "Item"}]},
            {"type": "list", "style": "bullet", "items": []},
            {"type": "list", "style": "bullet", "items": [{"text": "Item", "checked": False}]},
            {"type": "list", "style": "task", "items": [{"text": "Item"}]},
            {"type": "list", "style": "task", "items": [{"text": "Item", "checked": 1}]},
            {
                "type": "list", "style": "bullet",
                "items": [{"text": "Item", "children": [
                    {"type": "heading", "level": 1, "text": "Invalid child"},
                ]}],
            },
            {"type": "code", "language": "two tags", "text": "hi"},
            {"type": "quote", "text": 8},
            {"type": "table", "headers": [], "rows": []},
            {"type": "table", "headers": ["A", "B"], "rows": [["C"]]},
            {"type": "table", "headers": ["A"], "rows": [[42]]},
        )
        for block in bad_blocks:
            with self.subTest(block=block):
                with self.assertRaises(DocumentError):
                    Document.from_dict({"blocks": [block]})

        with self.assertRaisesRegex(DocumentError, "blocks must be an array"):
            Document.from_dict({"blocks": {}})

    def test_ticket_metadata_and_body_round_trip_through_json(self):
        record = TicketRecord(
            id="001", title="Ship parser", status="planned", depends_on=["ENG-42"],
            blockers=["Waiting on: review"], os="any", workload="light",
            preserve_commits=False, body=Document([HeadingBlock(2, "Outcome")]),
        )
        data = json.loads(json.dumps(record.to_dict()))
        self.assertEqual(TicketRecord.from_dict(data), record)
        self.assertEqual(render_ticket(record), dedent("""\
            ---
            id: '001'
            status: planned
            depends_on: [ENG-42]
            blockers: ['Waiting on: review']
            os: any
            workload: light
            preserve_commits: false
            ---

            # Ship parser

            ## Outcome
        """))
        with self.assertRaisesRegex(DocumentError, "preserve_commits"):
            TicketRecord.from_dict({**data, "preserve_commits": 0})

    def test_ticket_body_with_its_own_title_renders_one_title(self):
        body = Document([HeadingBlock(1, "001 — Ship parser"), HeadingBlock(2, "Outcome")])
        record = TicketRecord(
            id="001", title="Ship parser", status="planned", depends_on=[], blockers=[],
            os="any", workload="heavy", preserve_commits=False, body=body,
        )
        self.assertEqual(render_ticket(record), dedent("""\
            ---
            id: '001'
            status: planned
            depends_on: []
            blockers: []
            os: any
            workload: heavy
            preserve_commits: false
            ---

            # 001 — Ship parser

            ## Outcome
        """))

    def test_design_record_keeps_status_and_renders_title_once(self):
        body = Document([HeadingBlock(1, "Document model"), ParagraphBlock("Overview")])
        record = DesignRecord("ticket-backends", "Document model", None, body)
        data = json.loads(json.dumps(record.to_dict()))
        self.assertEqual(DesignRecord.from_dict(data), record)
        self.assertEqual(render_design(record), "# Document model\n\nOverview\n")
        with self.assertRaisesRegex(DocumentError, "design status"):
            DesignRecord.from_dict({**data, "status": ["active"]})

    def test_design_renders_record_title_for_body_without_one(self):
        body = Document([HeadingBlock(2, "Details")])
        record = DesignRecord("ticket-backends", "Document model", "active", body)
        self.assertEqual(render_design(record), "# Document model\n\n## Details\n")

    def test_decisions_keep_sources_and_feature_only_uses_a_bare_body(self):
        project = Document([ParagraphBlock("Project choice.")])
        feature = Document([HeadingBlock(1, "Local decisions")])
        record = DecisionsRecord("ticket-backends", project, "docs/decisions.md", feature)
        data = json.loads(json.dumps(record.to_dict()))
        self.assertEqual(DecisionsRecord.from_dict(data), record)
        self.assertEqual(render_decisions(record), dedent("""\
            # Project decisions (docs/decisions.md)

            Project choice.

            # Feature decisions

            ## Local decisions
        """))
        self.assertEqual(render_decisions(record, feature_only=True), "# Local decisions\n")
        with self.assertRaisesRegex(DocumentError, "project_source"):
            DecisionsRecord.from_dict({**data, "project_source": 9})

    def test_decisions_headings_move_down_only_for_docs_with_their_own_title(self):
        titled = parse_markdown("# Keel decisions\n\n## D-001 — Choice\n\n### Detail\n")
        untitled = parse_markdown("## D-001 — Rule\n\nWhy.\n")
        record = DecisionsRecord("keel", untitled, "docs/decisions.md", titled, "keel.md")
        self.assertEqual(render_decisions(record), dedent("""\
            # Project decisions (docs/decisions.md)

            ## D-001 — Rule

            Why.

            # Feature decisions (keel.md)

            ## Keel decisions

            ### D-001 — Choice

            ### Detail
        """))
        self.assertEqual(render_decisions(record, feature_only=True),
                         render_markdown(titled))

    def test_missing_decisions_render_as_empty(self):
        record = DecisionsRecord("ticket-backends")
        self.assertEqual(DecisionsRecord.from_dict(record.to_dict()), record)
        self.assertEqual(render_decisions(record), "")
        self.assertEqual(render_decisions(record, feature_only=True), "")


if __name__ == "__main__":
    unittest.main()
