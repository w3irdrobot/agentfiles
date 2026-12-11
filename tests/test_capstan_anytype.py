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


class AnytypeStub:
    """Just enough of API v2 for the backend, shaped like the fixtures."""

    def __init__(self):
        self.properties = {}
        self.types = {}
        self.objects = {}
        self.counter = 0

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
                   "body": "", "blocks": []}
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
                lines = [f"# {obj['name']}   "]
                lines.extend(f"{line}   " for line in obj["body"].splitlines())
                result = fixture("ticket_markdown.json")
                result.update({"id": object_id, "type": obj["type"],
                               "markdown": "\n".join(lines) + "\n"})
                return 200, result
            result = fixture("ticket_object.json")
            result.update({
                "id": object_id,
                "type": obj["type"],
                "properties": {**copy.deepcopy(obj["properties"]), "name": obj["name"]},
                "blocks": [{"id": block, "type": "paragraph", "text": ""}
                           for block in obj["blocks"]],
            })
            return 200, result
        if method == "PATCH":
            for op in body.get("ops", []):
                self.apply_op(obj, op)
            return 200, {"etag": "etag-fixture", "diff_stats": {}}
        if method == "DELETE":
            del self.objects[object_id]
            return 200, {"id": object_id, "permanent": True}
        return 405, self.error("method", "not allowed")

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
        elif kind == "delete_block":
            block_id = op.get("id")
            if block_id in obj["blocks"]:
                obj["blocks"].remove(block_id)
            if not obj["blocks"]:
                obj["body"] = ""
        elif kind == "insert_blocks":
            markdown = op.get("markdown") or ""
            obj["body"] = "\n".join(part for part in (obj["body"], markdown) if part)
            obj["blocks"].extend(self.new_id("block") for _ in markdown.splitlines())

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

    def test_captured_markdown_uses_anytype_hard_break_lines(self):
        markdown = fixture("ticket_markdown.json")["markdown"]

        self.assertTrue(markdown.startswith("# First ticket"))
        self.assertIn("   \n", markdown)

    def test_captured_decisions_keep_paragraphs_lists_and_fenced_code(self):
        markdown = fixture("decisions_markdown.json")["markdown"]
        blocks = fixture("decisions_blocks.json")["blocks"]

        cleaned = anytype.clean_markdown(
            markdown, "Paragraph decisions", anytype.code_languages(blocks))

        self.assertEqual(cleaned, """First paragraph with **bold** text.

Second paragraph with *italic* text.

Third paragraph here.

- item one
- item two

```python
print("hi")
```
""")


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
            {anytype.PROP_PROJECT: [self.project["id"]]}, "Project rule.\n")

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

    def test_doc_append_keeps_existing_design_blocks(self):
        self.create_feature("smoke", "Smoke")
        original = document.parse_markdown("Original design.")
        feature_id = self.backend.doc_set(REPO_KEY, "smoke", "design", original)
        original_ids = list(self.app.objects[feature_id]["blocks"])
        extra = document.parse_markdown("More context.")

        self.backend.doc_append(REPO_KEY, "smoke", "design", extra)

        blocks = self.app.objects[feature_id]["blocks"]
        self.assertEqual(blocks[:len(original_ids)], original_ids)
        record = self.backend.read_design(REPO_KEY, "smoke")
        self.assertEqual(record.body, document.Document([*original.blocks, *extra.blocks]))

    def test_doc_append_creates_missing_feature_decisions(self):
        self.create_feature("smoke", "Smoke")
        extra = document.parse_markdown("A decision.")

        self.backend.doc_append(REPO_KEY, "smoke", "decisions", extra)

        self.assertEqual(self.backend.read_decisions(REPO_KEY, "smoke").feature_doc, extra)

    def test_project_decisions_linked_only_by_relation_are_included(self):
        self.create_feature("smoke", "Smoke")
        decisions_id = self.backend.create_object(
            self.backend.space_id(), anytype.DECISIONS_TYPE, "Loose decisions",
            {}, "Project rule from a relation.\n")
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
            {anytype.PROP_PROJECT: [self.project["id"]]}, "Project rule.\n")

        record = self.backend.read_decisions(REPO_KEY, "smoke", feature_only=True)

        self.assertIsNone(record.project)
        self.assertEqual(record.feature_doc, document.parse_markdown("Feature rule."))

    def test_blockers_stay_one_per_line(self):
        self.create_feature("smoke", "Smoke")

        with self.assertRaisesRegex(backends.BackendError, "one line"):
            self.create_ticket("smoke", "001", "First", blockers=["two\nlines"])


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