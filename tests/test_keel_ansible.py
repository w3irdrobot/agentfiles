"""Offline checks for the keel Ansible playbook, roles, and templates.

The syntax-check test runs the real pinned ansible-playbook when one is
available via KEEL_TOOLS or PATH; everything else parses the role files.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"
EXPECTED_SUBVOLUMES = {
    "@projects": "/home/{{ keel_exec_user }}/projects",
    "@cache": "/home/{{ keel_exec_user }}/.cache",
    "@cargo": "/home/{{ keel_exec_user }}/.cargo",
    "@containers": "/home/{{ keel_exec_user }}/.local/share/containers",
    "@nix": "/nix",
}


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")


def load_yaml(relative_path):
    with open(ANSIBLE_DIR / relative_path) as handle:
        return yaml.safe_load(handle)


def tasks_using(tasks, module):
    return [task for task in tasks if isinstance(task, dict) and module in task]


def all_text(relative_path):
    return (ANSIBLE_DIR / relative_path).read_text()


class SitePlaybookTest(unittest.TestCase):
    def test_site_targets_all_with_tagged_roles(self):
        plays = load_yaml("site.yml")
        self.assertEqual(len(plays), 1)
        play = plays[0]
        self.assertEqual(play["hosts"], "all")
        roles = {entry["role"]: entry.get("tags") for entry in play["roles"]}
        self.assertEqual(roles, {"base": ["base"], "tailscale": ["tailscale"]})

    def test_ansible_cfg_sets_roles_path(self):
        cfg = all_text("ansible.cfg")
        self.assertRegex(cfg, r"(?m)^roles_path\s*=")


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class SyntaxCheckTest(unittest.TestCase):
    def test_site_yml_passes_syntax_check(self):
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        result = subprocess.run(
            [str(REAL_ANSIBLE_PLAYBOOK), "-i", str(FIXTURE_INVENTORY),
             "--syntax-check", "keel/ansible/site.yml"],
            cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)


class AutomaticConfTest(unittest.TestCase):
    def test_template_pins_dnf5_automatic_behavior(self):
        text = all_text("roles/base/templates/automatic.conf.j2")
        self.assertRegex(text, r"(?m)^\[commands\]\s*$")
        for setting in ("upgrade_type = default", "download_updates = yes",
                        "apply_updates = yes", "reboot = never"):
            self.assertRegex(text, r"(?m)^" + re.escape(setting) + r"\s*$")

    def test_updates_task_renders_config_and_starts_timer(self):
        tasks = load_yaml("roles/base/tasks/updates.yml")
        template = tasks_using(tasks, "ansible.builtin.template")[0]
        self.assertEqual(template["ansible.builtin.template"]["dest"],
                         "/etc/dnf/automatic.conf")
        self.assertEqual(template["ansible.builtin.template"]["mode"], "0644")
        self.assertEqual(template["ansible.builtin.template"]["owner"], "root")
        services = tasks_using(tasks, "ansible.builtin.systemd_service")
        self.assertEqual(services[0]["ansible.builtin.systemd_service"]["name"],
                         "dnf5-automatic.timer")
        self.assertTrue(services[0]["ansible.builtin.systemd_service"]["enabled"])
        self.assertEqual(services[0]["ansible.builtin.systemd_service"]["state"],
                         "started")


class BtrfsRoleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = load_yaml("roles/base/tasks/btrfs.yml")
        cls.main = load_yaml("roles/base/tasks/main.yml")
        cls.defaults = load_yaml("roles/base/defaults/main.yml")
        cls.handlers = load_yaml("roles/base/handlers/main.yml")

    def fail_task_msgs(self):
        return [task["ansible.builtin.fail"]["msg"]
                for task in tasks_using(self.tasks, "ansible.builtin.fail")]

    def test_hostname_is_set_from_keel_node_name(self):
        hostname = tasks_using(self.main, "ansible.builtin.hostname")[0]
        self.assertEqual(hostname["ansible.builtin.hostname"]["name"],
                         "{{ keel_node_name }}")

    def test_btrfs_progs_installed(self):
        dnf = tasks_using(self.tasks, "ansible.builtin.dnf")[0]
        self.assertEqual(dnf["ansible.builtin.dnf"]["name"], "btrfs-progs")

    def test_unresolved_device_message_points_at_outputs_tf(self):
        msgs = " ".join(self.fail_task_msgs())
        self.assertIn("data_volume_id", msgs)
        self.assertIn("outputs.tf", msgs)

    def test_root_disk_is_refused(self):
        msgs = " ".join(self.fail_task_msgs())
        self.assertIn("root disk", msgs)

    def test_partitioned_device_is_refused(self):
        msgs = " ".join(self.fail_task_msgs())
        self.assertIn("partition", msgs)

    def test_non_btrfs_filesystem_is_refused(self):
        msgs = " ".join(self.fail_task_msgs())
        self.assertIn("non-Btrfs", msgs)

    def test_format_only_when_unformatted_and_labelled(self):
        format_tasks = tasks_using(self.tasks, "community.general.filesystem")
        self.assertEqual(len(format_tasks), 1)
        task = format_tasks[0]
        self.assertEqual(task["community.general.filesystem"]["fstype"], "btrfs")
        self.assertIn("agent-data", task["community.general.filesystem"]["opts"])
        self.assertIn("length == 0", str(task["when"]))

    def test_top_level_mounted_by_uuid_with_subvolid_5(self):
        mounts = tasks_using(self.tasks, "ansible.posix.mount")
        top = [m for m in mounts
               if m["ansible.posix.mount"]["path"] == "/srv/agent-data"]
        self.assertEqual(len(top), 1)
        mount = top[0]["ansible.posix.mount"]
        self.assertTrue(mount["src"].startswith("UUID="))
        self.assertEqual(mount["fstype"], "btrfs")
        self.assertEqual(mount["opts"], "defaults,subvolid=5")
        self.assertEqual(mount["state"], "mounted")

    def test_five_subvolumes_defined(self):
        subvolumes = {item["name"]: item["path"]
                      for item in self.defaults["keel_subvolumes"]}
        self.assertEqual(subvolumes, EXPECTED_SUBVOLUMES)

    def test_subvolumes_created_idempotently(self):
        creates = [t for t in tasks_using(self.tasks, "ansible.builtin.command")
                   if "subvolume create" in str(t["ansible.builtin.command"])]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0]["loop"], "{{ keel_subvolumes }}")
        self.assertIn("keel_existing_subvolumes", str(creates[0]["when"]))

    def test_subvolumes_mounted_by_uuid(self):
        mounts = tasks_using(self.tasks, "ansible.posix.mount")
        looped = [m for m in mounts if m.get("loop") == "{{ keel_subvolumes }}"]
        self.assertEqual(len(looped), 1)
        mount = looped[0]["ansible.posix.mount"]
        self.assertTrue(mount["src"].startswith("UUID="))
        self.assertEqual(mount["opts"], "defaults,subvol={{ item.name }}")
        self.assertEqual(mount["fstype"], "btrfs")
        self.assertEqual(mount["state"], "mounted")

    def test_every_mount_uses_uuid(self):
        for mount in tasks_using(self.tasks, "ansible.posix.mount"):
            self.assertTrue(mount["ansible.posix.mount"]["src"].startswith("UUID="))

    def test_root_filesystem_is_never_mounted(self):
        for mount in tasks_using(self.tasks, "ansible.posix.mount"):
            self.assertNotEqual(mount["ansible.posix.mount"]["path"], "/")

    def test_user_mount_points_owned_by_exec_user(self):
        owned = [
            task for task in tasks_using(self.tasks, "ansible.builtin.file")
            if task["ansible.builtin.file"].get("owner") == "{{ keel_exec_user }}"
            and task.get("loop") == "{{ keel_subvolumes | rejectattr('name', 'equalto', '@nix') | list }}"
        ]
        self.assertEqual(len(owned), 1)

    def task_named(self, name):
        return next(t for t in self.tasks if t.get("name") == name)

    def test_root_disk_resolution_strips_btrfs_subvolume_suffix(self):
        script = self.task_named(
            "Resolve the disk backing the root filesystem")["ansible.builtin.shell"]
        script = script.replace(
            "{{ keel_root_source.stdout | trim }}",
            "/dev/mapper/agent--system-root[/@rootfs]")
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            stub = bindir / "lsblk"
            stub.write_text(
                "#!/bin/bash\n"
                "case \"${!#}\" in\n"
                "  /dev/mapper/agent--system-root) echo nvme0n1p3 ;;\n"
                "  /dev/nvme0n1p3) echo nvme0n1 ;;\n"
                "  /dev/nvme0n1) ;;\n"
                "esac\n")
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")
            out = subprocess.run(["bash", "-c", script], env=env,
                                 capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, msg=out.stderr)
        self.assertEqual(out.stdout, "nvme0n1")

    def test_subvolume_listing_is_skipped_in_check_mode(self):
        task = self.task_named("List existing subvolumes")
        self.assertIn("not ansible_check_mode", str(task["when"]))

    def test_uuid_probe_tolerates_unformatted_device(self):
        task = self.task_named("Read the Btrfs filesystem UUID")
        self.assertIs(task["failed_when"], False)

    def test_restorecon_handler_exists_and_is_notified(self):
        self.assertIn("restorecon", json.dumps(self.handlers))
        notified = [task for task in self.tasks
                    if "Restore SELinux file contexts" in str(task.get("notify", ""))]
        self.assertTrue(notified, "expected mount/ownership tasks to notify restorecon")


class TailscaleRoleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = load_yaml("roles/tailscale/tasks/main.yml")
        cls.text = all_text("roles/tailscale/tasks/main.yml")

    def test_repo_enforces_gpg_checks(self):
        repos = tasks_using(self.tasks, "ansible.builtin.yum_repository")
        self.assertEqual(len(repos), 1)
        repo = repos[0]["ansible.builtin.yum_repository"]
        self.assertEqual(repo["name"], "tailscale-stable")
        self.assertEqual(repo["description"], "Tailscale stable")
        self.assertEqual(repo["file"], "tailscale")
        self.assertEqual(repo["baseurl"],
                         "https://pkgs.tailscale.com/stable/fedora/$basearch")
        self.assertTrue(repo["enabled"])
        self.assertTrue(repo["gpgcheck"])
        self.assertTrue(repo["repo_gpgcheck"])
        self.assertEqual(repo["gpgkey"],
                         "https://pkgs.tailscale.com/stable/fedora/repo.gpg")

    def test_tailscale_is_installed(self):
        installs = tasks_using(self.tasks, "ansible.builtin.dnf")
        self.assertEqual(installs[0]["ansible.builtin.dnf"]["name"], "tailscale")

    def test_tailscaled_is_enabled_and_started(self):
        services = tasks_using(self.tasks, "ansible.builtin.systemd_service")
        self.assertEqual(services[0]["ansible.builtin.systemd_service"]["name"],
                         "tailscaled.service")
        self.assertTrue(services[0]["ansible.builtin.systemd_service"]["enabled"])
        self.assertEqual(services[0]["ansible.builtin.systemd_service"]["state"],
                         "started")

    def test_role_never_runs_tailscale_up(self):
        self.assertNotIn("tailscale up", self.text)


if __name__ == "__main__":
    unittest.main()
