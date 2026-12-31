"""The Anytype backend against a local stub of the v2 HTTP API.

The stub's response shapes come from sanitized fixtures captured from the
real anytype-cli service on agent-node. It keeps state in memory so the
backend's bootstrap, CRUD, and read paths run end to end without a daemon.
"""

from contextlib import redirect_stderr, redirect_stdout
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import backends  # noqa: E402
import cli  # noqa: E402
import document  # noqa: E402
import fleet  # noqa: E402
import tickets  # noqa: E402
from backends import anytype  # noqa: E402


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "anytype"
SPACE_ID = "space-test"
SPACE_NAME = "Capstan Test"
API_KEY = "test-key"
REPO_KEY = "github.com/w3irdrobot/agentfiles"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


_INLINE_CODE_SPAN = re.compile(r"`([^`]*)`")


def move_spaces_out_of_inline_code(text):
    """Mirror how the live service moves spaces at inline-code edges."""

    def replace(match):
        inner = match.group(1)
        content = inner.strip(" ")
        if content == inner or not content:
            return match.group(0)
        leading_spaces = inner[:len(inner) - len(inner.lstrip(" "))]
        trailing_spaces = inner[len(inner.rstrip(" ")):]
        return f"{leading_spaces}`{content}`{trailing_spaces}"

    return _INLINE_CODE_SPAN.sub(replace, text)


class AnytypeStub:
    """Just enough of API v2 for the backend, shaped like the fixtures."""

    def __init__(self):
        self.properties = {}
        self.types = {}
        self.objects = {}
        self.counter = 0
        self.requests = []
        self.fail_next = None

    def new_id(self, prefix):
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def list_response(self, rows, query):
        limit = int(query.get("limit", ["25"])[0])
        offset = int(query.get("offset", ["0"])[0])
        return {
            "data": rows[offset:offset + limit],
            "total": len(rows),
            "offset": offset,
            "limit": limit,
            "has_more": offset + limit < len(rows),
        }

    def handle(self, method, path, query, body):
        self.requests.append((method, path, copy.deepcopy(query), copy.deepcopy(body)))
        if self.fail_next is not None:
            status, payload = self.fail_next
            self.fail_next = None
            return status, payload
        parts = [unquote(part) for part in path.split("/") if part]
        if parts[:2] != ["v2", "spaces"]:
            return 404, self.error("not_found", "no such route")
        if len(parts) == 2 and method == "GET":
            return 200, fixture("spaces.json")
        if len(parts) < 3 or parts[2] != SPACE_ID:
            return 404, self.error("not_found", "space not found")
        rest = parts[3:]
        if rest == ["properties"]:
            return self.properties_route(method, body)
        if rest[:1] == ["properties"] and len(rest) == 3 and rest[2] == "options":
            return self.options_route(rest[1], query)
        if rest == ["types"]:
            return self.types_route(method, body)
        if rest[:1] == ["types"] and len(rest) == 2:
            return self.type_route(method, rest[1], body)
        if rest == ["objects"]:
            return self.objects_route(method, body)
        if rest[:1] == ["objects"] and len(rest) == 2:
            return self.object_route(method, rest[1], query, body)
        if rest == ["search"] and method == "POST":
            return 200, self.search(body, query)
        return 404, self.error("not_found", "no such route")

    @staticmethod
    def error(code, message):
        return {"status": 400, "code": code, "message": message, "issues": []}

    def properties_route(self, method, body):
        if method == "GET":
            rows = [{"key": key, "name": value["name"], "format": value["format"]}
                    for key, value in sorted(self.properties.items())]
            return 200, self.list_response(rows, {})
        if method == "POST":
            key = body.get("key") or body["name"].lower().replace(" ", "_")
            if key in self.properties:
                return 400, self.error("validation_failed", "property key already exists")
            options = [option["name"] for option in body.get("options", [])]
            self.properties[key] = {"key": key, "name": body["name"],
                                    "format": body["format"], "options": options}
            created = {"options": [{"property": key, "name": name} for name in options]}
            return 201, {"id": self.new_id("property"), "key": key, "created": created}
        return 405, self.error("method", "not allowed")

    def options_route(self, key, query):
        prop = self.properties.get(key)
        if prop is None:
            return 404, self.error("not_found", "property not found")
        rows = [{"name": name} for name in sorted(prop["options"])]
        return 200, self.list_response(rows, query)

    def types_route(self, method, body):
        if method == "GET":
            rows = [{"key": key, "name": value["name"]}
                    for key, value in sorted(self.types.items())]
            return 200, self.list_response(rows, {})
        if method == "POST":
            key = body.get("api_key") or body["name"].lower().replace(" ", "_")
            if key in self.types:
                return 400, self.error("validation_failed", "type key already exists")
            definitions = [item["property"] for item in body.get("property_definitions", [])
                           if item.get("property")]
            self.types[key] = {"key": key, "name": body["name"],
                               "plural_name": body.get("plural_name", ""),
                               "properties": definitions}
            return 201, {"id": self.new_id("type"), "key": key, "etag": "etag-fixture"}
        return 405, self.error("method", "not allowed")

    def type_route(self, method, key, body):
        found = self.types.get(key)
        if found is None:
            return 404, self.error("not_found", "type not found")
        if method == "GET":
            definitions = []
            for property_key in found["properties"]:
                prop = self.properties.get(property_key, {})
                definitions.append({"property": property_key,
                                    "name": prop.get("name", property_key),
                                    "format": prop.get("format", "text")})
            return 200, {
                "id": f"type-{key}",
                "type": "object_type",
                "properties": {"name": found["name"]},
                "type_settings": {"layout": "basic", "api_key": key,
                                  "plural_name": found["plural_name"],
                                  "property_definitions": definitions},
            }
        if method == "PATCH":
            created_options = []
            for op in body.get("ops", []):
                if op.get("op") != "add_property":
                    continue
                property_key = op["property"]
                if property_key not in found["properties"]:
                    found["properties"].append(property_key)
                prop = self.properties.setdefault(property_key, {
                    "key": property_key, "name": property_key,
                    "format": op.get("format", "text"), "options": []})
                for option in op.get("options", []):
                    if option["name"] not in prop["options"]:
                        prop["options"].append(option["name"])
                        created_options.append({"property": property_key,
                                                "name": option["name"]})
            return 200, {"id": f"type-{key}", "key": key, "etag": "etag-fixture",
                         "created": {"options": created_options}}
        return 405, self.error("method", "not allowed")

    def objects_route(self, method, body):
        if method == "POST":
            object_id = self.new_id("object")
            obj = {"id": object_id, "type": body["type"], "name": body.get("name", ""),
                   "properties": copy.deepcopy(body.get("properties") or {}),
                   "blocks": []}
            self.objects[object_id] = obj
            return 201, {"id": object_id, "type": obj["type"], "etag": "etag-fixture"}
        if method == "GET":
            rows = [{"id": obj["id"], "name": obj["name"], "type": obj["type"]}
                    for obj in self.objects.values()]
            return 200, self.list_response(rows, {})
        return 405, self.error("method", "not allowed")

    def object_route(self, method, object_id, query, body):
        obj = self.objects.get(object_id)
        if obj is None:
            return 404, self.error("not_found", "object not found")
        if method == "GET":
            if query.get("format") == ["md"]:
                return 400, self.error("unsupported", "format=md must not be requested")
            result = fixture("ticket_object.json")
            result.update({
                "id": object_id,
                "type": obj["type"],
                "properties": {**copy.deepcopy(obj["properties"]), "name": obj["name"]},
                "blocks": copy.deepcopy(obj["blocks"]) if obj["blocks"] else None,
            })
            return 200, result
        if method == "PATCH":
            candidate = copy.deepcopy(obj)
            for op in body.get("ops", []):
                failed = self.apply_op(candidate, op)
                if failed is not None:
                    return failed
            self.objects[object_id] = candidate
            return 200, {"etag": "etag-fixture", "diff_stats": {}}
        if method == "DELETE":
            del self.objects[object_id]
            return 200, {"id": object_id, "permanent": True}
        return 405, self.error("method", "not allowed")

    def materialize_block(self, raw):
        stored = {"id": self.new_id("block"), "type": raw["type"]}
        indent = raw.get("relative_indent", 0)
        if indent:
            stored["indent"] = indent
        if raw["type"] == "table":
            columns = raw.get("columns")
            rows = raw.get("rows") or []
            if not isinstance(columns, list):
                return None, (400, self.error("validation_failed", "table requires columns"))
            stored_rows = []
            for row_index, row in enumerate(rows, start=1):
                cells = [
                    move_spaces_out_of_inline_code(cell) if isinstance(cell, str) else cell
                    for cell in row.get("cells") or []
                ]
                if len(cells) != len(columns):
                    return None, (400, self.error(
                        "validation_failed",
                        f"row {row_index} has {len(cells)} cells but table has {len(columns)} columns"))
                # Anytype drops trailing empty cells; an all-empty row keeps no cells.
                while cells and cells[-1] == "":
                    cells.pop()
                stored_row = {"id": f"row-{row_index}"}
                if cells:
                    stored_row["cells"] = [None if cell == "" else cell for cell in cells]
                if row.get("is_header"):
                    stored_row["is_header"] = True
                stored_rows.append(stored_row)
            stored["columns"] = [{"id": f"col-{idx}"} for idx in range(1, len(columns) + 1)]
            stored["rows"] = stored_rows
            return stored, None

        if raw["type"] == "checkbox" and raw.get("checked"):
            stored["checked"] = True
        if raw["type"] == "code" and raw.get("language"):
            stored["language"] = raw["language"]
        text = raw.get("text")
        if text:
            if raw["type"] != "code":
                text = move_spaces_out_of_inline_code(text)
            stored["text"] = text
        return stored, None

    def apply_op(self, obj, op):
        kind = op.get("op")
        if kind == "set_properties":
            for key, value in (op.get("set") or {}).items():
                if key == "name":
                    obj["name"] = value
                else:
                    obj["properties"][key] = copy.deepcopy(value)
            for key, value in (op.get("add") or {}).items():
                current = list(obj["properties"].get(key) or [])
                current.extend(item for item in value if item not in current)
                obj["properties"][key] = current
            for key in op.get("unset") or []:
                obj["properties"].pop(key, None)
            return None
        if kind == "delete_block":
            block_id = op.get("id")
            blocks = obj["blocks"]
            index = next((i for i, blk in enumerate(blocks) if blk["id"] == block_id), None)
            if index is None:
                return 404, self.error("not_found", f"block {block_id} not found")
            base_indent = blocks[index].get("indent", 0)
            end = index + 1
            while end < len(blocks) and blocks[end].get("indent", 0) > base_indent:
                end += 1
            if end > index + 1 and not op.get("recursive"):
                return 400, self.error("validation_failed", "block has children; pass recursive=true")
            del blocks[index:end]
            return None
        if kind == "insert_blocks":
            if "markdown" in op:
                return 400, self.error("unsupported", "markdown inserts must not be used")
            incoming = op.get("blocks")
            if not isinstance(incoming, list) or not incoming:
                return 400, self.error("validation_failed", "blocks must be a non-empty array")
            if len(incoming) > anytype.MAX_INSERT_BLOCKS:
                return 400, self.error("validation_failed", "too many blocks in one insert_blocks op")
            if incoming[0].get("relative_indent", 0) != 0:
                return 400, self.error(
                    "validation_failed", "the first payload block's relative_indent must be 0")
            previous_indent = 0
            materialized = []
            for raw in incoming:
                indent = raw.get("relative_indent", 0)
                if indent > previous_indent + 1:
                    return 400, self.error("validation_failed", "relative_indent skipped a level")
                stored, failed = self.materialize_block(raw)
                if failed is not None:
                    return failed
                materialized.append(stored)
                previous_indent = indent
            obj["blocks"].extend(materialized)
            return None
        return None

    def search(self, body, query):
        rows = [obj for obj in self.objects.values() if obj["type"] == body.get("type")]
        for filter_ in body.get("filters", []):
            rows = [obj for obj in rows if self.matches(obj, filter_)]
        fields = body.get("fields")
        data = []
        for obj in rows:
            row = {"id": obj["id"], "name": obj["name"], "type": obj["type"]}
            if fields:
                row["properties"] = {key: copy.deepcopy(obj["properties"][key])
                                     for key in fields if key in obj["properties"]}
            data.append(row)
        return self.list_response(data, query)

    def matches(self, obj, filter_):
        if "filters" in filter_:
            op = filter_.get("operator", "and")
            results = [self.matches(obj, child) for child in filter_["filters"]]
            return all(results) if op == "and" else any(results)
        key = filter_.get("property")
        condition = filter_.get("condition")
        expected = filter_.get("value")
        actual = obj["name"] if key == "name" else obj["properties"].get(key)
        if condition == "equal":
            if isinstance(actual, list):
                return expected in actual
            return actual == expected
        if condition == "contains":
            return actual is not None and expected in actual
        if condition == "in":
            values = expected if isinstance(expected, list) else [expected]
            if isinstance(actual, list):
                return any(value in actual for value in values)
            return actual in values
        if condition == "empty":
            return not actual
        if condition == "not_empty":
            return bool(actual)
        raise ValueError(f"unsupported filter {filter_}")


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def route(self, method):
        if self.headers.get("Authorization") != f"Bearer {API_KEY}":
            return self.reply(401, AnytypeStub.error("unauthorized", "bad key"))
        parsed = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        status, payload = self.server.app.handle(
            method, parsed.path, parse_qs(parsed.query), body)
        self.reply(status, payload)

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_PATCH(self):
        self.route("PATCH")

    def do_DELETE(self):
        self.route("DELETE")


