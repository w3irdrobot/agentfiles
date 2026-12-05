"""The base role must never format a device that already has a filesystem.

Drives the real role through the pinned ansible-playbook in check mode, with
a scratch image file standing in for the data device. Check mode proves the
behavior without root or a block device: the probe task always runs, so the
format task sees the same facts it would see on a real node.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"

SCENARIO = """\
- name: Probe the disk guard
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply the disk tasks
      ansible.builtin.import_role:
        name: base
        tasks_from: disk
      vars:
        keel_data_device: "{{ image }}"
        keel_execution_user_home: "{{ tmp }}/home"
        keel_data_top_mount: "{{ tmp }}/mnt/top"
        keel_subvolumes:
          - name: "@projects"
            path: "{{ tmp }}/mnt/projects"
            owner: false
    - name: Report what the role decided
      ansible.builtin.debug:
        msg: "has_filesystem={{ keel_data_device_has_filesystem }}"
"""


def find_ansible_playbook():
    override = os.environ.get("ANSIBLE_PLAYBOOK")
    if override:
        return override
    tools = Path(os.environ.get(
        "KEEL_TOOLS", str(Path.home() / ".local/state/keel/tools")))
    candidate = tools / "bin" / "ansible-playbook"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ansible-playbook")


def _find_mkfs():
    for tool in ("mkfs.ext4", "mkfs.btrfs"):
        found = shutil.which(tool)
        if found:
            return found
        for sbin in ("/sbin", "/usr/sbin", "/usr/local/sbin"):
            candidate = Path(sbin) / tool
            if candidate.exists():
                return str(candidate)
    return None


def have_mkfs():
    return _find_mkfs() is not None


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
@unittest.skipUnless(have_mkfs(), "no mkfs.ext4 or mkfs.btrfs available")
class DataDeviceGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.image = self.tmpdir / "data.img"
        with self.image.open("wb") as handle:
            handle.truncate(32 * 1024 * 1024)

    def run_disk_tasks(self):
        scenario = self.tmpdir / "scenario.yml"
        scenario.write_text(SCENARIO, encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        env = os.environ.copy()
        # The role probes the device with blkid, which lives in sbin on a
        # real Fedora node; make sure the check run can find it too.
        sbin_dirs = ["/sbin", "/usr/sbin", "/usr/local/sbin"]
        env["PATH"] = ":".join(sbin_dirs + [env.get("PATH", "")])
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(cfg)
        result = subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "--check",
             "-e", f"image={self.image}",
             "-e", f"tmp={self.tmpdir}",
             str(scenario)],
            capture_output=True, text=True, env=env, check=False)
        return result

    @staticmethod
    def format_task_result(stdout):
        match = re.search(
            r"Format the data device as Btrfs.*?\n(skipping|changed|ok):",
            stdout, re.DOTALL)
        assert match, "format task did not appear in the output"
        return match.group(1)

    def test_blank_device_is_a_format_candidate(self):
        result = self.run_disk_tasks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("has_filesystem=False", result.stdout)
        self.assertEqual(self.format_task_result(result.stdout), "changed")

    def test_formatted_device_is_left_alone(self):
        subprocess.run([_find_mkfs(), "-F", str(self.image)], check=True,
                       capture_output=True)
        result = self.run_disk_tasks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("has_filesystem=True", result.stdout)
        # The format task must not run: in check mode a filesystem module
        # that decides to change the device reports changed.
        self.assertEqual(self.format_task_result(result.stdout), "skipping")


if __name__ == "__main__":
    unittest.main()
