"""The base role must never format a device that has a filesystem, and
must never mount under the execution user's home.

Drives the real role through the pinned ansible-playbook in check mode, with
a scratch image file standing in for the data device. Check mode proves the
behavior without root or a block device: the probe task always runs, so the
guard sees the same facts it would see on a real node, and a Btrfs-formatted
image gives the mount and home-link tasks a filesystem to work with.
"""

import getpass
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"
SBIN_DIRS = ("/sbin", "/usr/sbin", "/usr/local/sbin")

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
        keel_resolved_data_device: "{{ image }}"
        keel_execution_user_home: "{{ tmp }}/home"
        keel_data_top_mount: "{{ tmp }}/mnt/top"
        keel_fstab: "{{ tmp }}/scratch.fstab"
        keel_subvolumes:
          - name: "@projects"
            path: "{{ tmp }}/mnt/projects"
    - name: Report what the role decided
      ansible.builtin.debug:
        msg: "has_filesystem={{ keel_device_has_filesystem }}"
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


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    for directory in SBIN_DIRS:
        candidate = Path(directory) / name
        if candidate.exists():
            return str(candidate)
    return None


# Like SCENARIO, but with user-owned subvolumes linked from a fake home,
# so the home-link tasks have something to chew on.
USER_SCENARIO = """\
- name: Probe the home-link tasks
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply the disk tasks
      ansible.builtin.import_role:
        name: base
        tasks_from: disk
      vars:
        keel_resolved_data_device: "{{ image }}"
        keel_execution_user: "{{ user }}"
        keel_execution_user_home: "{{ tmp }}/home"
        keel_data_top_mount: "{{ tmp }}/mnt/top"
        keel_fstab: "{{ tmp }}/scratch.fstab"
        keel_subvolumes:
          - name: "@projects"
            path: "{{ tmp }}/srv/projects"
            home: "{{ tmp }}/home/projects"
          - name: "@containers"
            path: "{{ tmp }}/srv/containers"
            home: "{{ tmp }}/home/.local/share/containers"
"""


def has_mkfs_ext4():
    """Whether the formatted-image test can run; fails loudly in CI."""
    if find_tool("mkfs.ext4"):
        return True
    if os.environ.get("CI"):
        raise RuntimeError(
            "mkfs.ext4 not available; install e2fsprogs to run "
            "test_formatted_device_is_refused_not_reformatted")
    return False