class AnytypeTestCase(unittest.TestCase):
    def setUp(self):
        self.app = AnytypeStub()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        self.server.daemon_threads = True
        self.server.app = self.app
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.config = {
            "url": f"http://127.0.0.1:{self.server.server_port}",
            "api_version": "2025-11-08",
            "spaces": {SPACE_NAME: {"api_key": API_KEY}},
        }
        self.backend = anytype.AnytypeBackend(
            "/repo", entry={"space": SPACE_NAME}, config=self.config)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def bootstrap(self):
        self.backend.init_space()
        return self.backend.init_project(REPO_KEY)


class FixtureTests(unittest.TestCase):
    def test_captured_spaces_response_has_the_v2_shape(self):
        spaces = fixture("spaces.json")

        self.assertEqual(spaces["data"][0]["name"], SPACE_NAME)
        self.assertIn("has_not_granted_spaces", spaces)

    def test_captured_ticket_object_carries_the_capstan_properties(self):
        obj = fixture("ticket_object.json")

        self.assertEqual(obj["type"], "capstan_ticket")
        self.assertEqual(obj["properties"]["ticket_id"], "001")
        self.assertEqual(obj["properties"]["status"], ["done"])

    def test_captured_read_normalization_fixture_normalizes_cells_and_paragraphs(self):
        payload = fixture("read_normalization.json")

        doc = anytype.blocks_to_document(payload["blocks"], object_id=payload["id"])

        self.assertEqual(doc, document.Document([
            document.HeadingBlock(1, "Scratch 010 design"),
            # Anytype moved the trailing space out of the code span; reading
            # strips it. The app's empty paragraph after the table is skipped.
            document.ParagraphBlock("Headings start with `#`"),
            document.TableBlock(["a", "b", "c"], [["x", "y", ""], ["", "", ""]]),
        ]))

    def test_captured_decisions_blocks_translate_directly_to_document(self):
        payload = fixture("decisions_blocks.json")

        doc = anytype.blocks_to_document(payload["blocks"], object_id=payload["id"])

        self.assertEqual(doc, document.Document([
            document.ParagraphBlock("First paragraph with **bold** text."),
            document.ParagraphBlock("Second paragraph with *italic* text."),
            document.ParagraphBlock("Third paragraph here."),
            document.ListBlock("bullet", [
                document.ListItem("item one"),
                document.ListItem("item two"),
            ]),
            document.CodeBlock("python", 'print("hi")'),
        ]))

    def test_captured_feature_blocks_cover_all_six_block_types_and_nesting(self):
        payload = fixture("feature_blocks.json")

        doc = anytype.blocks_to_document(payload["blocks"], object_id=payload["id"])

        self.assertEqual(doc, document.Document([
            document.HeadingBlock(1, "Rich Feature Design"),
            document.ParagraphBlock(
                "Lead paragraph with **bold**, *italic*, `inline_code`, "
                "~~strike~~, and [a link](https://example.com)."),
            document.HeadingBlock(2, "Architecture"),
            document.HeadingBlock(3, "Details"),
            document.ListBlock("bullet", [
                document.ListItem("Top bullet one", children=(
                    document.ListBlock("bullet", [
                        document.ListItem("Nested bullet", children=(
                            document.ListBlock("ordered", [
                                document.ListItem("Deep ordered one"),
                                document.ListItem("Deep ordered two"),
                            ]),
                        )),
                    ]),
                    document.ParagraphBlock("Child paragraph under bullet one."),
                    document.CodeBlock("python", 'def greet(name):\n    return f"hi {name}"'),
                    document.QuoteBlock("Child quote under bullet one."),
                )),
                document.ListItem("Top bullet two"),
            ]),
            document.ListBlock("ordered", [
                document.ListItem("Ordered item one"),
                document.ListItem("Ordered item two"),
            ]),
            document.ListBlock("task", [
                document.ListItem("Unchecked task", checked=False),
                document.ListItem("Checked task", checked=True),
            ]),
            document.CodeBlock("bash", 'echo "hello"\necho \'world\''),
            document.CodeBlock("", "bare code line 1\nbare code line 2"),
            document.QuoteBlock("Top-level quote with **emphasis**."),
            document.TableBlock(
                ["Column A", "Column B", "Column C"],
                [
                    ["value 1", "", "**bold**"],
                    ["`code`", "foo_bar", "last"],
                ],
            ),
        ]))


