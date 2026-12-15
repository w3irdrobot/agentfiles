"""Offline checks for the keel Ansible playbook, roles, and templates.

The playbook-running tests use the real pinned ansible-playbook when one
is available via KEEL_TOOLS or PATH. The rest check rendered config, run
task scripts against stubs, or compare tasks that must agree with each
other.
"""

import getpass
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"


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


def all_text(relative_path):
    return (ANSIBLE_DIR / relative_path).read_text()


def write_executable(path, content):
    path.write_text(textwrap.dedent(content))
    path.chmod(0o755)
    return path


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class SyntaxCheckTest(unittest.TestCase):
    def test_site_yaml_passes_syntax_check(self):
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        result = subprocess.run(
            [str(REAL_ANSIBLE_PLAYBOOK), "-i", str(FIXTURE_INVENTORY),
             "--syntax-check", "keel/ansible/site.yaml"],
            cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)


class SitePlaybookTest(unittest.TestCase):
    def test_wires_all_nine_roles_in_order_with_tags_and_toggles(self):
        plays = load_yaml("site.yaml")
        self.assertEqual(len(plays), 1)
        roles = plays[0]["roles"]
        expected_order = [
            "base", "tailscale", "nix", "runtime", "git",
            "claude", "codex", "agy", "agentfiles",
        ]
        self.assertEqual([entry["role"] for entry in roles], expected_order)
        for entry in roles:
            self.assertEqual(entry["tags"], [entry["role"]])

        gated = {entry["role"]: entry.get("when") for entry in roles}
        self.assertEqual(gated["claude"], "keel_enable_claude | default(true) | bool")
        self.assertEqual(gated["codex"], "keel_enable_codex | default(true) | bool")
        self.assertEqual(gated["agy"], "keel_enable_agy | default(true) | bool")


class AutomaticConfTest(unittest.TestCase):
    def test_template_pins_dnf5_automatic_behavior(self):
        text = all_text("roles/base/templates/automatic.conf.j2")
        self.assertRegex(text, r"(?m)^\[commands\]\s*$")
        for setting in ("upgrade_type = default", "download_updates = yes",
                        "apply_updates = yes", "reboot = never"):
            self.assertRegex(text, r"(?m)^" + re.escape(setting) + r"\s*$")


class BtrfsRoleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = load_yaml("roles/base/tasks/btrfs.yaml")
        cls.defaults = load_yaml("roles/base/defaults/main.yaml")

    def task_named(self, name):
        return next(t for t in self.tasks if t.get("name") == name)

    def test_mount_points_are_created_with_their_final_owner(self):
        # The ownership task runs after the mount on every run. If it set a
        # different owner from the create task, each rerun would change the
        # mount point and notify restorecon.
        create = self.task_named("Create the subvolume mount points")
        chown = self.task_named("Set the owner of the mounted subvolumes")
        self.assertEqual(create["loop"], chown["loop"])
        for field in ("owner", "group"):
            self.assertEqual(create["ansible.builtin.file"][field],
                             chown["ansible.builtin.file"][field])

        for item in self.defaults["keel_subvolumes"]:
            expected = "root" if item["path"] == "/nix" else "{{ keel_exec_user }}"
            self.assertEqual(item["owner"], expected, item["path"])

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


class BaseRoleTest(unittest.TestCase):
    def test_handlers_flush_at_the_end_of_the_base_role(self):
        # The relabel of the Btrfs mount points must run before the nix,
        # runtime, and agent roles write into them, so base cannot leave its
        # handlers pending until the end of the play.
        tasks = load_yaml("roles/base/tasks/main.yaml")
        self.assertEqual(tasks[-1].get("ansible.builtin.meta"), "flush_handlers")


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class BaseHandlerFlushTest(unittest.TestCase):
    """base's relabel handler runs before the next role's first task.

    The Btrfs mount tasks that notify the handler cannot run locally, so a
    stand-in task notifies it, then base's real flush task runs it before
    the marker task playing the next role's first task.
    """

    def test_relabel_handler_runs_before_the_following_roles_first_task(self):
        main_tasks = load_yaml("roles/base/tasks/main.yaml")
        flush = next(task for task in main_tasks
                     if task.get("ansible.builtin.meta") == "flush_handlers")
        btrfs_tasks = load_yaml("roles/base/tasks/btrfs.yaml")
        probe = next(task for task in btrfs_tasks
                     if task.get("name") == "Check whether restorecon is available")

        with tempfile.TemporaryDirectory() as tmp:
            calls = Path(tmp) / "calls.log"
            stub_bin = Path(tmp) / "bin"
            stub_bin.mkdir()
            write_executable(
                stub_bin / "restorecon",
                f'#!/bin/sh\necho "restorecon $*" >> "{calls}"\nexit 0\n',
            )
            play = [{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {"keel_exec_user": getpass.getuser()},
                "tasks": [
                    probe,
                    {
                        "name": "Stand-in for base's mount tasks",
                        "ansible.builtin.shell": f'echo "mount-task" >> "{calls}"',
                        "changed_when": True,
                        "notify": "Restore SELinux file contexts",
                    },
                    flush,
                    {
                        "name": "The following role's first task",
                        "ansible.builtin.shell": f'echo "next-role-task" >> "{calls}"',
                        "changed_when": False,
                    },
                ],
                "handlers": load_yaml("roles/base/handlers/main.yaml"),
            }]
            playbook = Path(tmp) / "base-handler-flush.yaml"
            playbook.write_text(yaml.safe_dump(play))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            env["PATH"] = f"{stub_bin}{os.pathsep}{env['PATH']}"
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local",
                 str(playbook)],
                cwd=ROOT, env=env, capture_output=True, text=True)
            logged = calls.read_text().splitlines()

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        self.assertEqual(logged[0], "mount-task")
        self.assertTrue(logged[1].startswith("restorecon -R "), logged[1])
        self.assertEqual(logged[2], "next-role-task")


