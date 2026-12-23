"""Host choice for heavy Capstan jobs: slot counting and the scarce-OS reserve."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import fleet  # noqa: E402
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


class SelfHostTaggingTests(unittest.TestCase):
    def test_estimate_max_heavy_scales_with_cpus_and_ram_with_floor_of_one(self):
        cases = (
            (2, 4, 1),
            (4, 8, 1),
            (4, 16, 1),
            (8, 16, 2),
            (8, 32, 2),
            (16, 32, 4),
            (16, 64, 4),
            (16, 16, 2),
        )
        for cpus, ram_gib, expected in cases:
            with self.subTest(cpus=cpus, ram_gib=ram_gib):
                self.assertEqual(cli.estimate_max_heavy(cpus=cpus, ram_gib=ram_gib), expected)

    def test_estimate_max_heavy_handles_missing_ram_or_cpus(self):
        with mock.patch.object(cli.os, "cpu_count", return_value=12), \
                mock.patch.object(cli, "host_memory_gib", return_value=None):
            self.assertEqual(cli.estimate_max_heavy(), 3)
        with mock.patch.object(cli.os, "cpu_count", return_value=None), \
                mock.patch.object(cli, "host_memory_gib", return_value=None):
            self.assertEqual(cli.estimate_max_heavy(), 2)

    def test_host_add_self_yes_queries_paseo_and_writes_self_yaml(self):
        snapshot = {
            "self": {"serverId": "srv_self", "label": "maple-1"},
            "hosts": [],
            "agents": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            self_path = Path(tmp) / ".config/capstan/self.yaml"
            output = io.StringIO()
            with (
                mock.patch.object(fleet, "SELF_TAGS_PATH", self_path),
                mock.patch.object(fleet, "paseo", return_value=snapshot) as paseo_mock,
                mock.patch.object(cli, "estimate_max_heavy", return_value=3),
                mock.patch.object(cli.platform, "machine", return_value="x86_64"),
                mock.patch.object(cli.sys, "platform", "linux"),
                mock.patch.object(cli.Path, "home", return_value=Path(tmp)),
                redirect_stdout(output),
            ):
                rc = cli.host_add(["--self", "--yes"])

                self.assertEqual(rc, 0, output.getvalue())
                paseo_mock.assert_called_once_with("snapshot")
                self.assertTrue(self_path.is_file())
                self.assertEqual(
                    fleet.load_self_tags(),
                    {
                        "os": "linux",
                        "arch": "x86_64",
                        "max_heavy": "3",
                        "checkout_root": str(Path(tmp) / "projects"),
                    },
                )

    def test_host_add_self_yes_preserves_existing_self_tags(self):
        snapshot = {
            "self": {"serverId": "srv_self", "label": "maple-1"},
            "hosts": [],
            "agents": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            self_path = Path(tmp) / ".config/capstan/self.yaml"
            with mock.patch.object(fleet, "SELF_TAGS_PATH", self_path):
                fleet.save_self_tags({
                    "os": "linux",
                    "arch": "x86_64",
                    "max_heavy": "5",
                    "checkout_root": "/srv/work",
                })
                with (
                    mock.patch.object(fleet, "paseo", return_value=snapshot),
                    redirect_stdout(io.StringIO()),
                ):
                    rc = cli.host_add(["--self", "--yes"])

                self.assertEqual(rc, 0)
                self.assertEqual(fleet.load_self_tags()["max_heavy"], "5")
                self.assertEqual(fleet.load_self_tags()["checkout_root"], "/srv/work")

    def test_host_add_requires_either_label_or_self(self):
        for bad_args in ([], ["maple-1", "--self"]):
            with self.subTest(args=bad_args), self.assertRaises(SystemExit) as exited:
                with mock.patch("sys.stderr", io.StringIO()):
                    cli.host_add(bad_args)
            self.assertEqual(exited.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