class BlockTranslationTests(unittest.TestCase):
    def test_headings_one_through_three_translate_cleanly(self):
        blocks = [
            {"id": "b1", "type": "heading_1", "text": "One"},
            {"id": "b2", "type": "heading_2", "text": "Two"},
            {"id": "b3", "type": "heading_3", "text": "Three"},
        ]

        doc = anytype.blocks_to_document(blocks, object_id="obj-headings")

        self.assertEqual(doc, document.Document([
            document.HeadingBlock(1, "One"),
            document.HeadingBlock(2, "Two"),
            document.HeadingBlock(3, "Three"),
        ]))
        self.assertEqual(anytype.document_to_anyblocks(doc), [
            {"type": "heading_1", "text": "One"},
            {"type": "heading_2", "text": "Two"},
            {"type": "heading_3", "text": "Three"},
        ])

    def test_empty_or_null_blocks_produce_an_empty_document(self):
        self.assertEqual(anytype.blocks_to_document(None, object_id="obj-1"), document.Document([]))
        self.assertEqual(anytype.blocks_to_document([], object_id="obj-1"), document.Document([]))
        self.assertEqual(anytype.insert_blocks_ops(document.Document([])), [])

    def test_unsupported_block_types_fail_closed_with_object_block_and_type(self):
        unsupported_types = (
            "heading_4", "header_4", "image", "callout", "toggle",
            "bookmark", "divider", "embed",
        )
        for kind in unsupported_types:
            with self.subTest(kind=kind):
                blocks = [
                    {"id": "b1", "type": "paragraph", "text": "Keep me."},
                    {"id": "blk-bad", "type": kind},
                ]
                with self.assertRaises(backends.BackendError) as caught:
                    anytype.blocks_to_document(blocks, object_id="obj-unsupported")

                message = str(caught.exception)
                self.assertIn("obj-unsupported", message)
                self.assertIn("blk-bad", message)
                self.assertIn(kind, message)

    def test_indented_blocks_with_invalid_parents_or_skipped_levels_fail_closed(self):
        cases = (
            (
                "indent at document start",
                [{"id": "blk-1", "type": "paragraph", "indent": 1, "text": "Orphan."}],
                "blk-1",
                "paragraph",
            ),
            (
                "indent under top-level paragraph",
                [
                    {"id": "blk-1", "type": "paragraph", "text": "Not a list."},
                    {"id": "blk-2", "type": "paragraph", "indent": 1, "text": "Bad child."},
                ],
                "blk-2",
                "paragraph",
            ),
            (
                "indent under child paragraph",
                [
                    {"id": "blk-1", "type": "bulleted_list_item", "text": "Item"},
                    {"id": "blk-2", "type": "paragraph", "indent": 1, "text": "Child para."},
                    {"id": "blk-3", "type": "quote", "indent": 2, "text": "Grandchild quote"},
                ],
                "blk-3",
                "quote",
            ),
            (
                "indent skips a level",
                [
                    {"id": "blk-1", "type": "bulleted_list_item", "text": "Item"},
                    {"id": "blk-2", "type": "bulleted_list_item", "indent": 2, "text": "Skipped"},
                ],
                "blk-2",
                "bulleted_list_item",
            ),
            (
                "heading indented under list item",
                [
                    {"id": "blk-1", "type": "bulleted_list_item", "text": "Item"},
                    {"id": "blk-2", "type": "heading_2", "indent": 1, "text": "Bad heading"},
                ],
                "blk-2",
                "heading_2",
            ),
            (
                "table indented under list item",
                [
                    {"id": "blk-1", "type": "bulleted_list_item", "text": "Item"},
                    {
                        "id": "blk-2",
                        "type": "table",
                        "indent": 1,
                        "rows": [{"is_header": True, "cells": ["A"]}],
                    },
                ],
                "blk-2",
                "table",
            ),
        )
        for label, blocks, expected_id, expected_type in cases:
            with self.subTest(case=label):
                with self.assertRaises(backends.BackendError) as caught:
                    anytype.blocks_to_document(blocks, object_id="obj-indent")

                message = str(caught.exception)
                self.assertIn("obj-indent", message)
                self.assertIn(expected_id, message)
                self.assertIn(expected_type, message)

    def test_headerless_table_and_non_text_cells_fail_closed(self):
        headerless = [{
            "id": "tbl-1",
            "type": "table",
            "rows": [{"cells": ["A", "B"]}],
        }]
        with self.assertRaises(backends.BackendError) as caught:
            anytype.blocks_to_document(headerless, object_id="obj-table")
        self.assertIn("obj-table", str(caught.exception))
        self.assertIn("tbl-1", str(caught.exception))
        self.assertIn("table", str(caught.exception))

        non_text = [{
            "id": "tbl-2",
            "type": "table",
            "rows": [
                {"is_header": True, "cells": ["A", "B"]},
                {"cells": [{"type": "checkbox", "text": "task"}, "plain"]},
            ],
        }]
        with self.assertRaises(backends.BackendError) as caught:
            anytype.blocks_to_document(non_text, object_id="obj-table")
        self.assertIn("obj-table", str(caught.exception))
        self.assertIn("tbl-2", str(caught.exception))
        self.assertIn("table", str(caught.exception))

    def test_trimmed_table_rows_are_padded_to_the_columns_width(self):
        blocks = [{
            "id": "tbl-3",
            "type": "table",
            "columns": [{"id": "col-1"}, {"id": "col-2"}, {"id": "col-3"}],
            "rows": [
                {"is_header": True, "cells": ["a", "b", "c"]},
                {"cells": ["x", "y"]},
                {"cells": ["x"]},
                {},
            ],
        }]

        doc = anytype.blocks_to_document(blocks, object_id="obj-table")

        self.assertEqual(doc, document.Document([
            document.TableBlock(["a", "b", "c"], [
                ["x", "y", ""],
                ["x", "", ""],
                ["", "", ""],
            ]),
        ]))

    def test_table_row_with_more_cells_than_columns_fails_closed(self):
        blocks = [{
            "id": "tbl-4",
            "type": "table",
            "columns": [{"id": "col-1"}, {"id": "col-2"}],
            "rows": [
                {"is_header": True, "cells": ["a", "b", "c"]},
            ],
        }]

        with self.assertRaises(backends.BackendError) as caught:
            anytype.blocks_to_document(blocks, object_id="obj-table")

        message = str(caught.exception)
        self.assertIn("obj-table", message)
        self.assertIn("tbl-4", message)
        self.assertIn("table row 1 has 3 cells but the table has 2 columns", message)

    def test_table_row_cells_must_be_a_list(self):
        blocks = [{
            "id": "tbl-5",
            "type": "table",
            "columns": [{"id": "col-1"}],
            "rows": [
                {"is_header": True, "cells": "a,b"},
            ],
        }]

        with self.assertRaises(backends.BackendError) as caught:
            anytype.blocks_to_document(blocks, object_id="obj-table")

        message = str(caught.exception)
        self.assertIn("obj-table", message)
        self.assertIn("tbl-5", message)
        self.assertIn("table row 1 cells must be a list", message)

    def test_table_columns_must_be_a_list_when_present(self):
        blocks = [{
            "id": "tbl-6",
            "type": "table",
            "columns": "a,b,c",
            "rows": [
                {"is_header": True, "cells": ["a", "b", "c"]},
            ],
        }]

        with self.assertRaises(backends.BackendError) as caught:
            anytype.blocks_to_document(blocks, object_id="obj-table")

        message = str(caught.exception)
        self.assertIn("obj-table", message)
        self.assertIn("tbl-6", message)
        self.assertIn("table columns must be a list", message)

    def test_paragraph_text_is_stripped(self):
        blocks = [{"id": "p1", "type": "paragraph", "text": "Headings start with `#` "}]

        doc = anytype.blocks_to_document(blocks, object_id="obj-para")

        self.assertEqual(doc, document.Document([
            document.ParagraphBlock("Headings start with `#`"),
        ]))

    def test_empty_paragraphs_are_skipped(self):
        blocks = [
            {"id": "p1", "type": "paragraph"},
            {"id": "p2", "type": "paragraph", "text": ""},
            {"id": "p3", "type": "paragraph", "text": "   "},
            {"id": "p4", "type": "paragraph", "text": "Kept."},
        ]

        doc = anytype.blocks_to_document(blocks, object_id="obj-empty")

        self.assertEqual(doc, document.Document([document.ParagraphBlock("Kept.")]))

    def test_empty_paragraph_inside_a_list_item_is_skipped(self):
        blocks = [
            {"id": "b1", "type": "bulleted_list_item", "text": "Item"},
            {"id": "p1", "type": "paragraph", "indent": 1},
            {"id": "p2", "type": "paragraph", "indent": 1, "text": "Kept child."},
        ]

        doc = anytype.blocks_to_document(blocks, object_id="obj-child")

        self.assertEqual(doc, document.Document([
            document.ListBlock("bullet", [
                document.ListItem("Item", children=(document.ParagraphBlock("Kept child."),)),
            ]),
        ]))

    def test_insert_blocks_ops_chunks_at_256_on_top_level_boundaries(self):
        # 255 paragraphs plus a 4-block nested bullet item = 259 blocks.
        # Splitting at index 256 would orphan the children, so the second chunk
        # must start with the top-level bullet item at relative_indent 0.
        paragraphs = [document.ParagraphBlock(f"Line {i}") for i in range(255)]
        nested = document.ListBlock("bullet", [
            document.ListItem("Parent", children=(
                document.ParagraphBlock("Child 1."),
                document.CodeBlock("python", "x = 1"),
                document.QuoteBlock("Child quote"),
            )),
        ])
        doc = document.Document([*paragraphs, nested])

        ops = anytype.insert_blocks_ops(doc)

        self.assertEqual(len(ops), 2)
        self.assertEqual(len(ops[0]["blocks"]), 255)
        self.assertEqual(len(ops[1]["blocks"]), 4)
        self.assertEqual(ops[1]["blocks"][0].get("relative_indent", 0), 0)
        self.assertEqual(ops[1]["blocks"][1]["relative_indent"], 1)

    def test_single_top_level_item_over_256_blocks_fails_closed(self):
        children = [document.ParagraphBlock(f"Child {i}.") for i in range(256)]
        doc = document.Document([
            document.ListBlock("bullet", [document.ListItem("Huge item", children=children)]),
        ])

        with self.assertRaisesRegex(backends.BackendError, "256-block insert limit"):
            anytype.insert_blocks_ops(doc)


