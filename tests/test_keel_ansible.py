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
import stat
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
    def test_wires_all_roles_in_order_with_tags_and_toggles(self):
        plays = load_yaml("site.yaml")
        self.assertEqual(
            [play["name"] for play in plays],
            ["Configure Keel node", "Configure Hindsight clients"],
        )
        for play in plays:
            self.assertEqual(
                play["hosts"],
                "{{ 'keel_targets' if 'keel_targets' in groups else 'all' }}",
            )
        roles = plays[0]["roles"]
        expected_order = [
            "base", "tailscale", "nix", "runtime", "git", "keyring",
            "claude", "codex", "agy", "maple", "paseo", "anytype", "gui",
            "playwright", "agentfiles", "hindsight_server",
        ]
        self.assertEqual([entry["role"] for entry in roles], expected_order)
        for entry in roles[:-1]:
            self.assertEqual(entry["tags"], [entry["role"]])
        self.assertEqual(roles[-1]["tags"], ["hindsight", "hindsight_server"])
        self.assertEqual(roles[-1]["when"], [
            "keel_enable_hindsight | default(false) | bool",
            "keel_node_role | default('worker') == 'primary'",
        ])
        self.assertEqual(plays[1]["roles"], [{
            "role": "hindsight_client",
            "tags": ["hindsight", "hindsight_client"],
        }])

        gated = {entry["role"]: entry.get("when") for entry in roles}
        self.assertEqual(gated["claude"], "keel_enable_claude | default(true) | bool")
        self.assertEqual(gated["codex"], "keel_enable_codex | default(true) | bool")
        self.assertEqual(gated["agy"], "keel_enable_agy | default(true) | bool")
        self.assertEqual(gated["maple"], "keel_enable_maple | default(true) | bool")
        self.assertEqual(gated["paseo"], "keel_enable_paseo | default(true) | bool")
        self.assertEqual(gated["anytype"], "keel_enable_anytype | default(false) | bool")
        self.assertEqual(gated["gui"], "keel_enable_gui | default(false) | bool")
        self.assertEqual(
            gated["playwright"], "keel_enable_playwright | default(false) | bool")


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
    def test_libdnf5_guard_runs_first_in_base_role(self):
        tasks = load_yaml("roles/base/tasks/main.yaml")
        probe, install, fail = tasks[:3]

        self.assertEqual(
            probe["ansible.builtin.command"],
            {"argv": ["rpm", "-q", "python3-libdnf5"]},
        )
        self.assertIs(probe["check_mode"], False)
        self.assertIs(probe["changed_when"], False)
        self.assertIs(probe["failed_when"], False)

        self.assertEqual(
            install["ansible.builtin.dnf"],
            {"name": "python3-libdnf5", "state": "present"},
        )
        self.assertEqual(
            fail["ansible.builtin.fail"],
            {"msg": "python3-libdnf5 is missing; run keel configure once without --check"},
        )

    def test_handlers_flush_at_the_end_of_the_base_role(self):
        # The relabel of the Btrfs mount points must run before the nix,
        # runtime, and agent roles write into them, so base cannot leave its
        # handlers pending until the end of the play.
        tasks = load_yaml("roles/base/tasks/main.yaml")
        self.assertEqual(tasks[-1].get("ansible.builtin.meta"), "flush_handlers")

    def test_main_imports_the_key_tasks(self):
        tasks = load_yaml("roles/base/tasks/main.yaml")
        keys_import = next(
            task for task in tasks
            if task.get("ansible.builtin.import_tasks") == "keys.yaml"
        )
        self.assertEqual(
            keys_import["name"], "Sync the login keys from the fleet's keys/ directories"
        )

    def test_base_role_installs_vim_enhanced(self):
        tasks = load_yaml("roles/base/tasks/main.yaml")
        vim_tasks = [
            task for task in tasks[3:-1]
            if task.get("ansible.builtin.dnf") == {
                "name": "vim-enhanced",
                "state": "present",
            }
        ]
        self.assertEqual(len(vim_tasks), 1)
        self.assertEqual(vim_tasks[0]["name"], "Install vim")


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class BaseLibdnf5GuardTest(unittest.TestCase):
    """The base role's python3-libdnf5 guard handles check mode and real runs.

    Runs the first three tasks from roles/base/tasks/main.yaml against a stub
    rpm binary, replacing only the dnf module call with a marker task so the
    real conditions decide whether it runs or skips.
    """

    def run_guard(self, rpm_exit_code, check_mode=False):
        probe, install, fail = load_yaml("roles/base/tasks/main.yaml")[:3]
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            stub_bin = scratch / "bin"
            stub_bin.mkdir()
            write_executable(
                stub_bin / "rpm",
                f"#!/bin/sh\nexit {rpm_exit_code}\n",
            )
            marker = scratch / "dnf-installed"
            install_stub = {
                "name": install["name"],
                "ansible.builtin.shell": f'touch "{marker}"',
                "when": install["when"],
            }
            play = [{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "tasks": [probe, install_stub, fail],
            }]
            playbook = scratch / "libdnf5-guard.yaml"
            playbook.write_text(yaml.safe_dump(play))
            command = [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local"]
            if check_mode:
                command.append("--check")
            command.append(str(playbook))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            env["PATH"] = f"{stub_bin}{os.pathsep}{env['PATH']}"
            result = subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True
            )
            installed = marker.exists()
        return result, installed

    def test_check_mode_stops_when_python3_libdnf5_is_missing(self):
        result, installed = self.run_guard(rpm_exit_code=1, check_mode=True)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "python3-libdnf5 is missing; run keel configure once without --check",
            result.stdout + result.stderr,
        )
        self.assertIn("changed=0", result.stdout)
        self.assertFalse(installed)

    def test_check_mode_passes_when_python3_libdnf5_is_installed(self):
        result, installed = self.run_guard(rpm_exit_code=0, check_mode=True)

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("changed=0", result.stdout)
        self.assertFalse(installed)

    def test_real_run_installs_when_python3_libdnf5_is_missing(self):
        result, installed = self.run_guard(rpm_exit_code=1, check_mode=False)

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertTrue(installed)

    def test_real_run_skips_install_when_python3_libdnf5_is_installed(self):
        result, installed = self.run_guard(rpm_exit_code=0, check_mode=False)

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("changed=0", result.stdout)
        self.assertFalse(installed)


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class BaseKeysRoleTest(unittest.TestCase):
    """keys.yaml sets each login's authorized_keys to exactly the fleet's keys.

    The tasks run against a scratch home: keel_key_logins normally points at
    /root and the execution user's home, and the test overrides both to
    directories the current user owns, with the same task file the role
    ships.
    """

    ROOT_KEYS = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e/CRAz5WlDCD/V9Dsn6Vm fixture-a@example",
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKdFuX1NdiFrDgyRYo4fZ8So22+AEtGsHic/IZ3ucG62 fixture-c@example",
    ]
    AGENT_KEYS = [
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGR8iRDiPApHwnPHbHcqwgDkumS1eQMC10k9B/c+nYBt fixture-b@example",
    ]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root_home = self.home / "root"
        self.agent_home = self.home / "agent"

    def logins(self, root_keys=None, agent_keys=None):
        return [
            {
                "login": "root",
                "user": getpass.getuser(),
                "home": str(self.root_home),
                "keys": self.ROOT_KEYS if root_keys is None else root_keys,
            },
            {
                "login": "agent",
                "user": getpass.getuser(),
                "home": str(self.agent_home),
                "keys": self.AGENT_KEYS if agent_keys is None else agent_keys,
            },
        ]

    def run_keys_tasks(self, logins, check_mode=False, extra_env=None):
        play = [{
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {"keel_key_logins": logins},
            "tasks": load_yaml("roles/base/tasks/keys.yaml"),
        }]
        playbook = self.home / "keys-play.yaml"
        playbook.write_text(yaml.safe_dump(play))
        command = [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local"]
        if check_mode:
            command.append("--check")
        command.append(str(playbook))
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        if extra_env:
            env.update(extra_env)
        return subprocess.run(command, cwd=ROOT, env=env,
                               capture_output=True, text=True)

    def authorized_keys(self, home):
        return (home / ".ssh/authorized_keys").read_text()

    def test_writes_exactly_the_listed_keys_with_modes_and_owners(self):
        result = self.run_keys_tasks(self.logins())

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        for home, keys in ((self.root_home, self.ROOT_KEYS),
                           (self.agent_home, self.AGENT_KEYS)):
            ssh_dir = home / ".ssh"
            keys_file = ssh_dir / "authorized_keys"
            self.assertEqual(keys_file.read_text(), "\n".join(keys) + "\n")
            self.assertEqual(stat.S_IMODE(ssh_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(keys_file.stat().st_mode), 0o600)
            self.assertEqual(keys_file.owner(), getpass.getuser())

    def test_removes_a_key_that_is_no_longer_listed(self):
        self.run_keys_tasks(self.logins())
        stale = self.root_home / ".ssh/authorized_keys"
        stale.write_text(
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAaoWZiZzzSuWsVweTNDmj6R0od47xTU2cb1/VU3Y07K hand-added@example\n"
            + stale.read_text()
        )

        result = self.run_keys_tasks(self.logins())

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        self.assertEqual(self.authorized_keys(self.root_home),
                         "\n".join(self.ROOT_KEYS) + "\n")

    def test_rerun_with_unchanged_keys_reports_no_changes(self):
        self.run_keys_tasks(self.logins())

        result = self.run_keys_tasks(self.logins())

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        self.assertIn("changed=0", result.stdout)

    def test_fresh_home_check_mode_passes_and_writes_nothing(self):
        result = self.run_keys_tasks(self.logins(), check_mode=True)

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        self.assertFalse(self.root_home.exists())
        self.assertFalse(self.agent_home.exists())

    def test_empty_key_list_fails_the_play(self):
        result = self.run_keys_tasks(self.logins(agent_keys=[]))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to overwrite", result.stdout + result.stderr)
        self.assertFalse((self.agent_home / ".ssh/authorized_keys").exists())

    def test_restorecon_runs_over_both_ssh_directories(self):
        stub_bin = self.home / "bin"
        stub_bin.mkdir()
        calls = self.home / "restorecon-calls"
        write_executable(
            stub_bin / "restorecon",
            f'#!/bin/sh\necho "restorecon $*" >> "{calls}"\nexit 0\n',
        )

        result = self.run_keys_tasks(
            self.logins(),
            extra_env={"PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}"},
        )

        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        logged = calls.read_text().splitlines()
        self.assertEqual(
            logged,
            [
                f"restorecon -R {self.root_home}/.ssh",
                f"restorecon -R {self.agent_home}/.ssh",
            ],
        )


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
