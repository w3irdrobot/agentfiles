"""Which model families a dispatched worker must avoid, feature checks, and
host placement during dispatch."""

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import dispatch  # noqa: E402
import document  # noqa: E402
import hosts  # noqa: E402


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

    def test_an_all_family_tie_has_no_dominant_family(self):
        families = ("anthropic", "openai", "google", "zhipu", "moonshot")
        states = [{"agents": [{"role": "implementer", "family": family}]}
                  for family in families]

        self.assertEqual(dispatch.dominant_families(states), [])

    def test_a_partial_tie_avoids_every_tied_leader(self):
        states = [{"agents": [{"role": "implementer", "family": "anthropic"}]},
                  {"agents": [{"role": "implementer", "family": "anthropic"}]},
                  {"agents": [{"role": "implementer", "family": "openai"}]},
                  {"agents": [{"role": "implementer", "family": "openai"}]},
                  {"agents": [{"role": "implementer", "family": "google"}]}]

        self.assertEqual(dispatch.dominant_families(states), ["anthropic", "openai"])

    def test_a_single_family_is_dominant(self):
        states = [{"agents": [{"role": "implementer", "family": "anthropic"}]}]

        self.assertEqual(dispatch.dominant_families(states), ["anthropic"])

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


def host(label, os, is_self=False, max_heavy=2):
    return hosts.Host(server_id=label, label=label, online=True, agents_known=True, os=os,
                      max_heavy=max_heavy, reserve_for=None, is_self=is_self,
                      tags={"os": os, "max_heavy": str(max_heavy)})


class PlaceTicketTests(unittest.TestCase):
    def test_any_os_job_can_land_on_remote_mac_even_when_this_node_has_a_hook(self):
        here = host("agent-node", "linux", is_self=True, max_heavy=2)
        mac = host("mac-mini", "macos", is_self=False, max_heavy=4)
        ticket = dispatch.tickets.Ticket(
            id="001", file=None, title="Build", status="planned",
            depends_on=[], blockers=[], os="any", workload="heavy")
        workspace = cli.workspaces.Workspace("wks_1", "/work/f-001", "/work/f-001", "abc123")
        pick = mock.Mock(return_value={"provider": "codex/sol", "family": "openai"})

        with (mock.patch.object(cli, "fleet_state", return_value=({}, [here, mac], {})),
              mock.patch.object(cli.workspaces, "node_hook", return_value=object()),
              mock.patch.object(cli.workspaces, "can_push", return_value=True),
              mock.patch.object(cli.gitops, "feature_base", return_value="feat/f"),
              mock.patch.object(cli.workspaces, "set_up", return_value=workspace)):
            chosen, placement, _ = cli.place_ticket(
                Path("/repo"), "example.invalid/org/repo", "f", ticket, "implementer", pick)

        self.assertEqual(chosen, mac)
        self.assertEqual(placement["host"], "mac-mini")


class WorkerPromptTests(unittest.TestCase):
    def prompt(self, directory, checkout):
        placement = {"directory": directory, "checkout": checkout}
        return dispatch.worker_prompt("Brief.", "f", "001", [], "wip/f/001", placement)

    def test_a_checkout_inside_the_workspace_is_pointed_out(self):
        prompt = self.prompt("/work/f-001", "/work/f-001/repo")

        self.assertIn("checked out at `/work/f-001/repo`", prompt)

    def test_a_plain_worktree_needs_no_pointer(self):
        prompt = self.prompt("/work/f-001", "/work/f-001")

        self.assertNotIn("checked out at", prompt)