class ConfigTests(unittest.TestCase):
    def test_a_missing_config_file_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as home:
            missing = Path(home) / "anytype.yaml"
            with mock.patch.object(fleet, "ANYTYPE_CONFIG_PATH", missing):
                with self.assertRaisesRegex(fleet.FleetError, "anytype.yaml is missing"):
                    fleet.load_anytype_config()

    def test_a_missing_space_key_never_names_another_key(self):
        config = {"url": "http://127.0.0.1:1", "api_version": "2025-11-08",
                  "spaces": {"Other": {"api_key": "super-secret"}}}
        backend = anytype.AnytypeBackend("/repo", entry={"space": SPACE_NAME},
                                         config=config)

        with self.assertRaises(backends.BackendError) as caught:
            backend.api_key()

        self.assertNotIn("super-secret", str(caught.exception))
        self.assertIn(SPACE_NAME, str(caught.exception))

    def test_load_anytype_config_reads_the_node_file(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "anytype.yaml"
            path.write_text("url: http://127.0.0.1:31012\napi_version: '2025-11-08'\n"
                            "spaces:\n  Capstan Test:\n    api_key: secret\n")
            with mock.patch.object(fleet, "ANYTYPE_CONFIG_PATH", path):
                config = fleet.load_anytype_config()

        self.assertEqual(config["spaces"][SPACE_NAME]["api_key"], "secret")

    def test_load_anytype_config_refuses_a_space_without_a_key(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "anytype.yaml"
            path.write_text("url: http://127.0.0.1:31012\n"
                            "spaces:\n  Capstan Test: {}\n")
            with mock.patch.object(fleet, "ANYTYPE_CONFIG_PATH", path):
                with self.assertRaisesRegex(fleet.FleetError, "no API key for Space"):
                    fleet.load_anytype_config()

    def test_malformed_yaml_never_quotes_the_api_key(self):
        shapes = (
            'api_key: "UNCLOSED-SECRET\n',
            "api_key: STRAY-COLON-SECRET: x\n",
        )
        for line in shapes:
            with self.subTest(line=line):
                with tempfile.TemporaryDirectory() as home:
                    path = Path(home) / "anytype.yaml"
                    path.write_text("url: http://127.0.0.1:31012\n"
                                    "spaces:\n  Capstan Test:\n    " + line)
                    with mock.patch.object(fleet, "ANYTYPE_CONFIG_PATH", path):
                        with self.assertRaises(fleet.FleetError) as caught:
                            fleet.load_anytype_config()

                message = str(caught.exception)
                self.assertNotIn("UNCLOSED-SECRET", message)
                self.assertNotIn("STRAY-COLON-SECRET", message)
                self.assertIn("line", message)


class InitSpaceTests(AnytypeTestCase):
    def test_bootstrap_creates_the_four_types_and_their_properties(self):
        result = self.backend.init_space()

        self.assertEqual(set(result["types"].values()), {"created"})
        self.assertEqual(set(self.app.types), {
            "capstan_project", "capstan_feature", "capstan_decisions", "capstan_ticket"})
        self.assertEqual(set(self.app.properties), {
            "repo_key", "slug", "project", "feature", "decisions", "status",
            "ticket_id", "depends_on", "blockers", "os", "workload",
            "preserve_commits"})
        self.assertIn("done", self.app.properties["status"]["options"])
        self.assertIn("closed", self.app.properties["status"]["options"])

    def test_a_second_bootstrap_creates_nothing(self):
        self.backend.init_space()
        counts = (len(self.app.types), len(self.app.properties),
                  sum(len(value["options"]) for value in self.app.properties.values()))

        result = self.backend.init_space()

        self.assertEqual(set(result["types"].values()), {"existing"})
        self.assertEqual(result["properties_created"], [])
        self.assertEqual(counts, (len(self.app.types), len(self.app.properties),
                                  sum(len(value["options"])
                                      for value in self.app.properties.values())))

    def test_an_existing_select_property_gets_its_options_in_one_run(self):
        self.app.properties["status"] = {"key": "status", "name": "Status",
                                         "format": "select", "options": []}

        result = self.backend.init_space()

        self.assertEqual(set(result["types"].values()), {"created"})
        self.assertEqual(set(self.app.properties["status"]["options"]),
                         set(anytype.STATUS_OPTIONS))
        self.assertEqual(set(self.app.properties["os"]["options"]),
                         set(anytype.tickets.JOB_OSES))
        self.assertEqual(set(self.app.properties["workload"]["options"]),
                         set(anytype.tickets.WORKLOADS))

    def test_an_existing_type_is_repaired_without_duplicates(self):
        self.backend.init_space()
        self.app.types["capstan_ticket"]["properties"].remove("blockers")
        self.app.properties["status"]["options"].remove("done")

        self.backend.init_space()

        self.assertIn("blockers", self.app.types["capstan_ticket"]["properties"])
        self.assertIn("done", self.app.properties["status"]["options"])
        self.assertEqual(len(self.app.types), 4)

    def test_an_existing_property_with_the_wrong_format_is_refused(self):
        self.app.properties["status"] = {"key": "status", "name": "Status",
                                         "format": "text", "options": []}

        with self.assertRaisesRegex(backends.BackendError, "needs select"):
            self.backend.init_space()

    def test_init_project_is_idempotent_and_uses_the_repo_key(self):
        self.backend.init_space()

        first = self.backend.init_project(REPO_KEY)
        second = self.backend.init_project(REPO_KEY)

        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["name"], "agentfiles")
        self.assertEqual(self.app.objects[first["id"]]["properties"]["repo_key"], REPO_KEY)


class RoundTripTests(AnytypeTestCase):
    def setUp(self):
        super().setUp()
        self.bootstrap()
        self.project = self.backend.project(REPO_KEY)

    def create_feature(self, slug, title, *, decisions=None):
        decisions_doc = document.parse_markdown(decisions) if decisions is not None else None
        self.backend.feature_create(REPO_KEY, slug, title, document.Document([]), decisions_doc)

    def create_ticket(self, feature, ticket_id, title, *, body="", **fields):
        metadata = {"status": "planned", "depends_on": [], "blockers": [],
                    **tickets.DEFAULTS, **fields}
        record = document.TicketRecord(id=ticket_id, title=title,
                                       body=document.parse_markdown(body), **metadata)
        return self.backend.ticket_create(REPO_KEY, feature, record)

    def test_feature_design_and_decisions_round_trip(self):
        design = "# Smoke Feature\n\nDesign body with **bold**.\n\n## Section\n\nMore.\n"
        decisions = "# Smoke decisions\n\nD-001: keep it working.\n"
        design_doc = document.parse_markdown(design)
        decisions_doc = document.parse_markdown(decisions)
        self.backend.feature_create(REPO_KEY, "smoke", "Smoke Feature", design_doc, decisions_doc)

        record = self.backend.read_design(REPO_KEY, "smoke")
        self.assertEqual((record.feature, record.title, record.status),
                         ("smoke", "Smoke Feature", "active"))
        self.assertEqual(document.render_design(record), design)
        self.assertEqual(self.backend.read_decisions(REPO_KEY, "smoke").feature_doc, decisions_doc)

    def test_project_and_feature_decisions_come_back_together(self):
        self.create_feature("smoke", "Smoke", decisions="Feature rule.\n")
        self.backend.create_object(
            self.backend.space_id(), anytype.DECISIONS_TYPE, "Project decisions",
            {anytype.PROP_PROJECT: [self.project["id"]]},
            document.parse_markdown("Project rule.\n"))

        record = self.backend.read_decisions(REPO_KEY, "smoke")

        self.assertEqual(record.project, document.parse_markdown("Project rule."))
        self.assertEqual(record.feature_doc, document.parse_markdown("Feature rule."))

    def test_ticket_create_plan_show_status_and_close(self):
        self.create_feature("smoke", "Smoke")
        self.create_ticket("smoke", "001", "First ticket")
        self.create_ticket("smoke", "002", "Second ticket", depends_on=["001"],
                           blockers=["Wait for review"], os="linux", workload="light",
                           preserve_commits=True, body="Second body.\n")

        documents, errors = self.backend.read_plan(REPO_KEY, "smoke")
        self.assertEqual(errors, [])
        plan = tickets.build_plan(documents)
        self.assertEqual(plan.errors, [])
        self.assertEqual([ticket.id for ticket in plan.tickets], ["001", "002"])
        second = next(ticket for ticket in plan.tickets if ticket.id == "002")
        self.assertEqual(second.depends_on, ["001"])
        self.assertEqual(second.blockers, ["Wait for review"])
        self.assertEqual((second.os, second.workload, second.preserve_commits),
                         ("linux", "light", True))

        shown = self.backend.read_ticket(REPO_KEY, "smoke", "002")
        self.assertEqual(shown, document.TicketRecord(
            id="002", title="Second ticket", status="planned", depends_on=["001"],
            blockers=["Wait for review"], os="linux", workload="light", preserve_commits=True,
            body=document.parse_markdown("Second body.\n")))

        self.backend.set_status(REPO_KEY, "smoke", "001", "done")
        plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "smoke")[0])
        self.assertEqual([ticket.id for ticket in tickets.available(plan)], [])
        self.backend.ticket_update(REPO_KEY, "smoke", "002", {"blockers": []})
        plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "smoke")[0])
        self.assertEqual([ticket.id for ticket in tickets.available(plan)], ["002"])

        self.backend.close_feature(REPO_KEY, "smoke")
        feature = self.backend.feature(self.project, "smoke")
        self.assertEqual(feature["properties"]["status"], ["closed"])

    def test_ticket_update_changes_fields_and_body_title(self):
        self.create_feature("smoke", "Smoke")
        self.create_ticket("smoke", "001", "Old title")

        self.backend.ticket_update(REPO_KEY, "smoke", "001", {"status": "in progress"},
                                   document.parse_markdown("# New title\n\nNew body.\n"))

        shown = self.backend.read_ticket(REPO_KEY, "smoke", "001")
        self.assertEqual(shown.status, "in progress")
        self.assertEqual(shown.title, "New title")
        self.assertEqual(shown.body, document.parse_markdown("New body.\n"))
        documents, _ = self.backend.read_plan(REPO_KEY, "smoke")
        self.assertEqual(documents[0][1], "New title")

    def test_doc_set_replaces_design_and_decisions(self):
        self.create_feature("smoke", "Smoke", decisions="Old decisions.\n")

        design = document.parse_markdown("# New design\n\nNew body.\n")
        decisions = document.parse_markdown("New decisions.\n")
        self.backend.doc_set(REPO_KEY, "smoke", "design", design)
        self.backend.doc_set(REPO_KEY, "smoke", "decisions", decisions)

        record = self.backend.read_design(REPO_KEY, "smoke")
        self.assertEqual(record.title, "New design")
        self.assertEqual(record.body, design)
        self.assertEqual(self.backend.read_decisions(REPO_KEY, "smoke").feature_doc, decisions)

    def test_doc_append_sends_only_insert_blocks_without_reading_or_deleting(self):
        self.create_feature("smoke", "Smoke", decisions="Original decision.")
        original = document.parse_markdown("Original design.")
        feature_id = self.backend.doc_set(REPO_KEY, "smoke", "design", original)
        original_design_blocks = copy.deepcopy(self.app.objects[feature_id]["blocks"])
        extra = document.parse_markdown("More context.")

        self.app.requests.clear()
        self.backend.doc_append(REPO_KEY, "smoke", "design", extra)
        design_requests = list(self.app.requests)

        self.assertEqual(
            [req for req in design_requests if req[0] == "GET" and "/objects/" in req[1]], [])
        patch_ops = [op for method, _, _, body in design_requests if method == "PATCH"
                     for op in body.get("ops", [])]
        self.assertEqual([op["op"] for op in patch_ops], ["insert_blocks"])
        self.assertEqual(
            self.app.objects[feature_id]["blocks"][:len(original_design_blocks)],
            original_design_blocks)
        self.assertEqual(
            self.backend.read_design(REPO_KEY, "smoke").body,
            document.Document([*original.blocks, *extra.blocks]))

        self.app.requests.clear()
        self.backend.doc_append(REPO_KEY, "smoke", "decisions", extra)
        decision_requests = list(self.app.requests)

        self.assertEqual(
            [req for req in decision_requests if req[0] == "GET" and "/objects/" in req[1]], [])
        decision_ops = [op for method, _, _, body in decision_requests if method == "PATCH"
                        for op in body.get("ops", [])]
        self.assertEqual([op["op"] for op in decision_ops], ["insert_blocks"])
        self.assertEqual(
            self.backend.read_decisions(REPO_KEY, "smoke", feature_only=True).feature_doc,
            document.parse_markdown("Original decision.\n\nMore context."))

    def test_doc_append_creates_missing_feature_decisions(self):
        self.create_feature("smoke", "Smoke")
        extra = document.parse_markdown("A decision.")

        self.backend.doc_append(REPO_KEY, "smoke", "decisions", extra)

        self.assertEqual(self.backend.read_decisions(REPO_KEY, "smoke").feature_doc, extra)

    def test_doc_append_chunks_more_than_256_blocks_in_one_patch(self):
        self.create_feature("smoke", "Smoke")
        paragraphs = [document.ParagraphBlock(f"Entry {i}.") for i in range(255)]
        nested = document.ListBlock("bullet", [
            document.ListItem("Parent item", children=(
                document.ParagraphBlock("Indented child."),
                document.CodeBlock("python", "print(1)"),
            )),
        ])
        big_doc = document.Document([*paragraphs, nested])

        self.app.requests.clear()
        self.backend.doc_append(REPO_KEY, "smoke", "design", big_doc)

        patches = [body for method, _, _, body in self.app.requests if method == "PATCH"]
        self.assertEqual(len(patches), 1)
        ops = patches[0]["ops"]
        self.assertEqual([op["op"] for op in ops], ["insert_blocks", "insert_blocks"])
        self.assertEqual(len(ops[0]["blocks"]), 255)
        self.assertEqual(len(ops[1]["blocks"]), 3)
        self.assertEqual(self.backend.read_design(REPO_KEY, "smoke").body, big_doc)

    def test_all_six_block_types_round_trip_with_a_single_get_per_read(self):
        full = anytype.blocks_to_document(
            fixture("feature_blocks.json")["blocks"], object_id="feature-rich")
        self.backend.feature_create(REPO_KEY, "rich", "Rich Feature Design", full)
        self.create_ticket(
            "rich", "001", "Rich ticket",
            body=document.render_markdown(document.Document(full.blocks[1:])))

        self.app.requests.clear()
        design = self.backend.read_design(REPO_KEY, "rich")
        design_gets = [req for req in self.app.requests if req[0] == "GET" and "/objects/" in req[1]]
        self.assertEqual(len(design_gets), 1)
        self.assertNotIn("format", design_gets[0][2])
        self.assertEqual(design.body, full)

        self.app.requests.clear()
        ticket = self.backend.read_ticket(REPO_KEY, "rich", "001")
        ticket_gets = [req for req in self.app.requests if req[0] == "GET" and "/objects/" in req[1]]
        self.assertEqual(len(ticket_gets), 1)
        self.assertNotIn("format", ticket_gets[0][2])
        self.assertEqual(ticket.body, document.Document(full.blocks[1:]))

    def test_trimmed_cells_and_inline_code_edge_spaces_are_normalized_on_read(self):
        written = document.Document([
            document.ParagraphBlock("Headings start with `# `"),
            document.TableBlock(["a", "b", "c"], [["x", "y", ""], ["", "", ""]]),
        ])
        self.backend.feature_create(REPO_KEY, "norm", "Norm", written)

        design = self.backend.read_design(REPO_KEY, "norm")

        # Anytype moves the space out of the inline code; the read strips it
        # from the paragraph's edge and pads the trimmed table rows.
        self.assertEqual(design.body, document.Document([
            document.ParagraphBlock("Headings start with `#`"),
            document.TableBlock(["a", "b", "c"], [["x", "y", ""], ["", "", ""]]),
        ]))

    def test_an_empty_paragraph_from_an_app_edit_does_not_block_the_read(self):
        self.create_feature("smoke", "Smoke")
        feature_row = self.backend.find_feature(self.project, "smoke")
        empty_paragraph = {"id": "app-empty", "type": "paragraph"}
        self.app.objects[feature_row["id"]]["blocks"].append(empty_paragraph)

        design = self.backend.read_design(REPO_KEY, "smoke")

        self.assertEqual(design.body, document.Document([]))

    def test_replace_body_deletes_only_top_level_blocks_from_indented_fixture(self):
        captured_blocks = fixture("feature_blocks.json")["blocks"]
        top_level_ids = [blk["id"] for blk in captured_blocks if blk.get("indent", 0) == 0]
        indented_ids = [blk["id"] for blk in captured_blocks if blk.get("indent", 0) > 0]
        self.assertTrue(indented_ids)

        feature_id = self.backend.feature_create(
            REPO_KEY, "nested", "Nested", document.Document([]))
        self.app.objects[feature_id]["blocks"] = copy.deepcopy(captured_blocks)
        replacement = document.parse_markdown("# Nested\n\nReplaced cleanly.\n")

        self.app.requests.clear()
        self.backend.doc_set(REPO_KEY, "nested", "design", replacement)

        design_deletes = [
            op for method, _, _, body in self.app.requests if method == "PATCH"
            for op in body.get("ops", []) if op["op"] == "delete_block"
        ]
        self.assertEqual([op["id"] for op in design_deletes], top_level_ids)
        self.assertTrue(all(op.get("recursive") is True for op in design_deletes))
        self.assertEqual(self.backend.read_design(REPO_KEY, "nested").body, replacement)

        ticket_id = self.create_ticket("nested", "001", "Nested ticket")
        self.app.objects[ticket_id]["blocks"] = copy.deepcopy(captured_blocks)
        ticket_body = document.parse_markdown("Updated ticket body.\n")

        self.app.requests.clear()
        self.backend.ticket_update(REPO_KEY, "nested", "001", {}, ticket_body)

        ticket_deletes = [
            op for method, _, _, body in self.app.requests if method == "PATCH"
            for op in body.get("ops", []) if op["op"] == "delete_block"
        ]
        self.assertEqual([op["id"] for op in ticket_deletes], top_level_ids)
        self.assertTrue(all(op.get("recursive") is True for op in ticket_deletes))
        self.assertEqual(self.backend.read_ticket(REPO_KEY, "nested", "001").body, ticket_body)

    def test_http_errors_redact_the_api_key(self):
        self.app.fail_next = (500, AnytypeStub.error("boom", f"bad bearer {API_KEY}"))

        with self.assertRaises(backends.BackendError) as caught:
            self.backend.read_design(REPO_KEY, "smoke")

        self.assertNotIn(API_KEY, str(caught.exception))
        self.assertIn("***", str(caught.exception))

    def test_project_decisions_linked_only_by_relation_are_included(self):
        self.create_feature("smoke", "Smoke")
        decisions_id = self.backend.create_object(
            self.backend.space_id(), anytype.DECISIONS_TYPE, "Loose decisions",
            {}, document.parse_markdown("Project rule from a relation.\n"))
        self.backend.patch_object(self.backend.space_id(), self.project["id"], [{
            "op": "set_properties",
            "set": {anytype.PROP_DECISIONS: [decisions_id]},
        }])

        record = self.backend.read_decisions(REPO_KEY, "smoke")

        self.assertEqual(record.project, document.parse_markdown("Project rule from a relation."))

    def test_list_projects_reports_the_repo_and_feature(self):
        self.create_feature("smoke", "Smoke")

        self.assertEqual(self.backend.list_projects(REPO_KEY), [{
            "repo_key": REPO_KEY, "backend": "anytype", "features": ["smoke"]}])

    def test_duplicate_ticket_ids_are_refused(self):
        self.create_feature("smoke", "Smoke")
        self.create_ticket("smoke", "001", "First")

        with self.assertRaisesRegex(backends.BackendError, "already exists"):
            self.create_ticket("smoke", "001", "Again")

    def test_a_missing_dependency_is_refused(self):
        self.create_feature("smoke", "Smoke")

        with self.assertRaisesRegex(backends.BackendError, "no ticket 009"):
            self.create_ticket("smoke", "001", "First", depends_on=["009"])

    def test_a_dependency_resolves_within_its_feature(self):
        self.create_feature("smoke", "Smoke")
        smoke_001 = self.create_ticket("smoke", "001", "Smoke first")
        self.create_feature("other", "Other")
        other_001 = self.create_ticket("other", "001", "Other first")

        smoke_002 = self.create_ticket("smoke", "002", "Smoke second", depends_on=["001"])

        self.assertNotEqual(smoke_001, other_001)
        self.assertEqual(self.app.objects[smoke_002]["properties"]["depends_on"],
                         [smoke_001])

    def test_a_dependency_only_another_feature_has_is_refused(self):
        self.create_feature("other", "Other")
        self.create_ticket("other", "009", "Other's")
        self.create_feature("smoke", "Smoke")
        self.create_ticket("smoke", "001", "First")

        with self.assertRaisesRegex(backends.BackendError, "no ticket 009"):
            self.create_ticket("smoke", "002", "Second", depends_on=["009"])
        with self.assertRaisesRegex(backends.BackendError, "no ticket 009"):
            self.backend.ticket_update(REPO_KEY, "smoke", "001",
                                       {"depends_on": ["009"]})

    def test_feature_only_decisions_leave_out_the_project_doc(self):
        self.create_feature("smoke", "Smoke", decisions="Feature rule.\n")
        self.backend.create_object(
            self.backend.space_id(), anytype.DECISIONS_TYPE, "Project decisions",
            {anytype.PROP_PROJECT: [self.project["id"]]},
            document.parse_markdown("Project rule.\n"))

        record = self.backend.read_decisions(REPO_KEY, "smoke", feature_only=True)

        self.assertIsNone(record.project)
        self.assertEqual(record.feature_doc, document.parse_markdown("Feature rule."))

    def test_blockers_stay_one_per_line(self):
        self.create_feature("smoke", "Smoke")

        with self.assertRaisesRegex(backends.BackendError, "one line"):
            self.create_ticket("smoke", "001", "First", blockers=["two\nlines"])

    def test_ticket_move_preserves_object_body_and_intra_subset_deps(self):
        self.create_feature("src", "Source")
        self.create_feature("dst", "Destination")
        self.create_ticket("src", "001", "Stay here", body="Stays in src.\n")
        obj_002 = self.create_ticket(
            "src", "002", "Move first", body="## Outcome\n\nMoved body two.\n",
            os="linux", workload="light", preserve_commits=True,
            blockers=["Post-merge rollout"])
        obj_003 = self.create_ticket(
            "src", "003", "Move second", depends_on=["002"],
            body="## Outcome\n\nMoved body three.\n")
        blocks_002 = copy.deepcopy(self.app.objects[obj_002]["blocks"])
        blocks_003 = copy.deepcopy(self.app.objects[obj_003]["blocks"])

        self.app.requests.clear()
        result = self.backend.ticket_move(REPO_KEY, "src", "dst", ["002", "003"])

        self.assertEqual(result, {"moved": ["002", "003"], "converted_dependencies": 0})
        # Objects stay in place (no DELETE/POST) and their native blocks aren't rewritten.
        self.assertEqual(
            [m for m, path, _, _ in self.app.requests
             if m in ("DELETE", "POST") and "/search" not in path],
            [],
        )
        self.assertEqual(self.app.objects[obj_002]["blocks"], blocks_002)
        self.assertEqual(self.app.objects[obj_003]["blocks"], blocks_003)

        src_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "src")[0])
        dst_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "dst")[0])
        self.assertEqual(src_plan.errors, [])
        self.assertEqual(dst_plan.errors, [])
        self.assertEqual([t.id for t in src_plan.tickets], ["001"])
        self.assertEqual([t.id for t in dst_plan.tickets], ["002", "003"])

        moved_002 = self.backend.read_ticket(REPO_KEY, "dst", "002")
        moved_003 = self.backend.read_ticket(REPO_KEY, "dst", "003")
        self.assertEqual(moved_002.blockers, ["Post-merge rollout"])
        self.assertEqual((moved_002.os, moved_002.workload, moved_002.preserve_commits),
                         ("linux", "light", True))
        self.assertEqual(moved_002.body, document.parse_markdown("## Outcome\n\nMoved body two.\n"))
        self.assertEqual(moved_003.depends_on, ["002"])
        self.assertEqual(moved_003.body, document.parse_markdown("## Outcome\n\nMoved body three.\n"))

    def test_ticket_move_fails_cleanly_on_cross_feature_deps_both_directions(self):
        self.create_feature("src", "Source")
        self.create_feature("dst", "Destination")
        self.create_ticket("src", "001", "Base")
        self.create_ticket("src", "002", "Middle", depends_on=["001"])
        self.create_ticket("src", "003", "Dependent", depends_on=["002"])

        self.app.requests.clear()
        with self.assertRaisesRegex(backends.BackendError, "002 depends on 001.*--convert-deps-to-blockers"):
            self.backend.ticket_move(REPO_KEY, "src", "dst", ["002", "003"])
        self.assertEqual([m for m, _, _, _ in self.app.requests if m == "PATCH"], [])

        self.app.requests.clear()
        with self.assertRaisesRegex(backends.BackendError, "003 in src depends on moved ticket.*002"):
            self.backend.ticket_move(REPO_KEY, "src", "dst", ["001", "002"])
        self.assertEqual([m for m, _, _, _ in self.app.requests if m == "PATCH"], [])

        src_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "src")[0])
        self.assertEqual([t.id for t in src_plan.tickets], ["001", "002", "003"])

    def test_ticket_move_converts_cross_feature_deps_to_blockers_and_keeps_intra_deps(self):
        self.create_feature("src", "Source")
        self.create_feature("dst", "Destination")
        self.create_ticket("src", "001", "Base")
        self.create_ticket("src", "002", "Follow-up A", depends_on=["001"],
                           blockers=["Wait for prod"])
        self.create_ticket("src", "003", "Follow-up B", depends_on=["001", "002"])
        self.create_ticket("src", "004", "Stays behind", depends_on=["001", "002"])

        result = self.backend.ticket_move(
            REPO_KEY, "src", "dst", ["002", "003"], convert_deps_to_blockers=True)

        self.assertEqual(result, {"moved": ["002", "003"], "converted_dependencies": 3})
        src_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "src")[0])
        dst_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "dst")[0])
        self.assertEqual(src_plan.errors, [])
        self.assertEqual(dst_plan.errors, [])

        stay_004 = next(t for t in src_plan.tickets if t.id == "004")
        self.assertEqual(stay_004.depends_on, ["001"])
        self.assertEqual(stay_004.blockers, ["Depends on dst/002"])

        moved_002 = next(t for t in dst_plan.tickets if t.id == "002")
        self.assertEqual(moved_002.depends_on, [])
        self.assertEqual(moved_002.blockers, ["Wait for prod", "Depends on src/001"])

        moved_003 = next(t for t in dst_plan.tickets if t.id == "003")
        self.assertEqual(moved_003.depends_on, ["002"])
        self.assertEqual(moved_003.blockers, ["Depends on src/001"])

    def test_ticket_move_refuses_destination_collision_and_same_feature(self):
        self.create_feature("src", "Source")
        self.create_feature("dst", "Destination")
        self.create_ticket("src", "001", "First")
        self.create_ticket("src", "002", "Second")
        self.create_ticket("dst", "002", "Existing in dst")

        self.app.requests.clear()
        with self.assertRaisesRegex(backends.BackendError, "002 already exists in dst"):
            self.backend.ticket_move(REPO_KEY, "src", "dst", ["001", "002"])
        self.assertEqual([m for m, _, _, _ in self.app.requests if m == "PATCH"], [])

        with self.assertRaisesRegex(backends.BackendError, "must differ"):
            self.backend.ticket_move(REPO_KEY, "src", "src", ["001"])


