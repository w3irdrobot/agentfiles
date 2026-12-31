"""Backend routing and the repo-files backend's read and write operations."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import backends  # noqa: E402
import document  # noqa: E402
import fleet  # noqa: E402
import ticket_files  # noqa: E402
import tickets  # noqa: E402
from backends import repo_files  # noqa: E402


REPO_KEY = "github.com/w3irdrobot/agentfiles"
# A feature-check stand-in, which reads the whole ticket directory.
CHECK = tickets.Ticket(id="qa-linux", file=None, title="qa-linux", status="in progress",
                       depends_on=[], blockers=[])

TICKET = """---
# The id is quoted so YAML keeps it a string.
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: light
preserve_commits: false
---

# 001 — first ticket

The first ticket's body.
"""

# The frontmatter block documented in capstan/tickets.md, comments and all.
TEMPLATE = """---
id: "003"                 # quoted, matches the file's numeric prefix
status: planned           # planned, blocked, in progress, checks pending,
                          # ready for review, done
depends_on: ["001", "002"]
blockers: []              # non-empty strings for anything else in the way
os: any                   # any (default), linux, or macos
workload: heavy           # heavy (default) uses a build slot; light doesn't
preserve_commits: false   # true keeps the ticket's commits instead of squashing
---

# 003 — third ticket

