"""The playwright role's YAML, and its toggle gating through the pinned
ansible-playbook with dnf stood in for."""

import tempfile
from pathlib import Path
import unittest

from tests.test_keel_role_agents import (
    ROLES_DIR,
    changed_tasks,
    load_role_yaml,
    needs_ansible,
    run_playbook,
    task_results,
)

ROLE = ROLES_DIR / "playwright"


class PlaywrightRoleYamlTest(unittest.TestCase):
    """The role is exactly one gated dnf task over the role's package list."""

    def setUp(self):
        self.tasks = load_role_yaml("playwright", "tasks/main.yaml")

    def test_the_role_is_one_gated_dnf_task(self):
        self.assertEqual(len(self.tasks), 1)
        install = self.tasks[0]["ansible.builtin.dnf"]
        self.assertEqual(install["name"], "{{ keel_playwright_packages }}")
        self.assertEqual(install["state"], "present")
        # The task-level gate covers standalone role runs; site.yaml adds
        # the same toggle for `keel configure`.
        self.assertEqual(self.tasks[0]["when"], "keel_enable_playwright | bool")

    def test_the_role_has_nothing_besides_dnf(self):
        """dnf honors --check, so a check-mode run installs nothing. Any other
        mutating module would have to earn that separately."""
        for task in self.tasks:
            modules = [key for key in task if key.startswith("ansible.builtin.")]
            self.assertEqual(modules, ["ansible.builtin.dnf"])

    def test_defaults_keep_the_toggle_off(self):
        self.assertIs(
            load_role_yaml("playwright", "defaults/main.yaml")["keel_enable_playwright"],
            False,
        )

    def test_the_package_list_is_nonempty_unique_and_well_formed(self):
        packages = load_role_yaml("playwright", "vars/main.yaml")[
            "keel_playwright_packages"
        ]
        self.assertGreater(len(packages), 10)
        for package in packages:
            with self.subTest(package):
                self.assertRegex(package, r"^[a-zA-Z0-9][a-zA-Z0-9._+-]*$")
        self.assertEqual(sorted(packages), sorted(set(packages)))


@needs_ansible
class PlaywrightRoleRunTest(unittest.TestCase):
    """The toggle gating, with the dnf task replaced by a command that leaves a
    trace."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.marker = Path(temp.name) / "dnf-ran"

    def run_role(self, check_mode=False, **overrides):
        (install,) = load_role_yaml("playwright", "tasks/main.yaml")
        # dnf needs root and Fedora, so it stands in for a command that leaves
        # a trace; command skips itself in --check the way dnf installs
        # nothing there.
        stubbed = {
            "name": install["name"],
            "when": install["when"],
            "ansible.builtin.command": {
                "argv": ["/usr/bin/touch", str(self.marker)]
            },
        }
        play = {
            "hosts": "localhost",
            "gather_facts": False,
            "vars_files": [
                str(ROLE / "defaults/main.yaml"),
                str(ROLE / "vars/main.yaml"),
            ],
            "tasks": [stubbed],
        }
        return run_playbook([play], overrides, check_mode)

    def test_off_by_default_installs_nothing(self):
        result = self.run_role()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (_, outcome), = task_results(result)
        self.assertTrue(outcome.get("skipped"))
        self.assertFalse(self.marker.exists())

    def test_on_installs_the_package_list(self):
        result = self.run_role(keel_enable_playwright=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            changed_tasks(result), ["Install the Playwright browser runtime libraries"]
        )
        self.assertTrue(self.marker.exists())

    def test_check_mode_installs_nothing(self):
        result = self.run_role(check_mode=True, keel_enable_playwright=True)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (_, outcome), = task_results(result)
        self.assertTrue(outcome.get("skipped"))
        self.assertFalse(self.marker.exists())