class LinkTaskFollowTest(unittest.TestCase):
    """A `state: link` task that sets owner/group must set `follow: false`.

    Otherwise Ansible chowns the link target instead of the symlink; for
    links into the Nix store that target is a read-only root-owned store
    path, so a rerun reports changed (or fails) instead of 0 changes.
    """

    def test_every_link_task_with_owner_sets_follow_false(self):
        def link_tasks(tasks):
            for task in tasks:
                if "block" in task:
                    yield from link_tasks(task["block"])
                    continue
                file_args = task.get("ansible.builtin.file")
                if (
                    isinstance(file_args, dict)
                    and file_args.get("state") == "link"
                    and ("owner" in file_args or "group" in file_args)
                ):
                    yield task["name"], file_args

        found = []
        for path in sorted(ANSIBLE_DIR.glob("roles/*/tasks/*.yaml")):
            found.extend(link_tasks(load_yaml(path.relative_to(ANSIBLE_DIR))))

        self.assertTrue(found, "expected at least one link task with owner/group")
        for name, file_args in found:
            self.assertIs(file_args.get("follow"), False, msg=name)


class TailscaleRoleTest(unittest.TestCase):
    def test_role_never_runs_tailscale_up(self):
        # keel configure runs the interactive Tailscale login itself, after
        # the playbook, so it can wait for the node and verify SSH.
        self.assertNotIn("tailscale up", all_text("roles/tailscale/tasks/main.yaml"))


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class ServiceAfterInstallTest(unittest.TestCase):
    """The service tasks wait until their package is really in place.

    On a fresh node's --check run the package task only reports that it
    would install, so the unit file does not exist yet and enabling the
    service fails. Each play runs a role's package and service tasks with
    the modules stubbed out: the package task keeps its register and
    reports the scenario's install outcome, and the service task keeps
    the `when` the role ships.
    """

    # (label, check mode, package install reports changed, service task runs)
    SCENARIOS = [
        ("fresh node check run", True, True, False),
        ("configured node check run", True, False, True),
        ("fresh node real run", False, True, True),
    ]

    def test_dnf5_automatic_timer_waits_for_its_package(self):
        self.run_service_play("roles/base/tasks/updates.yaml",
                              "Install dnf5-plugin-automatic",
                              "Enable and start dnf5-automatic.timer")

    def test_tailscaled_waits_for_its_package(self):
        self.run_service_play("roles/tailscale/tasks/main.yaml",
                              "Install tailscale",
                              "Enable and start tailscaled")

    def task_named(self, tasks, name):
        return next(t for t in tasks if t.get("name") == name)

    def run_service_play(self, tasks_path, package_name, service_name):
        tasks = load_yaml(tasks_path)
        package = self.task_named(tasks, package_name)
        service = self.task_named(tasks, service_name)

        for label, check_mode, package_changed, service_runs in self.SCENARIOS:
            with self.subTest(label):
                play = self.service_play(package, service,
                                         package_changed, service_runs)
                self.run_play(play, check_mode)

    def service_play(self, package, service, package_changed, service_runs):
        package_task = {
            "name": package["name"],
            "ansible.builtin.debug": {"msg": "install task ran"},
            "changed_when": package_changed,
            "register": package["register"],
        }
        service_task = {
            "name": service["name"],
            "ansible.builtin.debug": {"msg": "service task ran"},
            "register": "service_task_result",
            "when": service["when"],
        }
        expected = ("the service task to be skipped" if not service_runs
                    else "the service task to run")
        condition = ("service_task_result is skipped" if not service_runs
                     else "not (service_task_result is skipped)")
        return [{
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "tasks": [
                package_task,
                service_task,
                {"name": f"Expect {expected}",
                 "ansible.builtin.assert": {"that": condition}},
            ],
        }]

    def run_play(self, play, check_mode):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "service-after-install.yaml"
            playbook.write_text(yaml.safe_dump(play))
            command = [str(REAL_ANSIBLE_PLAYBOOK),
                       "-i", "localhost,", "-c", "local"]
            if check_mode:
                command.append("--check")
            command.append(str(playbook))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(command, cwd=ROOT, env=env,
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
