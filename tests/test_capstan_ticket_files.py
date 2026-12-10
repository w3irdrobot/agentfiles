"""Reading, finding, and editing ticket files in a directory."""

from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import ticket_files  # noqa: E402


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


def write_ticket(directory, name, text=TICKET):
    path = Path(directory) / name
    path.write_text(text)
    return path


class ReadDocumentsTests(unittest.TestCase):
    def test_relaxed_ticket_file_names_are_read(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "ENG-142-second.md")
            write_ticket(directory, "notes.md")

            documents, errors = ticket_files.read_documents(directory)

        self.assertEqual(errors, [])
        self.assertEqual([document[0] for document in documents], ["ENG-142-second.md"])

    def test_digits_only_names_still_match(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "001-first.md")

            documents, errors = ticket_files.read_documents(directory)

        self.assertEqual((errors, documents[0][0]), ([], "001-first.md"))


class TicketPathTests(unittest.TestCase):
    def test_the_one_file_for_an_id_is_found(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "001-first.md")
            write_ticket(directory, "002-second.md", TICKET.replace('"001"', '"002"'))

            path = ticket_files.ticket_path(directory, "002")

        self.assertEqual(path.name, "002-second.md")

    def test_a_missing_id_names_the_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ticket_files.TicketFileError,
                                        f"no ticket 009 in.*{directory}"):
                ticket_files.ticket_path(directory, "009")

    def test_an_id_matching_several_files_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "001-first.md")
            write_ticket(directory, "001-also.md")

            with self.assertRaisesRegex(ticket_files.TicketFileError, "matches several files"):
                ticket_files.ticket_path(directory, "001")

    def test_prefix_overlapping_ids_pick_the_file_with_the_exact_id(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "ENG-142-fix-thing.md",
                         TICKET.replace('"001"', '"ENG-142-fix"'))
            write_ticket(directory, "ENG-142-core.md", TICKET.replace('"001"', '"ENG-142"'))

            core = ticket_files.ticket_path(directory, "ENG-142")
            fix = ticket_files.ticket_path(directory, "ENG-142-fix")

        self.assertEqual((core.name, fix.name), ("ENG-142-core.md", "ENG-142-fix-thing.md"))

    def test_a_prefix_overlapping_file_is_not_the_shorter_ticket(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "ENG-142-fix-thing.md",
                         TICKET.replace('"001"', '"ENG-142-fix"'))

            with self.assertRaisesRegex(ticket_files.TicketFileError, "no ticket ENG-142"):
                ticket_files.ticket_path(directory, "ENG-142")

    def test_a_file_too_broken_to_parse_has_no_id_to_match(self):
        with tempfile.TemporaryDirectory() as directory:
            write_ticket(directory, "001-broken.md", "not frontmatter at all\n")

            with self.assertRaisesRegex(ticket_files.TicketFileError, "no ticket 001"):
                ticket_files.ticket_path(directory, "001")


class ParseFrontmatterTests(unittest.TestCase):
    def test_frontmatter_and_body_split_out(self):
        frontmatter, body = ticket_files.parse_frontmatter(TICKET, "001-first.md")

        self.assertEqual(frontmatter["id"], "001")
        self.assertEqual(ticket_files.first_heading(body), "001 — first ticket")

    def test_repeated_keys_are_refused(self):
        twice = TICKET.replace("status: planned\n", "status: planned\nstatus: done\n")

        with self.assertRaisesRegex(ticket_files.TicketFileError, "repeated key 'status'"):
            ticket_files.parse_frontmatter(twice, "001-first.md")

    def test_broken_yaml_is_a_ticket_file_error(self):
        broken = "---\nid: [unclosed\n---\n\n# t\n"

        with self.assertRaisesRegex(ticket_files.TicketFileError, "001-first.md"):
            ticket_files.parse_frontmatter(broken, "001-first.md")


