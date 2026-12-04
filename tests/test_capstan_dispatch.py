"""Which model families a dispatched worker must avoid, and feature checks."""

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


class FinalReviewerTests(unittest.TestCase):
    def test_avoids_the_family_that_implemented_most_tickets(self):
        states = [
            {"agents": [{"role": "implementer", "family": "anthropic"},
                        {"role": "ticket-qa", "family": "openai"}]},
            {"agents": [{"role": "implementer", "family": "anthropic"}]},
            {"agents": [{"role": "implementer", "family": "openai"}]},
        ]

        self.assertEqual(dispatch.dominant_families(states), ["anthropic"])

    def test_a_tie_avoids_every_tied_family(self):
        states = [{"agents": [{"role": "implementer", "family": "anthropic"}]},
                  {"agents": [{"role": "implementer", "family": "openai"}]}]

        self.assertEqual(dispatch.dominant_families(states), ["anthropic", "openai"])

    def test_a_replaced_implementer_counts_its_ticket_once_per_family(self):
        states = [{"agents": [{"role": "implementer", "family": "anthropic"},
                              {"role": "implementer", "family": "anthropic"},
                              {"role": "implementer", "family": "google"}]},
                  {"agents": [{"role": "implementer", "family": "google"}]}]

        self.assertEqual(dispatch.dominant_families(states), ["google"])


POOL = {
    "excluded": ["codex/excluded"],
    "models": {"claude/opus": {"family": "anthropic"}, "codex/sol": {"family": "openai"},
               "claude/sonnet": {"family": "anthropic"}, "codex/excluded": {"family": "openai"}},
    "roles": {"implementer": ["claude/opus", "codex/sol"],
              "ticket-qa": ["claude/opus", "codex/sol", "codex/excluded"],
              "deslop": ["claude/sonnet"]},
}


class PipelineTests(unittest.TestCase):
    def test_an_implementer_family_without_another_family_for_qa_is_avoided(self):
        offered = {"claude/opus", "claude/sonnet", "codex/excluded"}

        self.assertEqual(dispatch.unpartnered_families(POOL, offered), ["anthropic"])

    def test_two_families_partner_each_other(self):
        offered = {"claude/opus", "codex/sol"}

        self.assertEqual(dispatch.unpartnered_families(POOL, offered), [])

    def test_a_host_without_a_deslop_model_cant_take_a_ticket(self):
        offered = {"claude/opus", "codex/sol"}

        self.assertIn("deslop", dispatch.pipeline_problem(POOL, "implementer", offered))
        self.assertIsNone(dispatch.pipeline_problem(POOL, "implementer", {"claude/sonnet"}))

    def test_a_qa_runner_needs_a_fixer_and_deslop_beside_it(self):
        pool = {**POOL, "roles": {**POOL["roles"], "fixer": ["codex/sol"]}}

        problem = dispatch.pipeline_problem(pool, "cross-os-qa", {"claude/sonnet"})

        self.assertEqual(problem, "offers no fixer model")
        self.assertIsNone(dispatch.pipeline_problem(pool, "final-reviewer", set()))


class PushNeedTests(unittest.TestCase):
    def test_a_ticket_needs_a_host_that_can_push(self):
        self.assertEqual(dispatch.push_need("implementer"), "required")

    def test_a_qa_runner_records_push_access_for_a_later_fixer(self):
        self.assertEqual(dispatch.push_need("cross-os-qa"), "recorded")
        self.assertEqual(dispatch.push_need("final-reviewer"), "none")


class FeatureCheckTests(unittest.TestCase):
    def test_os_checks_hold_a_build_slot_on_their_os(self):
        check = dispatch.feature_check("qa-macos-2")

        self.assertEqual((check.os, check.workload), ("macos", "heavy"))

    def test_the_final_review_runs_anywhere_without_a_slot(self):
        check = dispatch.feature_check("final-review")

        self.assertEqual((check.os, check.workload), ("any", "light"))

    def test_a_fixer_needs_the_qa_runners_workspace(self):
        problem = dispatch.check_role_problem("qa-macos", "fixer", {})

        self.assertIn("no cross-os-qa run yet", problem)
        # A placement alone isn't enough; the launch that made it may have failed.
        self.assertIn("no cross-os-qa run yet",
                      dispatch.check_role_problem("qa-macos", "fixer", {"placement": {}}))
        started = {"placement": {}, "agents": [{"role": "cross-os-qa", "family": "openai"}]}
        self.assertIsNone(dispatch.check_role_problem("qa-macos", "fixer", started))

    def test_a_check_refuses_roles_it_has_no_use_for(self):
        self.assertIn("doesn't run", dispatch.check_role_problem("final-review", "fixer", {}))
        self.assertIn("doesn't run", dispatch.check_role_problem("qa-linux", "implementer", {}))
        self.assertIsNone(dispatch.check_role_problem("003", "implementer", {}))

    def test_ticket_ids_and_unknown_checks_are_not_checks(self):
        for name in ("003", "qa-windows", "qa-linux-", "final-review-x"):
            self.assertIsNone(dispatch.feature_check(name), name)


if __name__ == "__main__":
    unittest.main()