class PrepareWorkerTests(AnytypeTestCase):
    def setUp(self):
        super().setUp()
        self.bootstrap()
        self.backend.feature_create(REPO_KEY, "smoke", "Smoke", document.Document([]))
        record = document.TicketRecord(
            id="001", title="First", status="planned", depends_on=[], blockers=[],
            body=document.Document([]), **tickets.DEFAULTS)
        self.backend.ticket_create(REPO_KEY, "smoke", record)
        self.host = mock.Mock()
        self.host.label = "worker"
        self.placement = {"checkout": "/work/smoke/repo"}

    def ticket(self, ticket_id="001"):
        return tickets.Ticket(id=ticket_id, file=None, title="First", status="planned",
                              depends_on=[], blockers=[])

    def test_ticket_preflight_uses_show_check_and_returns_read_commands(self):
        with mock.patch.object(anytype.workspaces, "run_on", return_value="") as run:
            lines = self.backend.prepare_worker(
                self.host, REPO_KEY, "smoke", self.ticket(), self.placement)

        run.assert_called_once_with(
            self.host, "/work/smoke/repo",
            "capstan-ticket show 001 --feature smoke --check", timeout=mock.ANY)
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(run.call_args.kwargs["timeout"],
                             anytype.PREFLIGHT_DEADLINE_SECONDS)
        self.assertEqual(lines, [
            "- Read: `capstan-ticket show 001 --feature smoke`",
            "- Read: `capstan-ticket doc design --feature smoke`",
            "- Read: `capstan-ticket doc decisions --feature smoke`",
        ])

    def test_feature_check_preflight_lists_and_reads_the_plan(self):
        check = tickets.Ticket(id="qa-linux", file=None, title="qa-linux",
                               status="in progress", depends_on=[], blockers=[])
        with mock.patch.object(anytype.workspaces, "run_on", return_value="") as run:
            lines = self.backend.prepare_worker(
                self.host, REPO_KEY, "smoke", check, self.placement)

        run.assert_called_once_with(
            self.host, "/work/smoke/repo", "capstan-ticket list --feature smoke",
            timeout=mock.ANY)
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(run.call_args.kwargs["timeout"],
                             anytype.PREFLIGHT_DEADLINE_SECONDS)
        self.assertEqual(lines, [
            "- Read: `capstan-ticket list --feature smoke`",
            "- Read: `capstan-ticket show <id> --feature smoke`",
            "- Read: `capstan-ticket doc design --feature smoke`",
            "- Read: `capstan-ticket doc decisions --feature smoke`",
        ])

    def test_preflight_retries_until_the_ticket_syncs(self):
        with (mock.patch.object(anytype, "PREFLIGHT_INTERVAL_SECONDS", 0),
              mock.patch.object(anytype.workspaces, "run_on",
                                side_effect=[fleet.FleetError("not yet"), ""]) as run):
            self.backend.prepare_worker(
                self.host, REPO_KEY, "smoke", self.ticket(), self.placement)

        self.assertEqual(run.call_count, 2)

    def test_preflight_stops_at_the_overall_deadline(self):
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        with (mock.patch.object(anytype.time, "monotonic", side_effect=lambda: clock[0]),
              mock.patch.object(anytype.time, "sleep", side_effect=advance),
              mock.patch.object(anytype.workspaces, "run_on",
                                side_effect=fleet.FleetError("not yet")) as run):
            with self.assertRaises(backends.BackendError):
                self.backend.prepare_worker(
                    self.host, REPO_KEY, "smoke", self.ticket(), self.placement)

        self.assertEqual(clock[0], anytype.PREFLIGHT_DEADLINE_SECONDS)
        # Attempts at 0, 3, 6, 9, and 12 seconds; the budget is spent at 15.
        self.assertEqual(run.call_count, 5)
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list],
                         [15, 12, 9, 6, 3])

    def test_preflight_fails_closed_without_leaking_the_key(self):
        clock = [0.0]

        def fail_attempt(*args, **kwargs):
            clock[0] += kwargs["timeout"]
            raise fleet.FleetError(f"down ({API_KEY})")

        with (mock.patch.object(anytype.time, "monotonic", side_effect=lambda: clock[0]),
              mock.patch.object(anytype.workspaces, "run_on",
                                side_effect=fail_attempt)):
            with self.assertRaises(backends.BackendError) as caught:
                self.backend.prepare_worker(
                    self.host, REPO_KEY, "smoke", self.ticket(), self.placement)

        message = str(caught.exception)
        self.assertIn("anytype-cli", message)
        self.assertIn("worker", message)
        self.assertNotIn(API_KEY, message)

    def test_a_slow_paseo_attempt_gets_only_the_remaining_budget(self):
        clock = [0.0]
        timeouts = []

        def slow_run(command, *args, timeout=None, **kwargs):
            timeouts.append(timeout)
            clock[0] += timeout
            raise subprocess.TimeoutExpired(command, timeout)

        with (mock.patch.object(anytype.time, "monotonic", side_effect=lambda: clock[0]),
              mock.patch.object(fleet.subprocess, "run", side_effect=slow_run)):
            with self.assertRaises(backends.BackendError) as caught:
                self.backend.prepare_worker(
                    self.host, REPO_KEY, "smoke", self.ticket(), self.placement)

        self.assertEqual(len(timeouts), 1)
        self.assertAlmostEqual(timeouts[0], anytype.PREFLIGHT_DEADLINE_SECONDS)
        self.assertEqual(clock[0], anytype.PREFLIGHT_DEADLINE_SECONDS)
        self.assertIn("gave no answer in 15 seconds", str(caught.exception))


