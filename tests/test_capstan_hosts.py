"""Host choice for heavy Capstan jobs: slot counting and the scarce-OS reserve."""

from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import hosts  # noqa: E402


def tagged_host(server_id, label, tags, agents_known=True):
    return hosts.host_from_tags(server_id, label, online=True,
                                agents_known=agents_known, tags=tags)


LINUX = tagged_host("srv_linux", "agent-node", {"os": "linux", "max_heavy": "2"})
MAC = tagged_host("srv_mac", "mac-mini",
                  {"os": "macos", "max_heavy": "1", "reserve_for": "macos"})
FLEET = [LINUX, MAC]


def heavy_agent(server_id, feature, status="running"):
    labels = {"workload": "heavy", "capstan.feature": feature}
    return {"serverId": server_id, "status": status, "labels": labels}


class HeavySlotCountingTests(unittest.TestCase):
    def test_counts_busy_heavy_agents_from_every_feature(self):
        agents = [
            heavy_agent("srv_linux", "search"),
            heavy_agent("srv_linux", "billing", status="initializing"),
        ]

        self.assertEqual(hosts.heavy_counts(agents), {"srv_linux": 2})

    def test_ignores_idle_heavy_agents(self):
        agents = [heavy_agent("srv_linux", "search", status="idle")]

        self.assertEqual(hosts.heavy_counts(agents), {})

    def test_ignores_running_light_agents(self):
        light = {"serverId": "srv_linux", "status": "running", "labels": {"workload": "light"}}

        self.assertEqual(hosts.heavy_counts([light]), {})

    def test_full_host_is_never_chosen(self):
        counts = {"srv_linux": 2}

        choice = hosts.choose_host([LINUX], counts, "linux")

        self.assertIsNone(choice.host)
        self.assertIn("full (2/2 heavy)", choice.reason)


class HostPreferenceTests(unittest.TestCase):
    def test_any_os_job_picks_host_with_more_usable_slots_regardless_of_os(self):
        open_mac = tagged_host("srv_open_mac", "open-mac", {"os": "macos", "max_heavy": "4"})

        choice = hosts.choose_host([LINUX, open_mac], {}, "any")

        self.assertEqual(choice.host, open_mac)

    def test_any_os_job_prefers_unreserved_host_over_reserved_host(self):
        roomy_reserved_mac = tagged_host(
            "srv_mac", "mac-mini",
            {"os": "macos", "max_heavy": "4", "reserve_for": "macos"})

        choice = hosts.choose_host([roomy_reserved_mac, LINUX], {}, "any")

        self.assertEqual(choice.host, LINUX)


class ReservedSlotTests(unittest.TestCase):
    def test_any_os_job_cannot_take_the_reserved_mac_slot(self):
        counts = {"srv_linux": 2}

        choice = hosts.choose_host(FLEET, counts, "any")

        self.assertIsNone(choice.host)

    def test_any_os_job_takes_unreserved_slot_on_multi_slot_reserved_mac(self):
        two_slot_mac = tagged_host(
            "srv_mac", "mac-mini",
            {"os": "macos", "max_heavy": "2", "reserve_for": "macos"})
        counts = {"srv_linux": 2}

        choice = hosts.choose_host([LINUX, two_slot_mac], counts, "any")

        self.assertEqual(choice.host, two_slot_mac)
        self.assertIn("1 usable heavy slot(s)", choice.reason)

    def test_macos_job_takes_the_reserved_mac_slot(self):
        counts = {"srv_linux": 2}

        choice = hosts.choose_host(FLEET, counts, "macos")

        self.assertEqual(choice.host, MAC)

    def test_linux_job_gets_no_host_when_linux_is_full(self):
        counts = {"srv_linux": 2}

        choice = hosts.choose_host(FLEET, counts, "linux")

        self.assertIsNone(choice.host)


class UnusableHostTests(unittest.TestCase):
    def test_host_with_invalid_reserve_tag_is_skipped(self):
        typo_mac = tagged_host("srv_mac", "mac-mini",
                               {"os": "macos", "max_heavy": "2", "reserve_for": "any"})

        choice = hosts.choose_host([typo_mac], {}, "any")

        self.assertIsNone(choice.host)
        self.assertIn("reserve_for must be empty", choice.reason)

    def test_host_whose_agents_are_unknown_is_skipped(self):
        unknown_mac = tagged_host("srv_mac", "mac-mini",
                                  {"os": "macos", "max_heavy": "1", "reserve_for": "macos"},
                                  agents_known=False)

        choice = hosts.choose_host([unknown_mac], {}, "macos")

        self.assertIsNone(choice.host)
        self.assertIn("can't count its agents", choice.reason)


if __name__ == "__main__":
    unittest.main()
