"""Ticket CLI reads and writes through repo-files and a configured external backend."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import document  # noqa: E402


class TicketCliFixture(unittest.TestCase):
    KEY = "example.invalid/test/repo"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name).resolve()
        self.repo = self.folder / "repo"
        cli.gitops.git(self.folder, "init", "--quiet", str(self.repo))
        cli.gitops.git(self.repo, "remote", "add", "origin", f"https://{self.KEY}.git")
        self.docs = self.repo / "docs/designs/f"
        self.config = {}
        patch = mock.patch.object(cli.fleet, "load_backends_config", return_value=self.config)
        patch.start()
        self.addCleanup(patch.stop)

    def run_cli(self, command, *args, stdin="", expected=0):
        argv = ["cli.py", command, *args]
        with (mock.patch.object(sys, "argv", argv),
              mock.patch.object(sys, "stdin", io.StringIO(stdin)),
              redirect_stdout(io.StringIO()) as output,
              redirect_stderr(io.StringIO()) as errors):
            result = cli.main()
        self.assertEqual(result, expected, errors.getvalue())
        return output.getvalue(), errors.getvalue()

    def ticket(self, action, *args, **options):
        return self.run_cli("capstan-ticket", action, *args, "--feature", "f",
                            "--repo", str(self.repo), **options)

    def write_body(self, text):
        path = self.folder / "body.md"
        path.write_text(text)
        return str(path)


class RepoFilesTicketCliTests(TicketCliFixture):
    def test_feature_create_and_doc_read_the_markdown_body(self):
        design = "# Design\n\nSome context.\n"
        body_file = self.write_body(design)
        self.ticket("feature-create", "--title", "Feature", "--body-file", body_file)

        self.assertEqual(self.ticket("doc", "design")[0], design)

    def test_doc_set_and_doc_include_both_decisions(self):
        project = self.repo / "docs/decisions.md"
        project.parent.mkdir()
        project.write_text("Project rule.\n")
        feature_body = self.write_body("Feature rule.\n")
        self.ticket("doc-set", "decisions", "--file", feature_body)

        output, _ = self.ticket("doc", "decisions")
        self.assertEqual(output, "# Project decisions (docs/decisions.md)\n\nProject rule.\n\n"
                                 "# Feature decisions (docs/designs/f/decisions.md)\n\n"
                                 "Feature rule.\n")

        feature_only, _ = self.ticket("doc", "decisions", "--feature-only")
        self.assertEqual(feature_only, "Feature rule.\n")

    def test_doc_feature_only_is_empty_when_the_feature_has_no_decisions(self):
        project = self.repo / "docs/decisions.md"
        self.docs.mkdir(parents=True)
        project.write_text("Project rule.\n")

        output, _ = self.ticket("doc", "decisions", "--feature-only")

        self.assertEqual(output, "")

    def test_doc_feature_only_fails_when_the_feature_is_missing(self):
        output, error = self.ticket("doc", "decisions", "--feature-only", expected=1)

        self.assertEqual(output, "")
        self.assertIn(f"{self.docs} is missing", error)

    def test_doc_decisions_fails_when_neither_document_exists(self):
        self.docs.mkdir(parents=True)

        output, error = self.ticket("doc", "decisions", "--json", expected=1)

        self.assertEqual(output, "")
        self.assertIn("no decisions doc", error)

    def test_doc_feature_only_is_refused_for_the_design(self):
        output, error = self.ticket("doc", "design", "--feature-only", expected=1)

        self.assertEqual(output, "")
        self.assertIn("--feature-only only applies to `doc decisions`", error)

    def test_doc_set_accepts_stdin(self):
        design = "# Replaced design\n"
        self.ticket("doc-set", "design", stdin=design)

        self.assertEqual((self.docs / "design.md").read_text(), design)

    def test_write_commands_reject_frontmatter_and_unsupported_markdown(self):
        writes = (
            ("feature-create", "--title", "Build", "--body-file", "-"),
            ("ticket-create", "--id", "001", "--title", "Build", "--body-file", "-"),
            ("ticket-update", "--id", "001", "--body-file", "-"),
            ("doc-set", "decisions", "--file", "-"),
            ("doc-append", "decisions", "--file", "-"),
        )
        header = "---\nstatus: blocked\n---\n"
        cases = (
            (header, "settings go in flags"),
            ("\n" + header, "settings go in flags"),
            ("\ufeff" + header, "settings go in flags"),
            ("##### Too deep\n", "heading"),
        )
        for command in writes:
            for body, message in cases:
                with self.subTest(command=command[0], body=body):
                    output, error = self.ticket(*command, stdin=body, expected=1)
                    self.assertEqual(output, "")
                    self.assertIn(message, error)
                    self.assertNotIn("Traceback", error)

    def test_ticket_update_refuses_a_frontmatter_body_on_stdin(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build")

        output, error = self.ticket("ticket-update", "--id", "001", "--body-file", "-",
                                    stdin="---\nstatus: done\n---\n", expected=1)

        self.assertEqual(output, "")
        self.assertIn("settings go in flags", error)
        self.assertIn("status: planned", self.ticket("show", "001")[0])

    def test_doc_set_rejects_malformed_json_and_invalid_documents(self):
        for data, message in (("{", "line 1"), ('{"blocks": null}', "must be an array")):
            with self.subTest(data=data):
                output, error = self.ticket("doc-set", "decisions", "--format", "json",
                                            stdin=data, expected=1)
                self.assertEqual(output, "")
                self.assertIn(message, error)
                self.assertNotIn("Traceback", error)

    def test_design_create_and_read_with_json(self):
        body = document.parse_markdown("# Design\n\nSome context.\n")
        path = self.write_body(json.dumps(body.to_dict()))
        self.ticket("feature-create", "--title", "Design", "--body-file", path, "--format", "json")

        output, _ = self.ticket("doc", "design", "--json")

        self.assertEqual(json.loads(output),
                         document.DesignRecord("f", "Design", None, body).to_dict())

    def test_ticket_create_and_show_with_json(self):
        body = document.parse_markdown("- [x] First step\n")
        self.ticket("ticket-create", "--id", "001", "--title", "Build", "--body-file", "-",
                    "--format", "json", stdin=json.dumps(body.to_dict()))

        output, _ = self.ticket("show", "001", "--json")

        self.assertEqual(json.loads(output), {
            "id": "001", "title": "Build", "status": "planned", "depends_on": [], "blockers": [],
            "os": "any", "workload": "heavy", "preserve_commits": False, "body": body.to_dict(),
        })

    def test_ticket_update_with_json_keeps_the_title_when_only_body_is_given(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build")
        body = document.parse_markdown("## Outcome\n\nThe new body.\n")
        self.ticket("ticket-update", "--id", "001", "--body-file", "-", "--format", "json",
                    stdin=json.dumps(body.to_dict()))

        output, _ = self.ticket("show", "001", "--json")

        record = document.TicketRecord.from_dict(json.loads(output))
        self.assertEqual(record.title, "Build")
        self.assertEqual(record.body, body)

    def test_decisions_set_and_append_with_json(self):
        project_body = document.parse_markdown("Project rule.")
        project = self.repo / "docs/decisions.md"
        project.parent.mkdir()
        project.write_text(document.render_markdown(project_body))
        first = document.parse_markdown("First decision.")
        second = document.parse_markdown("Second decision.")
        self.ticket("doc-set", "decisions", "--format", "json", stdin=json.dumps(first.to_dict()))
        self.ticket("doc-append", "decisions", "--file", "-", "--format", "json",
                    stdin=json.dumps(second.to_dict()))

        output, _ = self.ticket("doc", "decisions", "--json")
        feature_body = document.Document([*first.blocks, *second.blocks])
        self.assertEqual(json.loads(output), document.DecisionsRecord(
            "f", project=project_body, project_source="docs/decisions.md",
            feature_doc=feature_body, feature_source="docs/designs/f/decisions.md").to_dict())

        output, _ = self.ticket("doc", "decisions", "--feature-only", "--json")
        self.assertEqual(json.loads(output), document.DecisionsRecord(
            "f", feature_doc=feature_body, feature_source="docs/designs/f/decisions.md").to_dict())

    def test_doc_append_with_markdown_keeps_wrapped_lines(self):
        design = "# Build\n\nKeep these\nlines.\n"
        self.docs.mkdir(parents=True)
        path = self.docs / "design.md"
        path.write_text(design)
        addition = self.write_body("## Gaps\n\nStill open.\n")

        self.ticket("doc-append", "design", "--file", addition)

        self.assertEqual(path.read_text(), design + "\n## Gaps\n\nStill open.\n")

    def test_ticket_create_and_list_report_all_fields(self):
        self.ticket("ticket-create", "--id", "001", "--title", "First ticket")
        self.ticket("ticket-create", "--id", "ENG-142", "--title", "Second ticket",
                    "--depends-on", "001", "--blocker", "Wait for approval",
                    "--os", "linux", "--workload", "light", "--preserve-commits",
                    "--body-file", "-", stdin="Second ticket details.\n")

        output, _ = self.ticket("list", "--json")
        result = json.loads(output)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["available"], ["001"])
        self.assertEqual(result["tickets"][1], {
            "id": "ENG-142", "file": "ENG-142-second-ticket.md", "title": "Second ticket",
            "status": "planned", "depends_on": ["001"], "blockers": ["Wait for approval"],
            "os": "linux", "workload": "light", "preserve_commits": True, "available": False,
        })
        self.assertIn("# Second ticket\n\nSecond ticket details.\n",
                      self.ticket("show", "ENG-142")[0])

    def test_ticket_update_clears_fields_without_resetting_unspecified_values(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build", "--os", "macos",
                    "--depends-on", "002", "--blocker", "Wait", "--preserve-commits")
        self.ticket("ticket-update", "--id", "001", "--clear-depends-on", "--clear-blockers",
                    "--no-preserve-commits", "--status", "in progress", "--body-file", "-",
                    stdin="\n# Updated title\n")

        output, _ = self.ticket("list")
        self.assertEqual(output, "001\tin progress\tUpdated title\n")
        output, _ = self.ticket("list", "--json")
        ticket = json.loads(output)["tickets"][0]
        self.assertEqual((ticket["depends_on"], ticket["blockers"]), ([], []))
        self.assertEqual(ticket["os"], "macos")
        self.assertFalse(ticket["preserve_commits"])

    def test_show_prints_one_title_when_the_body_has_its_own(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build", "--body-file", "-",
                    stdin="# 001 — Build\n\n## Outcome\n\nIt builds.\n")

        output, _ = self.ticket("show", "001")

        self.assertTrue(output.endswith("---\n\n# 001 — Build\n\n## Outcome\n\nIt builds.\n"),
                        output)
        self.assertEqual(self.ticket("list")[0], "001\tplanned\t001 — Build\n")

    def test_plan_keeps_titles_that_already_lead_with_the_id(self):
        self.ticket("ticket-create", "--id", "001", "--title", "001 — Build")
        self.ticket("ticket-create", "--id", "002", "--title", "Ship")

        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f")

        self.assertEqual(output, "Available:\n"
                                 "  001 — Build (any, heavy)\n"
                                 "  002 — Ship (any, heavy)\n")

    def test_plan_warns_when_feature_has_externally_blocked_tickets(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Merge work")
        self.ticket("ticket-create", "--id", "002", "--title", "Post-merge rollout",
                    "--blocker", "Wait for prod enablement")

        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f")
        self.assertIn("Available:\n  001 — Merge work (any, heavy)\n", output)
        self.assertIn("Note: externally blocked ticket(s) 002", output)
        self.assertIn("capstan-ticket ticket-move", output)

        json_out, _ = self.run_cli(
            "capstan-plan", "--repo", str(self.repo), "--feature", "f", "--json")
        summary = json.loads(json_out)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(summary["available"], ["001"])
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertIn("002", summary["warnings"][0])
        self.assertIn("capstan-ticket ticket-move", summary["warnings"][0])

        # Once merge work finishes, the externally blocked ticket still triggers the note.
        self.ticket("status", "001", "done")
        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f")
        self.assertIn("Nothing available.\n", output)
        self.assertIn("Note: externally blocked ticket(s) 002", output)

        # Once the blocked ticket is done, the warning disappears.
        self.ticket("status", "002", "done")
        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f")
        self.assertEqual(output, "Nothing available.\n")
        json_out, _ = self.run_cli(
            "capstan-plan", "--repo", str(self.repo), "--feature", "f", "--json")
        self.assertEqual(json.loads(json_out)["warnings"], [])

    def test_ticket_move_cli_moves_tickets_between_features(self):
        self.ticket("feature-create", "--title", "Source")
        self.run_cli("capstan-ticket", "feature-create", "--feature", "followup",
                     "--title", "Follow-up", "--repo", str(self.repo))
        self.ticket("ticket-create", "--id", "001", "--title", "Core")
        self.ticket("ticket-create", "--id", "002", "--title", "Post-merge",
                    "--depends-on", "001", "--blocker", "Wait for prod")

        output, error = self.run_cli(
            "capstan-ticket", "ticket-move", "--id", "002",
            "--from", "f", "--to", "followup", "--repo", str(self.repo),
            expected=1,
        )
        self.assertEqual(output, "")
        self.assertIn("--convert-deps-to-blockers", error)

        output, _ = self.run_cli(
            "capstan-ticket", "ticket-move", "--id", "002",
            "--from", "f", "--to", "followup", "--convert-deps-to-blockers",
            "--repo", str(self.repo),
        )
        self.assertEqual(
            output,
            "Moved ticket 002 from f to followup "
            "(converted 1 cross-feature dependency to blocker).\n",
        )
        self.assertEqual(self.ticket("list")[0], "001\tplanned\tCore\n")
        dst_out, _ = self.run_cli(
            "capstan-ticket", "list", "--feature", "followup", "--repo", str(self.repo), "--json")
        dst_tickets = json.loads(dst_out)["tickets"]
        self.assertEqual([t["id"] for t in dst_tickets], ["002"])
        self.assertEqual(dst_tickets[0]["blockers"], ["Wait for prod", "Depends on f/001"])

    def test_write_commands_print_one_line_naming_what_they_wrote(self):
        writes = (
            (("feature-create", "--title", "Build"), "", "Created feature f.\n"),
            (("ticket-create", "--id", "001", "--title", "Build"), "",
             "Created ticket 001 in f.\n"),
            (("ticket-update", "--id", "001", "--status", "blocked", "--blocker", "Wait",
              "--body-file", "-"), "Details.\n",
             "Updated ticket 001 in f: status, blockers, body.\n"),
            (("ticket-update", "--id", "001"), "", "Updated ticket 001 in f: no changes.\n"),
            (("doc-set", "decisions"), "Rule.\n", "Replaced the decisions for f.\n"),
            (("doc-append", "decisions", "--file", "-"), "## More\n\nRule.\n",
             "Appended 2 blocks to the decisions for f.\n"),
            (("doc-append", "design", "--file", "-"), "Rule.\n",
             "Appended 1 block to the design for f.\n"),
        )
        for args, stdin, expected in writes:
            with self.subTest(command=args):
                self.assertEqual(self.ticket(*args, stdin=stdin), (expected, ""))

    def test_show_check_suppresses_a_readable_ticket(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build")

        self.assertEqual(self.ticket("show", "001", "--check", "--json"), ("", ""))

    def test_show_check_fails_cleanly_for_a_missing_ticket(self):
        output, error = self.ticket("show", "001", "--check", expected=1)

        self.assertEqual(output, "")
        self.assertTrue(error.startswith("capstan-ticket: no ticket 001 in "))
        self.assertEqual(len(error.splitlines()), 1)

    def test_status_updates_the_ticket_and_close_leaves_it_for_retirement(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build")
        self.ticket("status", "001", "done")
        self.ticket("close")

        self.assertIn("status: done\n", self.ticket("show", "001")[0])

    def test_projects_lists_the_current_checkout(self):
        self.ticket("feature-create", "--title", "Feature")
        with chdir(self.repo):
            output, _ = self.run_cli("capstan-ticket", "projects", "--json")

        self.assertEqual(json.loads(output),
                         [{"repo_key": self.KEY, "backend": "repo-files", "features": ["f"]}])

    def test_legacy_plan_directory_works_outside_git_and_ignores_backend_config(self):
        self.ticket("ticket-create", "--id", "001", "--title", "Build")
        self.config["default"] = {"backend": "unavailable"}
        with chdir(self.folder):
            output, _ = self.run_cli("capstan-plan", "repo/docs/designs/f/tickets", "--json")

        self.assertEqual(json.loads(output)["available"], ["001"])


class PlanDirectoryTests(TicketCliFixture):
    def test_an_empty_ticket_directory_is_an_error(self):
        empty = self.folder / "empty"
        empty.mkdir()

        output, _ = self.run_cli("capstan-plan", str(empty), expected=1)

        self.assertIn(f"no ticket files in {empty}", output)

    def test_a_directory_with_no_ticket_files_is_an_error(self):
        empty = self.folder / "empty"
        empty.mkdir()
        (empty / "README.md").write_text("No tickets yet.\n")

        output, _ = self.run_cli("capstan-plan", str(empty), expected=1)

        self.assertIn(f"no ticket files in {empty}", output)


class CheckoutKeyTests(unittest.TestCase):
    def test_an_unparseable_origin_fails_closed_instead_of_using_repo_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            cli.gitops.git(tmp, "init", "--quiet", str(repo))
            cli.gitops.git(repo, "remote", "add", "origin", "not a remote url")

            with self.assertRaisesRegex(cli.gitops.GitError, "can't tell host/owner/name"):
                cli.checkout_key(repo, allow_local=True)

    def test_a_checkout_without_origin_can_still_use_its_folder_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "local-repo"
            cli.gitops.git(tmp, "init", "--quiet", str(repo))

            self.assertEqual(cli.checkout_key(repo, allow_local=True), "local-repo")


class ExternalTicketCliTests(TicketCliFixture):
    def setUp(self):
        super().setUp()
        self.backend = mock.create_autospec(cli.backends.TicketBackend, instance=True)
        self.config["repos"] = {self.KEY: {"backend": "stub"}}
        patch = mock.patch.dict(cli.backends.BUILTINS, {"stub": lambda *_: self.backend})
        patch.start()
        self.addCleanup(patch.stop)

    def test_plan_and_list_use_the_same_normalized_backend_plan(self):
        metadata = {"id": "ENG-142", "status": "planned", "depends_on": [], "blockers": []}
        self.backend.read_plan.return_value = ([(None, "Build", metadata)], [])

        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f",
                                "--json")
        self.assertEqual(json.loads(output)["available"], ["ENG-142"])
        self.assertEqual(self.ticket("list", "--json")[0], output)
        self.assertEqual(self.backend.read_plan.call_args_list,
                         [mock.call(self.KEY, "f"), mock.call(self.KEY, "f")])

    def test_plan_leads_each_available_ticket_with_its_id(self):
        def ticket(ticket_id, title):
            metadata = {"id": ticket_id, "status": "planned", "depends_on": [], "blockers": []}
            return (None, title, metadata)

        self.backend.read_plan.return_value = ([
            ticket("ENG-1", "Build"),
            ticket("ENG-2", "ENG-2 — Ship"),
            ticket("ENG-3", "ENG-30 docs"),
            ticket("ENG-4", ""),
        ], [])

        output, _ = self.run_cli("capstan-plan", "--repo", str(self.repo), "--feature", "f")

        self.assertEqual(output, "Available:\n"
                                 "  ENG-1 — Build (any, heavy)\n"
                                 "  ENG-2 — Ship (any, heavy)\n"
                                 "  ENG-3 — ENG-30 docs (any, heavy)\n"
                                 "  ENG-4 (any, heavy)\n")

    def test_external_reads_render_the_backend_records(self):
        record = document.TicketRecord(
            id="ENG-142", title="Build", status="planned", depends_on=[], blockers=[],
            body=document.Document([]), **cli.tickets.DEFAULTS)
        self.backend.read_ticket.return_value = record
        self.backend.read_decisions.return_value = document.DecisionsRecord(
            "f", feature_doc=document.parse_markdown("Feature rule."))
        self.backend.list_projects.return_value = [{"repo_key": self.KEY}]

        self.assertEqual(self.ticket("show", "ENG-142")[0], document.render_ticket(record))
        self.assertEqual(self.ticket("doc", "decisions")[0],
                         "# Feature decisions\n\nFeature rule.\n")
        output, _ = self.run_cli("capstan-ticket", "projects", "--repo", str(self.repo))
        self.assertEqual(output, f"{self.KEY}\n")
        self.backend.read_ticket.assert_called_once_with(self.KEY, "f", "ENG-142")
        self.backend.read_decisions.assert_called_once_with(self.KEY, "f", feature_only=False)

    def test_feature_only_decisions_passes_the_flag_to_the_backend(self):
        self.backend.read_decisions.return_value = document.DecisionsRecord(
            "f", feature_doc=document.parse_markdown("Feature rule."))

        output, _ = self.ticket("doc", "decisions", "--feature-only")

        self.assertEqual(output, "Feature rule.\n")
        self.backend.read_decisions.assert_called_once_with(self.KEY, "f", feature_only=True)

    def test_external_writes_send_only_the_requested_changes(self):
        self.ticket("feature-create", "--title", "Feature")
        self.ticket("ticket-create", "--id", "ENG-142", "--title", "Build", "--os", "linux")
        self.ticket("ticket-update", "--id", "ENG-142", "--blocker", "Needs review")
        self.ticket("doc-set", "decisions", stdin="Decision.\n")
        self.ticket("doc-append", "decisions", "--file", "-", stdin="Another decision.\n")
        self.ticket("status", "ENG-142", "done")
        self.ticket("close")

        key = self.KEY
        ticket = document.TicketRecord(
            id="ENG-142", title="Build", status="planned", depends_on=[], blockers=[], os="linux",
            workload="heavy", preserve_commits=False, body=document.Document([]))
        self.assertEqual(self.backend.method_calls, [
            mock.call.feature_create(key, "f", "Feature", document.parse_markdown("# Feature")),
            mock.call.ticket_create(key, "f", ticket),
            mock.call.ticket_update(key, "f", "ENG-142", {"blockers": ["Needs review"]}, None),
            mock.call.doc_set(key, "f", "decisions", document.parse_markdown("Decision.")),
            mock.call.doc_append(key, "f", "decisions",
                                 document.parse_markdown("Another decision.")),
            mock.call.set_status(key, "f", "ENG-142", "done"),
            mock.call.close_feature(key, "f"),
        ])
        self.assertFalse(self.docs.exists())

    def test_ticket_move_forwards_ids_and_flags_to_backend(self):
        self.backend.ticket_move.return_value = {
            "moved": ["005", "006"],
            "converted_dependencies": 2,
        }

        output, _ = self.run_cli(
            "capstan-ticket", "ticket-move", "--id", "005", "--id", "006",
            "--from", "feat-a", "--to", "feat-b", "--convert-deps-to-blockers",
            "--repo", str(self.repo),
        )

        self.assertEqual(
            output,
            "Moved tickets 005, 006 from feat-a to feat-b "
            "(converted 2 cross-feature dependencies to blockers).\n",
        )
        self.backend.ticket_move.assert_called_once_with(
            self.KEY, "feat-a", "feat-b", ["005", "006"],
            convert_deps_to_blockers=True,
        )


if __name__ == "__main__":
    unittest.main()