class FeatureCheckTests(unittest.TestCase):
    def test_final_review_requires_the_plan_before_retirement(self):
        with tempfile.TemporaryDirectory() as checkout:
            retired = Path(checkout, "docs", "feature", "tickets")
            backend = cli.backends.resolve_backend(checkout, "", tickets_dir=retired)
            with self.assertRaisesRegex(cli.fleet.FleetError, "require the active ticket plan"):
                cli.find_ticket(backend, "", "feature", "final-review")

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

    def test_feature_check_refuses_unfinished_externally_blocked_ticket_with_move_hint(self):
        backend = mock.create_autospec(cli.backends.TicketBackend, instance=True)
        backend.read_plan.return_value = ([
            (None, "Done work", {"id": "001", "status": "done", "depends_on": [], "blockers": []}),
            (None, "Post-merge", {"id": "002", "status": "blocked", "depends_on": [],
                                  "blockers": ["Wait for prod deploy"]}),
        ], [])

        with self.assertRaises(cli.fleet.FleetError) as caught:
            cli.find_ticket(backend, "example.invalid/o/r", "my-feat", "qa-linux")

        message = str(caught.exception)
        self.assertIn("002", message)
        self.assertIn("externally blocked: 002", message)
        self.assertIn("capstan-ticket ticket-move --id <id> --from my-feat --to <dst-feature>",
                      message)
        # Pre-implementation design-review still runs while tickets aren't done.
        self.assertEqual(
            cli.find_ticket(backend, "example.invalid/o/r", "my-feat", "design-review").id,
            "design-review",
        )


