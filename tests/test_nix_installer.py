"""The nix-installer run must not report installs to Determinate Systems.

`--diagnostic-endpoint ""` does not stop the traffic: detsys-ids-client
falls back to its default HTTPS transport when the configured endpoint
fails to construct (src/builder.rs, transport_or_default). The switch that
actually turns reporting off is DETSYS_IDS_TELEMETRY=disabled (src/lib.rs,
is_telemetry_enabled; the builder then uses Transports::none, src/builder.rs,
transport). The role must set that environment variable on the installer
invocation and must not rely on the endpoint flag.

The installer really runs inside run-role, where intercepting the process is
not possible, so this is a static check on the task's own definition.
"""

from pathlib import Path
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
MAIN_TASKS = REPO / "keel/ansible/roles/nix/tasks/main.yml"
INSTALLER_TASK = "Run the pinned installer"


def find_installer_task(node=None):
    if node is None:
        node = yaml.safe_load(MAIN_TASKS.read_text(encoding="utf-8"))
    if isinstance(node, list):
        for item in node:
            found = find_installer_task(item)
            if found is not None:
                return found
        return None
    if isinstance(node, dict):
        if node.get("name") == INSTALLER_TASK:
            return node
        for value in node.values():
            found = find_installer_task(value)
            if found is not None:
                return found
    return None


class NixInstallerTelemetryTest(unittest.TestCase):
    def setUp(self):
        self.task = find_installer_task()
        self.assertIsNotNone(
            self.task, f"no {INSTALLER_TASK!r} task in {MAIN_TASKS}")

    def test_the_installer_runs_with_telemetry_disabled(self):
        environment = self.task.get("environment") or {}
        self.assertEqual(environment.get("DETSYS_IDS_TELEMETRY"), "disabled")

    def test_the_installer_does_not_rely_on_the_endpoint_flag(self):
        argv = self.task["ansible.builtin.command"]["argv"]
        self.assertNotIn("--diagnostic-endpoint", argv)


if __name__ == "__main__":
    unittest.main()