class SetFrontmatterTests(unittest.TestCase):
    def test_only_the_named_lines_change(self):
        updated = ticket_files.set_frontmatter(TICKET, {"status": "in progress",
                                                        "workload": "heavy"}, "001-first.md")

        changed = [(before, after) for before, after
                   in zip(TICKET.splitlines(), updated.splitlines()) if before != after]
        self.assertEqual(changed, [("status: planned", "status: in progress"),
                                   ("workload: light", "workload: heavy")])

    def test_the_result_parses_to_the_new_values(self):
        updated = ticket_files.set_frontmatter(TICKET, {"status": "done",
                                                        "depends_on": ["001", "002"]},
                                               "001-first.md")

        frontmatter, _ = ticket_files.parse_frontmatter(updated, "001-first.md")
        self.assertEqual((frontmatter["status"], frontmatter["depends_on"]),
                         ("done", ["001", "002"]))

    def test_new_keys_go_at_the_end_of_the_block(self):
        updated = ticket_files.set_frontmatter(TICKET, {"sprint": "S1"}, "001-first.md")

        lines = updated.splitlines()
        self.assertEqual(lines[lines.index("preserve_commits: false") + 1], "sprint: S1")

    def test_a_repeated_key_is_refused(self):
        twice = TICKET.replace("status: planned\n", "status: planned\nstatus: done\n")

        with self.assertRaisesRegex(ticket_files.TicketFileError, "repeated key"):
            ticket_files.set_frontmatter(twice, {"status": "done"}, "001-first.md")

    def test_an_indented_block_list_value_is_replaced_whole(self):
        nested = TICKET.replace("blockers: []\n",
                                'blockers:\n  - "needs a decision"\n  - "and another"\n')

        updated = ticket_files.set_frontmatter(nested, {"blockers": []}, "001-first.md")

        self.assertIn("blockers: []", updated)
        self.assertNotIn("needs a decision", updated)
        frontmatter, _ = ticket_files.parse_frontmatter(updated, "001-first.md")
        self.assertEqual(frontmatter["blockers"], [])

    def test_an_indentless_block_list_value_is_replaced_whole(self):
        nested = TICKET.replace("blockers: []\n", 'blockers:\n- "needs a decision"\n')

        updated = ticket_files.set_frontmatter(nested, {"blockers": ["cleared"]},
                                               "001-first.md")

        self.assertIn("blockers: [cleared]", updated)
        self.assertNotIn("needs a decision", updated)
        frontmatter, _ = ticket_files.parse_frontmatter(updated, "001-first.md")
        self.assertEqual(frontmatter["blockers"], ["cleared"])

    def test_a_comment_inside_a_replaced_value_is_kept(self):
        nested = TICKET.replace("blockers: []\n",
                                'blockers:\n  # why it is blocked\n  - "needs a decision"\n')

        updated = ticket_files.set_frontmatter(nested, {"blockers": []}, "001-first.md")

        self.assertIn("# why it is blocked", updated)
        self.assertNotIn("needs a decision", updated)

    def test_status_replaces_cleanly_on_the_documented_template(self):
        updated = ticket_files.set_frontmatter(TEMPLATE, {"status": "in progress"},
                                               "003-third.md")

        self.assertIn("status: in progress           # planned, blocked, in progress, "
                      "checks pending,", updated)
        self.assertIn("                          # ready for review, done", updated)
        self.assertIn('id: "003"                 # quoted, matches the file\'s numeric prefix',
                      updated)
        self.assertIn('depends_on: ["001", "002"]', updated)
        self.assertIn("# 003 — third ticket", updated)
        frontmatter, _ = ticket_files.parse_frontmatter(updated, "003-third.md")
        self.assertEqual(frontmatter["status"], "in progress")


class ReplaceBodyTests(unittest.TestCase):
    def test_the_body_after_the_frontmatter_is_swapped(self):
        rewritten = ticket_files.replace_body(TICKET, "# 001 — rewritten\n\nNew body.\n",
                                             "001-first.md")

        self.assertIn("# 001 — rewritten", rewritten)
        self.assertNotIn("first ticket's body", rewritten)
        self.assertIn("id: \"001\"", rewritten)


class RenderTicketTests(unittest.TestCase):
    def test_a_whole_ticket_file_is_rendered(self):
        frontmatter = {"id": "010", "status": "planned", "depends_on": ["001"],
                       "blockers": [], "os": "any", "workload": "heavy",
                       "preserve_commits": False}

        text = ticket_files.render_ticket(frontmatter, "Add a thing", "Body text.")

        written, body = ticket_files.parse_frontmatter(text, "010-add-a-thing.md")
        self.assertEqual(written, frontmatter)
        self.assertEqual(ticket_files.first_heading(body), "Add a thing")
        self.assertIn("Body text.", text)


if __name__ == "__main__":
    unittest.main()