class DispatchBackendTests(unittest.TestCase):
    KEY = "example.invalid/test/repo"
    HOST = host("worker", "linux")
    READ_LINES = [
        "- Read: `capstan-ticket show 001 --feature f`",
        "- Read: `capstan-ticket doc design --feature f`",
    ]

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve()
        cli.gitops.git(self.repo, "init", "--quiet")
        cli.gitops.git(self.repo, "remote", "add", "origin", f"https://{self.KEY}.git")
        self.placement = {"host": self.HOST.label, "server_id": self.HOST.server_id,
                          "workspace_id": "work-1", "directory": "/work/f-001",
                          "checkout": "/work/f-001"}
        self.choice = {"provider": "codex/sol", "family": "openai"}
        self.backend = mock.create_autospec(cli.backends.TicketBackend, instance=True)
        metadata = {"id": "001", "status": "planned", "depends_on": [], "blockers": []}
        self.backend.read_plan.return_value = ([(None, "Build", metadata)], [])
        self.backend.prepare_worker.return_value = self.READ_LINES
        self.use_patch(mock.patch.dict(cli.backends.BUILTINS, {"stub": lambda *_: self.backend}))
        config = {"repos": {self.KEY: {"backend": "stub"}}}
        self.use_patch(mock.patch.object(cli.fleet, "load_backends_config", return_value=config))
        self.use_patch(mock.patch.object(cli.fleet, "load_model_pool", return_value=POOL))
        self.use_patch(mock.patch.object(cli.fleet, "STATE_ROOT", self.repo / "state"))
        self.use_patch(mock.patch.object(cli, "place_ticket",
                                        return_value=(self.HOST, self.placement, self.choice)))
        self.launch = self.use_patch(mock.patch.object(
            cli.fleet, "paseo", return_value={"agentId": "agent-1"}))

    def use_patch(self, patch):
        result = patch.start()
        self.addCleanup(patch.stop)
        return result

    def dispatch(self, *options):
        argv = ["capstan-dispatch", "f", "001", "--repo", str(self.repo),
                "--role", "implementer", *options]
        with mock.patch.object(sys, "argv", ["cli.py", *argv]), redirect_stdout(io.StringIO()):
            return cli.main()

    def test_prepares_the_placed_host_and_renders_every_read_line(self):
        self.assertEqual(self.dispatch(), 0)

        self.backend.read_plan.assert_called_once_with(self.KEY, "f")
        picked_host, key, feature, ticket, placement = self.backend.prepare_worker.call_args.args
        self.assertEqual((picked_host, key, feature, ticket.id, placement),
                         (self.HOST, self.KEY, "f", "001", self.placement))
        prompt = self.launch.call_args.kwargs["prompt"]
        job = prompt.split("## This job\n\n", 1)[1]
        self.assertIn("\n".join(self.READ_LINES) + "\n- Work on", job)

    def test_preflight_failure_leaves_a_placement_for_retry_without_launching(self):
        self.backend.prepare_worker.side_effect = cli.backends.BackendError("ticket hasn't synced")
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(self.dispatch(), 1)

        self.assertEqual(error.getvalue(), "capstan-dispatch: ticket hasn't synced\n")
        self.launch.assert_not_called()
        state = cli.fleet.load_ticket_state(self.KEY, "f", "001")
        self.assertEqual(state["placement"], self.placement)
        self.assertEqual(state["agents"], [])

        self.backend.prepare_worker.side_effect = None
        with (mock.patch.object(cli, "fleet_state", return_value=({}, [self.HOST], {})),
              mock.patch.object(cli.workspaces, "check_worktree"),
              mock.patch.object(cli, "host_models", return_value=set(POOL["models"]))):
            self.assertEqual(self.dispatch(), 0)
        self.assertIs(self.backend.prepare_worker.call_args.args[0], self.HOST)
        self.launch.assert_called_once()

    def test_tickets_override_keeps_the_repo_relative_read_line(self):
        directory = self.repo / "custom/tickets"
        backend = cli.backends.resolve_backend(self.repo, self.KEY, tickets_dir=directory)
        ticket = document.TicketRecord(
            id="001", title="Build", status="planned", depends_on=[], blockers=[],
            os="any", workload="heavy", preserve_commits=False, body=document.Document([]))
        backend.ticket_create(self.KEY, "f", ticket)

        self.assertEqual(self.dispatch("--tickets", str(directory)), 0)

        self.backend.read_plan.assert_not_called()
        prompt = self.launch.call_args.kwargs["prompt"]
        self.assertIn("- Read: `custom/tickets/001-build.md` (relative to the repository root)\n",
                      prompt)

    def test_implementer_is_blocked_while_required_design_review_is_pending(self):
        rstate = cli.review.configure_review({}, risk="high", risk_areas=["auth"])
        cli.fleet.save_review_state(self.KEY, "f", rstate)

        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(self.dispatch(), 1)
        self.assertIn("design gate is BLOCKED", error.getvalue())
        self.launch.assert_not_called()

    def test_design_review_can_dispatch_while_tickets_are_planned(self):
        pool = {**POOL, "roles": {**POOL["roles"], "design-reviewer": ["codex/sol"]}}
        with mock.patch.object(cli.fleet, "load_model_pool", return_value=pool):
            argv = ["capstan-dispatch", "f", "design-review", "--repo", str(self.repo),
                    "--role", "design-reviewer"]
            with mock.patch.object(sys, "argv", ["cli.py", *argv]), redirect_stdout(io.StringIO()):
                rc = cli.main()
        self.assertEqual(rc, 0)
        self.launch.assert_called_once()
        self.assertIn("# Design Reviewer", self.launch.call_args.kwargs["prompt"])

    def test_specialist_dispatch_appends_specialty_brief_and_consolidation_waits(self):
        metadata = {"id": "001", "status": "done", "depends_on": [], "blockers": []}
        self.backend.read_plan.return_value = ([(None, "Build", metadata)], [])
        rstate = cli.review.configure_review(
            {}, risk="high", risk_areas=["compatibility"], required_os=["linux"])
        cli.fleet.save_review_state(self.KEY, "f", rstate)
        pool = {**POOL, "roles": {
            **POOL["roles"],
            "specialist-reviewer": ["codex/sol"],
            "review-consolidator": ["codex/sol"],
        }}
        with mock.patch.object(cli.fleet, "load_model_pool", return_value=pool):
            # Consolidation is refused before independent reviewers finish.
            argv = ["capstan-dispatch", "f", "review-consolidation", "--repo", str(self.repo),
                    "--role", "review-consolidator"]
            with (mock.patch.object(sys, "argv", ["cli.py", *argv]),
                  redirect_stderr(io.StringIO()) as err):
                self.assertEqual(cli.main(), 1)
            self.assertIn("independent reviewers must finish", err.getvalue())

            # Specialist review-compat dispatches with both base + specialty brief.
            argv = ["capstan-dispatch", "f", "review-compat", "--repo", str(self.repo),
                    "--role", "specialist-reviewer"]
            with mock.patch.object(sys, "argv", ["cli.py", *argv]), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(), 0)
        prompt = self.launch.call_args.kwargs["prompt"]
        self.assertIn("# Specialist Final Reviewer", prompt)
        self.assertIn("Deployment, compatibility, and rollback (`review-compat`)", prompt)


if __name__ == "__main__":
    unittest.main()
