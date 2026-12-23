"""The --feature filter of capstan-status: whose agents a run cares about."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import hosts  # noqa: E402


def agent(feature):
    labels = {} if feature is None else {"capstan.feature": feature}
    return {"id": f"agent-{feature}", "labels": labels}


class FeatureFilterTests(unittest.TestCase):
    def test_keeps_only_agents_labeled_with_the_feature(self):
        agents = [agent("cli-polish"), agent("search")]

        shown = cli.agents_for_feature(agents, "cli-polish")

        self.assertEqual(shown, [agents[0]])

    def test_drops_unlabeled_agents(self):
        unlabeled = agent(None)
        agents = [unlabeled, agent("cli-polish")]

        shown = cli.agents_for_feature(agents, "cli-polish")

        self.assertEqual(shown, [agents[1]])

    def test_without_a_filter_keeps_every_agent(self):
        agents = [agent("cli-polish"), agent("search"), agent(None)]

        shown = cli.agents_for_feature(agents, None)

        self.assertEqual(shown, agents)

    def test_unknown_feature_lists_no_agents(self):
        shown = cli.agents_for_feature([agent("cli-polish")], "billing")

        self.assertEqual(shown, [])


class StatusTableTests(unittest.TestCase):
    def test_reserved_slot_column_clarifies_only_one_slot_is_held(self):
        fleet_hosts = [
            hosts.Host("srv_linux", "agent-node", True, True, "linux", 2, None, is_self=True),
            hosts.Host("srv_mac", "mac-mini", True, True, "macos", 2, "macos"),
        ]
        output = io.StringIO()
        with (mock.patch.object(cli, "fleet_state", return_value=({"agents": []}, fleet_hosts, {})),
              redirect_stdout(output)):
            rc = cli.status([])

        self.assertEqual(rc, 0)
        lines = output.getvalue().splitlines()
        self.assertIn("RESERVED SLOT", lines[0])
        self.assertTrue(lines[1].endswith("-"))
        self.assertIn("1 for macos", lines[2])


if __name__ == "__main__":
    unittest.main()
