"""Ticket plan validation and which tickets Hamster may start."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import tickets  # noqa: E402


def document(ticket_id, status="planned", depends_on=(), blockers=()):
    frontmatter = {
        "id": ticket_id,
        "status": status,
        "depends_on": list(depends_on),
        "blockers": list(blockers),
    }
    return (f"{ticket_id}-ticket.md", f"{ticket_id} — ticket", frontmatter)


def available_ids(*documents):
    plan = tickets.build_plan(documents)
    return [ticket.id for ticket in tickets.available(plan)]


class AvailabilityTests(unittest.TestCase):
    def test_planned_ticket_with_finished_dependencies_is_available(self):
        ids = available_ids(document("001", status="done"), document("002", depends_on=["001"]))

        self.assertEqual(ids, ["002"])

    def test_unfinished_dependency_holds_a_ticket(self):
        ids = available_ids(document("001", status="ready for review"),
                            document("002", depends_on=["001"]))

        self.assertEqual(ids, [])

    def test_blocker_holds_a_ticket(self):
        ids = available_ids(document("001", blockers=["needs a decision on X"]))

        self.assertEqual(ids, [])


class TicketIdTests(unittest.TestCase):
    def assert_ids_accepted(self, *ticket_ids):
        for ticket_id in ticket_ids:
            plan = tickets.build_plan([document(ticket_id)])
            self.assertEqual(plan.errors, [], ticket_id)

    def assert_ids_rejected(self, expected, *ticket_ids):
        for ticket_id in ticket_ids:
            plan = tickets.build_plan([document(ticket_id)])
            self.assertTrue(any(expected in error for error in plan.errors),
                            (ticket_id, plan.errors))

    def test_alphanumeric_ids_with_dashes_are_accepted(self):
        self.assert_ids_accepted("001", "ENG-142", "sc-123", "a1-b2-c3")

    def test_reserved_feature_check_ids_are_rejected(self):
        self.assert_ids_rejected("reserved for feature checks",
                                 "qa-linux", "qa-macos", "final-review",
                                 "qa-linux-2", "final-review-3")

    def test_ids_with_invalid_characters_are_rejected(self):
        self.assert_ids_rejected("may use only letters and digits",
                                 "", "001 x", "001_2", "eng_142", "-001", "001-",
                                 "001--2", "001.", "001\n")

    def test_id_must_match_the_file_prefix(self):
        frontmatter = document("002")[2]

        plan = tickets.build_plan([("001-ticket.md", "002 — ticket", frontmatter)])

        self.assertTrue(any("doesn't match the file name" in error
                            for error in plan.errors), plan.errors)

    def test_a_file_without_a_slug_is_rejected(self):
        frontmatter = document("001")[2]

        plan = tickets.build_plan([("001-.md", "001 — ticket", frontmatter)])

        self.assertTrue(any("doesn't match the file name" in error
                            for error in plan.errors), plan.errors)

    def test_a_source_without_a_file_skips_the_file_check(self):
        frontmatter = document("001")[2]

        self.assertEqual(tickets.field_problems(None, frontmatter), [])


class BodyTests(unittest.TestCase):
    def test_a_first_line_frontmatter_fence_is_recognized(self):
        self.assertTrue(tickets.body_starts_with_frontmatter("---\nstatus: blocked\n---\n"))
        self.assertTrue(tickets.body_starts_with_frontmatter("---  \n"))

    def test_other_bodies_are_not_frontmatter(self):
        bodies = (
            "",
            "# Title\n",
            "\n---\n",
            "----\n",
            "–––\n",  # en dashes, not a frontmatter fence
        )
        for body in bodies:
            with self.subTest(body=body):
                self.assertFalse(tickets.body_starts_with_frontmatter(body))


class PlanErrorTests(unittest.TestCase):
    def assert_plan_error(self, documents, expected):
        plan = tickets.build_plan(documents)

        self.assertTrue(any(expected in error for error in plan.errors), plan.errors)
        self.assertEqual(tickets.available(plan), [])

    def test_cycle_is_an_error_and_nothing_is_available(self):
        documents = [
            document("001", depends_on=["002"]),
            document("002", depends_on=["001"]),
            document("003"),
        ]

        self.assert_plan_error(documents, "dependency cycle")

    def test_missing_dependency_is_an_error(self):
        self.assert_plan_error([document("001", depends_on=["009"])], "missing ticket(s) 009")

    def test_repeated_dependency_is_an_error(self):
        documents = [document("001", status="done"), document("002", depends_on=["001", "001"])]

        self.assert_plan_error(documents, "dependency 001 more than once")

    def test_duplicate_id_is_an_error(self):
        duplicate = ("001-other.md", "001 — other", document("001")[2])

        self.assert_plan_error([document("001"), duplicate], "duplicate id 001")

    def test_unquoted_id_is_an_error(self):
        file, title, frontmatter = document("001")
        unquoted = (file, title, {**frontmatter, "id": 1})

        self.assert_plan_error([unquoted], "id must be a quoted string")


if __name__ == "__main__":
    unittest.main()