Body.
"""

# The real 003 ticket's frontmatter, block-listed blocker and all.
BLOCKER_003 = ("Alex needs to install and authenticate anytype-cli on agent-node "
               "(running on 127.0.0.1:31012 with a test Space and "
               "~/.config/capstan/anytype.yaml) so the adapter and fixtures are "
               "verified against the live local API")
TICKET_003 = f'''---
id: "003"
status: planned
depends_on: ["002"]
blockers:
  - "{BLOCKER_003}"
os: linux
workload: light
---

# 003 — Implement the anytype backend

Body.
'''


def resolve(config, repo_key=REPO_KEY, tickets_dir=None):
    return backends.resolve_backend("/nowhere/repo", repo_key,
                                    tickets_dir=tickets_dir, config=config)


class ResolveTests(unittest.TestCase):
    def test_no_config_file_routes_every_repo_to_repo_files(self):
        with tempfile.TemporaryDirectory() as home:
            missing = Path(home) / "backends.yaml"
            with mock.patch.object(fleet, "BACKENDS_CONFIG_PATH", missing):
                backend = backends.resolve_backend("/nowhere/repo", REPO_KEY)
        self.assertEqual(backend.name, "repo-files")

    def test_an_unrouted_repo_falls_back_to_repo_files(self):
        config = {"repos": {"github.com/other/*": {"backend": "repo-files"}}}

        self.assertEqual(resolve(config).name, "repo-files")

    def test_an_exact_repo_key_beats_its_glob(self):
        config = {"repos": {REPO_KEY: {"backend": "repo-files"},
                            "github.com/w3irdrobot/*": {"backend": "nope"}}}

        self.assertEqual(resolve(config).name, "repo-files")

    def test_an_exact_repo_key_ignores_case(self):
        entry = {"backend": "anytype", "space": "Personal"}
        config = {"repos": {"GitHub.com/W3irdRobot/AgentFiles": entry}}

        backend = resolve(config)

        self.assertEqual((backend.name, backend.space_name), ("anytype", "Personal"))

    def test_a_glob_ignores_case_in_host_owner_and_repository(self):
        entry = {"backend": "anytype", "space": "Personal"}
        config = {"repos": {"GitHub.com/W3irdRobot/*": entry}}

        backend = resolve(config, repo_key="github.com/W3IRDROBOT/agentfiles")

        self.assertEqual((backend.name, backend.space_name), ("anytype", "Personal"))

    def test_the_longest_glob_wins(self):
        config = {"repos": {"github.com/*": {"backend": "nope"},
                            "github.com/w3irdrobot/*": {"backend": "repo-files"}}}

        self.assertEqual(resolve(config).name, "repo-files")

    def test_an_unknown_backend_name_is_an_error(self):
        config = {"repos": {REPO_KEY: {"backend": "linear"}}}

        with self.assertRaisesRegex(backends.BackendError, "unknown ticket backend 'linear'"):
            resolve(config)

    def test_an_entry_without_a_backend_name_is_an_error(self):
        for entry in ({"space": "Personal"}, "anytype"):
            with self.subTest(entry=entry):
                with self.assertRaisesRegex(backends.BackendError, "backend: name"):
                    resolve({"repos": {REPO_KEY: entry}})

    def test_a_default_stanza_is_refused(self):
        for config in ({"default": {"backend": "repo-files"}},
                       {"repos": {"default": {"backend": "repo-files"}}}):
            with self.subTest(config=config):
                with self.assertRaisesRegex(backends.BackendError, "default: stanza"):
                    resolve(config)

    def test_a_config_that_isnt_a_mapping_is_refused(self):
        with self.assertRaisesRegex(backends.BackendError, "repos"):
            resolve(["repo-files"])

    def test_an_explicit_tickets_dir_forces_repo_files(self):
        config = {"repos": {REPO_KEY: {"backend": "nope"}}}

        backend = resolve(config, tickets_dir="/elsewhere")

        self.assertEqual((backend.name, str(backend.override)), ("repo-files", "/elsewhere"))


class ConfigLoadTests(unittest.TestCase):
    def test_a_missing_file_means_no_routing(self):
        with tempfile.TemporaryDirectory() as home:
            missing = Path(home) / "backends.yaml"
            with mock.patch.object(fleet, "BACKENDS_CONFIG_PATH", missing):
                self.assertEqual(fleet.load_backends_config(), {})

    def test_the_file_parses_to_its_repos_mapping(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "backends.yaml"
            path.write_text("repos:\n  github.com/o/*:\n    backend: repo-files\n")
            with mock.patch.object(fleet, "BACKENDS_CONFIG_PATH", path):
                config = fleet.load_backends_config()
        self.assertEqual(config["repos"]["github.com/o/*"]["backend"], "repo-files")


class RepoFilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.docs = self.repo / "docs/designs/feat"
        self.tickets = self.docs / "tickets"
        self.tickets.mkdir(parents=True)
        self.backend = repo_files.RepoFilesBackend(self.repo)
        (self.docs / "design.md").write_text("# Design\n\nDo the thing.\n")
        (self.docs / "decisions.md").write_text("# Decisions\n\nD-001 accepted.\n")
        (self.tickets / "001-first.md").write_text(TICKET)
        (self.tickets / "ENG-142-second.md").write_text(TICKET.replace('"001"', '"ENG-142"'))

    def plan(self):
        return tickets.build_plan(self.backend.read_plan(REPO_KEY, "feat")[0])

    def create_ticket(self, ticket_id, title, **fields):
        metadata = {"status": "planned", "depends_on": [], "blockers": [],
                    **tickets.DEFAULTS, **fields}
        record = document.TicketRecord(id=ticket_id, title=title,
                                       body=document.Document([]), **metadata)
        return self.backend.ticket_create(REPO_KEY, "feat", record)

    def test_read_plan_returns_documents_build_plan_accepts(self):
        plan = self.plan()

        self.assertEqual(plan.errors, [])
        self.assertEqual([ticket.id for ticket in plan.tickets], ["001", "ENG-142"])

    def test_read_plan_reports_a_missing_ticket_directory(self):
        documents, errors = self.backend.read_plan(REPO_KEY, "nope")

        self.assertEqual(documents, [])
        self.assertIn("ticket directory is missing", errors[0])

    def test_read_ticket_separates_the_title_from_the_body(self):
        record = self.backend.read_ticket(REPO_KEY, "feat", "001")

        self.assertEqual(record, document.TicketRecord(
            id="001", title="001 — first ticket", status="planned", depends_on=[], blockers=[],
            os="any", workload="light", preserve_commits=False,
            body=document.parse_markdown("The first ticket's body.\n")))

    def test_read_ticket_names_a_missing_ticket(self):
        with self.assertRaisesRegex(backends.BackendError, "no ticket 009"):
            self.backend.read_ticket(REPO_KEY, "feat", "009")

    def test_read_ticket_refuses_an_ambiguous_id(self):
        (self.tickets / "001-also.md").write_text(TICKET)

        with self.assertRaisesRegex(backends.BackendError, "matches several files"):
            self.backend.read_ticket(REPO_KEY, "feat", "001")

    def test_read_ticket_picks_the_exact_id_among_prefix_overlaps(self):
        (self.tickets / "ENG-142-fix-thing.md").write_text(
            TICKET.replace('"001"', '"ENG-142-fix"'))

        self.assertEqual(self.backend.read_ticket(REPO_KEY, "feat", "ENG-142").id, "ENG-142")
        self.assertEqual(self.backend.read_ticket(REPO_KEY, "feat", "ENG-142-fix").id,
                         "ENG-142-fix")

    def test_read_ticket_refuses_an_invalid_id(self):
        for ticket_id in ("", "qa-linux", "001 x"):
            with self.subTest(ticket_id=ticket_id):
                with self.assertRaisesRegex(backends.BackendError, "id"):
                    self.backend.read_ticket(REPO_KEY, "feat", ticket_id)

    def test_read_design_returns_the_title_and_document(self):
        record = self.backend.read_design(REPO_KEY, "feat")

        self.assertEqual(record, document.DesignRecord(
            "feat", "Design", None, document.parse_markdown("# Design\n\nDo the thing.\n")))

    def test_read_design_names_a_missing_design(self):
        (self.docs / "design.md").unlink()

        with self.assertRaisesRegex(backends.BackendError, "design.md is missing"):
            self.backend.read_design(REPO_KEY, "feat")

    def test_read_decisions_carries_project_and_feature_documents_and_sources(self):
        project = "# Project decisions\n\nD-9 keep it small.\n"
        (self.repo / "docs/decisions.md").write_text(project)

        record = self.backend.read_decisions(REPO_KEY, "feat")

        self.assertEqual(record, document.DecisionsRecord(
            "feat", project=document.parse_markdown(project), project_source="docs/decisions.md",
            feature_doc=document.parse_markdown("# Decisions\n\nD-001 accepted.\n"),
            feature_source="docs/designs/feat/decisions.md"))

    def test_read_decisions_has_no_project_document_when_it_is_missing(self):
        record = self.backend.read_decisions(REPO_KEY, "feat")

        self.assertIsNone(record.project)
        self.assertIsNone(record.project_source)
        self.assertIsNotNone(record.feature_doc)

    def test_read_decisions_feature_only_skips_even_an_invalid_project_doc(self):
        (self.repo / "docs/decisions.md").write_text("##### Unsupported heading\n")

        record = self.backend.read_decisions(REPO_KEY, "feat", feature_only=True)

        self.assertIsNone(record.project)
        self.assertEqual(record.feature_doc,
                         document.parse_markdown("# Decisions\n\nD-001 accepted.\n"))

    def test_read_decisions_feature_only_is_empty_without_a_feature_doc(self):
        (self.docs / "decisions.md").unlink()
        (self.repo / "docs/decisions.md").write_text("Project rule.\n")

        self.assertEqual(
            self.backend.read_decisions(REPO_KEY, "feat", feature_only=True),
            document.DecisionsRecord("feat"))

    def test_read_decisions_feature_only_requires_the_feature_directory(self):
        with self.assertRaisesRegex(backends.BackendError, "missing is missing"):
            self.backend.read_decisions(REPO_KEY, "missing", feature_only=True)

    def test_a_feature_name_that_escapes_the_docs_is_refused(self):
        with self.assertRaisesRegex(backends.BackendError, "may use only"):
            self.backend.read_design(REPO_KEY, "../secrets")

    def test_set_status_updates_only_the_status_line(self):
        self.backend.set_status(REPO_KEY, "feat", "001", "in progress")

        text = (self.tickets / "001-first.md").read_text()
        changed = [(before, after) for before, after
                   in zip(TICKET.splitlines(), text.splitlines()) if before != after]
        self.assertEqual(changed, [("status: planned", "status: in progress")])

    def test_set_status_handles_the_documented_ticket_template(self):
        (self.tickets / "003-third.md").write_text(TEMPLATE)

        self.backend.set_status(REPO_KEY, "feat", "003", "in progress")

        text = (self.tickets / "003-third.md").read_text()
        self.assertIn("status: in progress", text)
        self.assertIn("# ready for review, done", text)
        frontmatter, _ = ticket_files.parse_frontmatter(text, "003-third.md")
        self.assertEqual(frontmatter["status"], "in progress")

    def test_ticket_update_refuses_a_value_that_cant_be_one_line(self):
        with self.assertRaisesRegex(backends.BackendError, "one frontmatter line"):
            self.backend.ticket_update(REPO_KEY, "feat", "001",
                                       {"blockers": ["needs a decision\nand another"]})

    def test_set_status_refuses_an_unknown_status(self):
        with self.assertRaisesRegex(backends.BackendError, "status must be one of"):
            self.backend.set_status(REPO_KEY, "feat", "001", "banana")

    def test_feature_create_writes_the_docs_directory(self):
        docs = self.backend.feature_create(
            REPO_KEY, "new", "New", document.parse_markdown("# Design\n"),
            document.parse_markdown("# Decisions\n"))

        self.assertEqual(docs, self.repo / "docs/designs/new")
        self.assertEqual(sorted(path.name for path in docs.iterdir()),
                         ["decisions.md", "design.md"])

    def test_feature_create_skips_decisions_when_none_is_given(self):
        docs = self.backend.feature_create(REPO_KEY, "new", "New", document.Document([]))

        self.assertEqual([path.name for path in docs.iterdir()], ["design.md"])

    def test_feature_create_refuses_an_existing_feature(self):
        with self.assertRaisesRegex(backends.BackendError, "already exists"):
            self.backend.feature_create(REPO_KEY, "feat", "Existing", document.Document([]))

    def test_ticket_create_writes_a_ticket_the_plan_accepts(self):
        path = self.create_ticket("010", "Add a thing", depends_on=["001"])

        self.assertEqual(path.name, "010-add-a-thing.md")
        plan = self.plan()
        self.assertEqual(plan.errors, [])
        self.assertIn("010", [ticket.id for ticket in plan.tickets])

    def test_ticket_create_writes_the_documented_fields(self):
        path = self.create_ticket("010", "Add a thing")

        frontmatter, body = ticket_files.parse_frontmatter(path.read_text(), path.name)
        self.assertEqual(frontmatter, {"id": "010", "status": "planned", "depends_on": [],
                                       "blockers": [], "os": "any", "workload": "heavy",
                                       "preserve_commits": False})
        self.assertEqual(ticket_files.first_heading(body), "Add a thing")

    def test_ticket_create_refuses_a_taken_id(self):
        with self.assertRaisesRegex(backends.BackendError, "already exists"):
            self.create_ticket("001", "Again")

    def test_ticket_create_allows_an_id_another_ticket_prefixes(self):
        (self.tickets / "sc-123-fix-thing.md").write_text(
            TICKET.replace('"001"', '"sc-123-fix"'))

        path = self.create_ticket("sc-123", "Core work")

        self.assertEqual(path.name, "sc-123-core-work.md")

    def test_ticket_create_refuses_a_destination_another_ticket_lands_on(self):
        self.create_ticket("sc-123-fix", "Long Id")

        with self.assertRaisesRegex(backends.BackendError, "can't create.*already exists"):
            self.create_ticket("sc-123", "Fix Long Id")

    def test_ticket_create_refuses_to_overwrite_an_unreadable_file(self):
        (self.tickets / "001-first.md").write_text("not frontmatter at all\n")

        with self.assertRaisesRegex(backends.BackendError, "can't create"):
            self.create_ticket("001", "First")

    def test_ticket_update_refuses_unknown_fields(self):
        with self.assertRaisesRegex(backends.BackendError, "unknown ticket field"):
            self.backend.ticket_update(REPO_KEY, "feat", "001", {"sprint": 3})

    def test_ticket_create_refuses_fields_the_plan_would_reject(self):
        with self.assertRaisesRegex(backends.BackendError, "status must be one of"):
            self.create_ticket("010", "Add a thing", status="banana")

    def test_ticket_create_refuses_an_empty_title(self):
        with self.assertRaisesRegex(backends.BackendError, "non-empty title"):
            self.create_ticket("010", "  ")

    def test_ticket_update_changes_fields_in_place(self):
        self.backend.ticket_update(REPO_KEY, "feat", "001",
                                   {"status": "done", "depends_on": ["ENG-142"]})

        text = (self.tickets / "001-first.md").read_text()
        self.assertIn("status: done", text)
        self.assertIn("depends_on: [ENG-142]", text)
        self.assertIn("# The id is quoted so YAML keeps it a string.", text)
        frontmatter, _ = ticket_files.parse_frontmatter(text, "001-first.md")
        self.assertEqual((frontmatter["status"], frontmatter["depends_on"]),
                         ("done", ["ENG-142"]))

    def test_ticket_update_adds_a_missing_field_at_the_end_of_the_block(self):
        bare = ('---\nid: "002"\nstatus: planned\ndepends_on: []\nblockers: []\n---\n\n'
                "# 002\n")
        (self.tickets / "002-bare.md").write_text(bare)

        self.backend.ticket_update(REPO_KEY, "feat", "002", {"os": "linux"})

        text = (self.tickets / "002-bare.md").read_text()
        self.assertIn("blockers: []\nos: linux\n---", text)

    def test_ticket_update_refuses_a_changed_id(self):
        with self.assertRaisesRegex(backends.BackendError, "id can't change"):
            self.backend.ticket_update(REPO_KEY, "feat", "001", {"id": "003"})

    def test_ticket_update_refuses_fields_the_plan_would_reject(self):
        with self.assertRaisesRegex(backends.BackendError, "status must be one of"):
            self.backend.ticket_update(REPO_KEY, "feat", "001", {"status": "banana"})

    def test_ticket_update_replaces_the_body_when_given_one(self):
        self.backend.ticket_update(
            REPO_KEY, "feat", "001", {},
            body=document.parse_markdown("# 001 — rewritten\n\nNew body.\n"))

        text = (self.tickets / "001-first.md").read_text()
        self.assertIn("New body.", text)
        self.assertNotIn("first ticket's body", text)
        self.assertIn("id: \"001\"", text)

    def test_ticket_update_clears_a_block_listed_blocker(self):
        (self.tickets / "003-anytype.md").write_text(TICKET_003)

        self.backend.ticket_update(REPO_KEY, "feat", "003", {"blockers": []})

        text = (self.tickets / "003-anytype.md").read_text()
        self.assertIn("blockers: []", text)
        self.assertNotIn("anytype-cli", text)
        self.assertIn("os: linux", text)
        frontmatter, _ = ticket_files.parse_frontmatter(text, "003-anytype.md")
        self.assertEqual(frontmatter["blockers"], [])

    def test_doc_set_replaces_the_design(self):
        path = self.backend.doc_set(REPO_KEY, "feat", "design",
                                    document.parse_markdown("# Design v2\n"))

        self.assertEqual(path.read_text(), "# Design v2\n")

    def test_doc_set_creates_a_missing_feature_doc(self):
        path = self.backend.doc_set(REPO_KEY, "fresh", "decisions",
                                    document.parse_markdown("# Decisions\n"))

        self.assertEqual(path, self.repo / "docs/designs/fresh/decisions.md")

    def test_doc_set_refuses_an_unknown_kind(self):
        with self.assertRaisesRegex(backends.BackendError, "unknown doc kind"):
            self.backend.doc_set(REPO_KEY, "feat", "readme", document.Document([]))

    def test_doc_append_preserves_existing_bytes_in_both_documents(self):
        body = document.parse_markdown("## Added\n\nWrapped\nparagraph.\n")
        cases = (
            ("design", b"# Design\r\n\r\nA wrapped\r\nparagraph.\r\n", b"\r\n"),
            ("decisions", b"A wrapped\nparagraph.", b"\n\n"),
        )
        for kind, original, separator in cases:
            with self.subTest(kind=kind):
                path = self.docs / f"{kind}.md"
                path.write_bytes(original)

                self.backend.doc_append(REPO_KEY, "feat", kind, body)

                self.assertEqual(path.read_bytes(), original + separator
                                 + b"## Added\n\nWrapped paragraph.\n")

    def test_doc_append_creates_decisions_for_an_existing_feature(self):
        (self.docs / "decisions.md").unlink()

        path = self.backend.doc_append(REPO_KEY, "feat", "decisions",
                                       document.parse_markdown("A decision.\n"))

        self.assertEqual(path.read_text(), "A decision.\n")

    def test_doc_append_requires_the_design_to_exist(self):
        path = self.docs / "design.md"
        path.unlink()

        with self.assertRaisesRegex(backends.BackendError, "design.md is missing"):
            self.backend.doc_append(REPO_KEY, "feat", "design", document.Document([]))
        self.assertFalse(path.exists())

    def test_doc_append_requires_the_feature_to_exist(self):
        with self.assertRaisesRegex(backends.BackendError, "absent is missing"):
            self.backend.doc_append(REPO_KEY, "absent", "decisions", document.Document([]))
        self.assertFalse((self.docs.parent / "absent").exists())

    def test_close_feature_is_a_no_op(self):
        self.assertIsNone(self.backend.close_feature(REPO_KEY, "feat"))

        self.assertEqual((self.docs / "design.md").read_text(), "# Design\n\nDo the thing.\n")

    def test_list_projects_reports_this_repo_and_its_features(self):
        (self.repo / "docs/designs/other").mkdir(parents=True)

        self.assertEqual(self.backend.list_projects(REPO_KEY),
                         [{"repo_key": REPO_KEY, "backend": "repo-files",
                           "features": ["feat", "other"]}])

    def test_docs_ref_is_the_repo_relative_docs_directory(self):
        self.assertEqual(self.backend.docs_ref(REPO_KEY, "feat"), "docs/designs/feat")

    def test_prepare_worker_points_at_the_ticket_file(self):
        ticket = next(t for t in self.plan().tickets if t.id == "001")

        lines = self.backend.prepare_worker("agent-node", REPO_KEY, "feat", ticket, {})

        self.assertEqual(lines, ["- Read: `docs/designs/feat/tickets/001-first.md` "
                                 "(relative to the repository root)"])

    def test_prepare_worker_points_a_feature_check_at_the_whole_directory(self):
        lines = self.backend.prepare_worker("agent-node", REPO_KEY, "feat", CHECK, {})

        self.assertEqual(lines, ["- Read: `docs/designs/feat/tickets` "
                                 "(relative to the repository root)"])

    def test_prepare_worker_refuses_a_tickets_dir_outside_the_repo(self):
        backend = repo_files.RepoFilesBackend(self.repo, tickets_dir=self.repo.parent / "elsewhere")

        with self.assertRaisesRegex(backends.BackendError, "isn't inside the repository"):
            backend.prepare_worker("agent-node", REPO_KEY, "feat", CHECK, {})

    def test_ticket_move_moves_group_preserves_body_and_intra_deps(self):
        self.backend.feature_create(REPO_KEY, "dst", "Destination", document.parse_markdown("# Dst\n"))
        self.create_ticket("002", "Follow-up A", blockers=["Post-merge"])
        self.create_ticket("003", "Follow-up B", depends_on=["002"])
        original_002 = (self.tickets / "002-follow-up-a.md").read_text()

        result = self.backend.ticket_move(REPO_KEY, "feat", "dst", ["002", "003"])

        self.assertEqual(result, {"moved": ["002", "003"], "converted_dependencies": 0})
        self.assertFalse((self.tickets / "002-follow-up-a.md").exists())
        self.assertEqual(
            (self.repo / "docs/designs/dst/tickets/002-follow-up-a.md").read_text(),
            original_002,
        )
        dst_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "dst")[0])
        self.assertEqual(dst_plan.errors, [])
        self.assertEqual([t.id for t in dst_plan.tickets], ["002", "003"])
        self.assertEqual(dst_plan.tickets[1].depends_on, ["002"])

    def test_ticket_move_fails_on_cross_deps_unless_converting_to_blockers(self):
        self.backend.feature_create(REPO_KEY, "dst", "Destination", document.parse_markdown("# Dst\n"))
        self.create_ticket("002", "Follow-up", depends_on=["001"])
        self.create_ticket("003", "Still in feat", depends_on=["002"])

        with self.assertRaisesRegex(backends.BackendError, "--convert-deps-to-blockers"):
            self.backend.ticket_move(REPO_KEY, "feat", "dst", ["002"])
        self.assertTrue((self.tickets / "002-follow-up.md").exists())

        result = self.backend.ticket_move(
            REPO_KEY, "feat", "dst", ["002"], convert_deps_to_blockers=True)

        self.assertEqual(result, {"moved": ["002"], "converted_dependencies": 2})
        src_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "feat")[0])
        dst_plan = tickets.build_plan(self.backend.read_plan(REPO_KEY, "dst")[0])
        self.assertEqual(src_plan.errors, [])
        self.assertEqual(dst_plan.errors, [])
        stay_003 = next(t for t in src_plan.tickets if t.id == "003")
        self.assertEqual((stay_003.depends_on, stay_003.blockers), ([], ["Depends on dst/002"]))
        moved_002 = next(t for t in dst_plan.tickets if t.id == "002")
        self.assertEqual((moved_002.depends_on, moved_002.blockers), ([], ["Depends on feat/001"]))

    def test_ticket_move_refuses_collision_missing_feature_or_tickets_override(self):
        self.backend.feature_create(REPO_KEY, "dst", "Destination", document.parse_markdown("# Dst\n"))
        self.backend.ticket_create(
            REPO_KEY, "dst",
            document.TicketRecord(id="001", title="Taken", status="planned",
                                  depends_on=[], blockers=[], body=document.Document([]),
                                  **tickets.DEFAULTS))

        with self.assertRaisesRegex(backends.BackendError, "001 already exists in dst"):
            self.backend.ticket_move(REPO_KEY, "feat", "dst", ["001"])
        with self.assertRaisesRegex(backends.BackendError, "is missing"):
            self.backend.ticket_move(REPO_KEY, "feat", "missing", ["001"])

        override_backend = repo_files.RepoFilesBackend(self.repo, tickets_dir=self.tickets)
        with self.assertRaisesRegex(backends.BackendError, "override"):
            override_backend.ticket_move(REPO_KEY, "feat", "dst", ["001"])


if __name__ == "__main__":
    unittest.main()
