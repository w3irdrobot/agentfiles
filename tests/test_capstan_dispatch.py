"""Which model families a dispatched worker must avoid."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import dispatch  # noqa: E402


AGENTS = [
    {"role": "implementer", "family": "anthropic"},
    {"role": "deslop", "family": "zhipu"},
]


class FamilyTests(unittest.TestCase):
    def test_ticket_qa_avoids_the_implementers_family(self):
        avoided = dispatch.families_to_avoid("ticket-qa", AGENTS, ["google"])

        self.assertEqual(avoided, ["anthropic", "google"])

    def test_ticket_qa_without_a_recorded_implementer_is_refused(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "no implementer is recorded"):
            dispatch.families_to_avoid("ticket-qa", AGENTS[1:])

    def test_a_replacement_implementer_avoids_qas_family(self):
        agents = [*AGENTS, {"role": "ticket-qa", "family": "openai"}]

        self.assertEqual(dispatch.families_to_avoid("implementer", agents), ["openai"])

    def test_other_roles_avoid_only_what_was_asked(self):
        self.assertEqual(dispatch.families_to_avoid("deslop", AGENTS), [])


if __name__ == "__main__":
    unittest.main()