def has_mkfs_btrfs():
    """Whether the home-link tests can run; fails loudly in CI."""
    if find_tool("mkfs.btrfs"):
        return True
    if os.environ.get("CI"):
        raise RuntimeError(
            "mkfs.btrfs not available; install btrfs-progs to run "
            "the home-link tests")
    return False


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
class DataDeviceGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.image = self.tmpdir / "data.img"
        with self.image.open("wb") as handle:
            handle.truncate(32 * 1024 * 1024)

    def run_disk_tasks(self, extra_path=None):
        scenario = self.tmpdir / "scenario.yml"
        scenario.write_text(SCENARIO, encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        sbin = ":".join(SBIN_DIRS)
        env = os.environ.copy()
        # The role probes the device with blkid, which lives in sbin on a
        # real node; make sure the check run can find it too.
        env["PATH"] = (extra_path if extra_path is not None
                       else f"{sbin}:{env.get('PATH', '')}")
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(cfg)
        return subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "--check",
             "-e", f"image={self.image}",
             "-e", f"tmp={self.tmpdir}",
             str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def image_uuid(self):
        blkid = find_tool("blkid")
        result = subprocess.run(
            [blkid, "-s", "UUID", "-o", "value", str(self.image)],
            capture_output=True, text=True, check=False)
        return result.stdout.strip()

    def test_blank_device_is_a_format_candidate(self):
        result = self.run_disk_tasks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("has_filesystem=False", result.stdout)
        match = re.search(
            r"Format the data device as Btrfs.*?\n(changed|skipping|ok):",
            result.stdout, re.DOTALL)
        self.assertIsNotNone(match, "format task did not appear in the output")
        self.assertEqual(match.group(1), "changed")

    @unittest.skipUnless(has_mkfs_ext4(), "mkfs.ext4 not available (e2fsprogs)")
    def test_formatted_device_is_refused_not_reformatted(self):
        subprocess.run([find_tool("mkfs.ext4"), "-F", str(self.image)],
                       check=True, capture_output=True)
        uuid_before = self.image_uuid()
        result = self.run_disk_tasks()
        self.assertNotEqual(result.returncode, 0,
                            "a formatted device must stop the play")
        self.assertIn("refusing to format", result.stdout)
        self.assertIn(str(self.image), result.stdout)
        self.assertNotIn("Format the data device as Btrfs", result.stdout)
        self.assertEqual(self.image_uuid(), uuid_before,
                         "the existing filesystem was touched")

    def test_blkid_failure_stops_the_play(self):
        # A blkid that exits with something other than 0 or 2 (here 64,
        # as if the device vanished mid-probe) must stop the play before
        # the format task runs.
        stub_dir = self.tmpdir / "stub-bin"
        stub_dir.mkdir()
        blkid = stub_dir / "blkid"
        blkid.write_text("#!/bin/sh\nexit 64\n", encoding="utf-8")
        blkid.chmod(0o755)
        result = self.run_disk_tasks(extra_path=f"{stub_dir}:/usr/bin:/bin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not probe", result.stdout)
        self.assertIn(str(self.image), result.stdout)
        self.assertNotIn("Format the data device as Btrfs", result.stdout)


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
@unittest.skipUnless(has_mkfs_btrfs(), "mkfs.btrfs not available (btrfs-progs)")
class HomeLinkTest(unittest.TestCase):
    """The home paths must become symlinks the execution user owns.

    The mounts live under root-owned /srv, so the only thing the role still
    does under the home is create the links — as the execution user, since
    root writing under the home would follow a planted symlink. A real
    directory at a home path is never moved, emptied, or merged: the run
    fails naming it, whatever it holds.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.image = self.tmpdir / "data.img"
        with self.image.open("wb") as handle:
            handle.truncate(256 * 1024 * 1024)
        subprocess.run([find_tool("mkfs.btrfs"), "-q", str(self.image)],
                       check=True, capture_output=True)
        self.home = self.tmpdir / "home"
        self.home.mkdir()
        self.srv = self.tmpdir / "srv"
        self.srv.mkdir()
        for name in ("projects", "containers"):
            (self.srv / name).mkdir()

    def run_disk_tasks(self):
        scenario = self.tmpdir / "scenario.yml"
        scenario.write_text(USER_SCENARIO, encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        env = os.environ.copy()
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(cfg)
        sbin = ":".join(SBIN_DIRS)
        env["PATH"] = f"{sbin}:{env.get('PATH', '')}"
        return subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "--check",
             "-e", f"image={self.image}",
             "-e", f"tmp={self.tmpdir}",
             "-e", f"user={getpass.getuser()}",
             str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def test_a_real_directory_at_a_home_path_is_refused(self):
        target = self.home / "projects"
        target.mkdir()
        (target / "work.txt").write_text("work\n", encoding="utf-8")

        result = self.run_disk_tasks()

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("is a real directory", output)
        self.assertIn(str(target), output)
        # Nothing was moved: the directory and its contents are as they were.
        self.assertTrue(target.is_dir())
        self.assertEqual("work\n",
                         (target / "work.txt").read_text(encoding="utf-8"))

    def test_an_empty_real_directory_is_refused_too(self):
        target = self.home / "projects"
        target.mkdir()

        result = self.run_disk_tasks()

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("is a real directory", output)
        self.assertIn(str(target), output)
        self.assertTrue(target.is_dir())

    def test_a_foreign_symlink_at_a_home_path_is_refused(self):
        elsewhere = self.tmpdir / "elsewhere"
        elsewhere.mkdir()
        (self.home / "projects").symlink_to(elsewhere)

        result = self.run_disk_tasks()

        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("is a symlink to", output)
        self.assertIn(str(self.home / "projects"), output)
        self.assertTrue((self.home / "projects").is_symlink())

    def test_the_home_itself_is_never_a_parent_task_item(self):
        # The parent-directory task must skip the home itself: Fedora homes
        # are 0700, and a 0755 on them would open the user's files to
        # everyone else on the node.
        result = self.run_disk_tasks()

        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        task_output = re.search(
            r"Create the home paths' parent directories.*?\nTASK ",
            result.stdout, re.DOTALL)
        self.assertIsNotNone(task_output,
                             "parent task did not appear in output")
        output = task_output.group(0)
        self.assertNotIn(f"item={self.home})", output)
        self.assertIn(str(self.home / ".local" / "share"), output)

    def test_the_correct_symlink_is_left_alone(self):
        (self.home / "projects").symlink_to(self.srv / "projects")

        result = self.run_disk_tasks()

        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertEqual(str(self.srv / "projects"),
                         os.readlink(self.home / "projects"))


class MountNofailTest(unittest.TestCase):
    """The data mounts must not strand a node at boot when the volume is
    absent, so their fstab options carry nofail and a short device timeout."""

    def test_data_mounts_use_nofail_and_a_short_device_timeout(self):
        import yaml
        disk = ROLES / "base/tasks/disk.yml"
        tasks = yaml.safe_load(disk.read_text(encoding="utf-8"))
        mounts = [
            task["ansible.posix.mount"]
            for document in tasks
            for task in (document if isinstance(document, list) else [document])
            if isinstance(task, dict) and "ansible.posix.mount" in task
        ]
        self.assertEqual(2, len(mounts),
                         "expected the top-level and subvolume mount tasks")
        for mount in mounts:
            opts = mount["opts"]
            self.assertIn(
                "nofail", opts, f"{mount['path']} misses nofail: {opts}")
            self.assertIn("x-systemd.device-timeout=", opts,
                          f"{mount['path']} misses a device timeout: {opts}")


if __name__ == "__main__":
    unittest.main()