class RoutingTests(unittest.TestCase):
    def test_an_anytype_entry_passes_its_space_and_project_to_the_backend(self):
        config = {"repos": {REPO_KEY: {"backend": "anytype", "space": SPACE_NAME,
                                       "project": "custom"}}}

        backend = backends.resolve_backend("/repo", REPO_KEY, config=config)

        self.assertIsInstance(backend, anytype.AnytypeBackend)
        self.assertEqual((backend.space_name, backend.project_name),
                         (SPACE_NAME, "custom"))


class StubbedSpaceCliTests(AnytypeTestCase):
    """`capstan-ticket` and `capstan-plan` output against the stubbed Space."""

    def setUp(self):
        super().setUp()
        self.bootstrap()
        for target, name, value in ((cli, "repo_root", Path("/repo")),
                                    (cli, "checkout_key", REPO_KEY),
                                    (cli.backends, "resolve_backend", self.backend)):
            patch = mock.patch.object(target, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, command, *args, stdin=""):
        argv = ["cli.py", command, *args]
        with (mock.patch.object(sys, "argv", argv),
              mock.patch.object(sys, "stdin", io.StringIO(stdin)),
              redirect_stdout(io.StringIO()) as output,
              redirect_stderr(io.StringIO()) as errors):
            result = cli.main()
        self.assertEqual(result, 0, errors.getvalue())
        return output.getvalue()

    def ticket(self, action, *args, stdin=""):
        return self.run_cli("capstan-ticket", action, *args, "--feature", "smoke", stdin=stdin)

    def test_show_prints_one_title_with_or_without_a_body_heading(self):
        self.ticket("feature-create", "--title", "Smoke")
        self.ticket("ticket-create", "--id", "001", "--title", "Build", "--body-file", "-",
                    stdin="# 001 — Build\n\n## Outcome\n\nIt builds.\n")
        self.ticket("ticket-create", "--id", "002", "--title", "Ship", "--body-file", "-",
                    stdin="## Outcome\n\nIt ships.\n")

        self.assertTrue(self.ticket("show", "001").endswith(
            "---\n\n# 001 — Build\n\n## Outcome\n\nIt builds.\n"))
        self.assertTrue(self.ticket("show", "002").endswith(
            "---\n\n# Ship\n\n## Outcome\n\nIt ships.\n"))

    def test_plan_leads_each_available_ticket_with_its_id(self):
        self.ticket("feature-create", "--title", "Smoke")
        self.ticket("ticket-create", "--id", "001", "--title", "Build")
        self.ticket("ticket-create", "--id", "002", "--title", "002 — Ship")

        output = self.run_cli("capstan-plan", "--repo", "/repo", "--feature", "smoke")

        self.assertEqual(output, "Available:\n"
                                 "  001 — Build (any, heavy)\n"
                                 "  002 — Ship (any, heavy)\n")

    def test_doc_decisions_nests_a_titled_feature_doc_under_its_section(self):
        self.ticket("feature-create", "--title", "Smoke")
        self.ticket("doc-set", "decisions", stdin="# Smoke decisions\n\n## D-001 — Keep it\n")

        self.assertEqual(self.ticket("doc", "decisions"),
                         f"# Feature decisions (Anytype Space '{SPACE_NAME}')\n\n"
                         "## Smoke decisions\n\n### D-001 — Keep it\n")
        self.assertEqual(self.ticket("doc", "decisions", "--feature-only"),
                         "# Smoke decisions\n\n## D-001 — Keep it\n")

    def test_write_commands_print_one_line_naming_what_they_wrote(self):
        writes = (
            (("feature-create", "--title", "Smoke"), "", "Created feature smoke.\n"),
            (("ticket-create", "--id", "001", "--title", "Build"), "",
             "Created ticket 001 in smoke.\n"),
            (("ticket-update", "--id", "001", "--blocker", "Wait"), "",
             "Updated ticket 001 in smoke: blockers.\n"),
            (("doc-set", "design"), "# Smoke\n\nDesign.\n", "Replaced the design for smoke.\n"),
            (("doc-append", "decisions", "--file", "-"), "## D-001 — Keep it\n\nWhy.\n",
             "Appended 2 blocks to the decisions for smoke.\n"),
        )
        for args, stdin, expected in writes:
            with self.subTest(command=args[0]):
                self.assertEqual(self.ticket(*args, stdin=stdin), expected)

    def test_ticket_move_cli_moves_group_and_converts_cross_deps(self):
        self.run_cli("capstan-ticket", "feature-create", "--feature", "src", "--title", "Src")
        self.run_cli("capstan-ticket", "feature-create", "--feature", "dst", "--title", "Dst")
        self.run_cli("capstan-ticket", "ticket-create", "--feature", "src",
                     "--id", "001", "--title", "Merge ticket")
        self.run_cli("capstan-ticket", "ticket-create", "--feature", "src",
                     "--id", "002", "--title", "Follow-up 1", "--depends-on", "001")
        self.run_cli("capstan-ticket", "ticket-create", "--feature", "src",
                     "--id", "003", "--title", "Follow-up 2", "--depends-on", "002")

        output = self.run_cli(
            "capstan-ticket", "ticket-move", "--id", "002", "--id", "003",
            "--from", "src", "--to", "dst", "--convert-deps-to-blockers",
        )

        self.assertEqual(
            output,
            "Moved tickets 002, 003 from src to dst "
            "(converted 1 cross-feature dependency to blocker).\n",
        )
        src_list = json.loads(self.run_cli("capstan-ticket", "list", "--feature", "src", "--json"))
        dst_list = json.loads(self.run_cli("capstan-ticket", "list", "--feature", "dst", "--json"))
        self.assertEqual(src_list["errors"], [])
        self.assertEqual(dst_list["errors"], [])
        self.assertEqual([t["id"] for t in src_list["tickets"]], ["001"])
        self.assertEqual([t["id"] for t in dst_list["tickets"]], ["002", "003"])
        self.assertEqual(dst_list["tickets"][0]["blockers"], ["Depends on src/001"])
        self.assertEqual(dst_list["tickets"][1]["depends_on"], ["002"])


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        argv = ["cli.py", "capstan-ticket", *args]
        with (mock.patch.object(sys, "argv", argv),
              redirect_stdout(io.StringIO()) as output,
              redirect_stderr(io.StringIO()) as errors):
            result = cli.main()
        return result, output.getvalue(), errors.getvalue()

    def test_init_space_names_its_space_without_a_repository(self):
        backend = mock.Mock()
        backend.init_space.return_value = {"space": SPACE_NAME, "types": {}}
        with mock.patch.object(cli.backends.anytype, "AnytypeBackend",
                               return_value=backend) as constructor:
            result, output, errors = self.run_cli("init-space", "--space", SPACE_NAME)

        self.assertEqual(result, 0, errors)
        self.assertEqual(json.loads(output)["space"], SPACE_NAME)
        self.assertEqual(constructor.call_args.kwargs["entry"], {"space": SPACE_NAME})


if __name__ == "__main__":
    unittest.main()