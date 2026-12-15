"""Behavior tests for the nix role (keel/ansible/roles/nix).

The syntax-check and template-render tests run the real pinned
ansible-playbook when one is available via KEEL_TOOLS or PATH. The rest run
the rendered shell helper in a clean bash, run the build helper against a
stub nix, and inspect the service tasks' check-mode guards.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLE_DIR = ANSIBLE_DIR / "roles" / "nix"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")

EXEC_USER = "agent"


def render_template(name, variables):
    """Render a role template with the pinned ansible-playbook."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "rendered"
        playbook = Path(tmp) / "render.yaml"
        play = {
            "hosts": "localhost",
            "gather_facts": False,
            "vars": variables,
            "tasks": [{
                "ansible.builtin.template": {
                    "src": str(ROLE_DIR / "templates" / name),
                    "dest": str(out),
                },
            }],
        }
        playbook.write_text(yaml.safe_dump([play]))
        env = dict(os.environ,
                   ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        result = subprocess.run(
            [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local",
             str(playbook)],
            cwd=ROOT, env=env, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(
                f"rendering {name} failed:\n{result.stdout}\n{result.stderr}")
        return out.read_text()


NIX_CONF_VARIABLES = {
    "keel_exec_user": EXEC_USER,
    "keel_nix_max_jobs": 2,
    "keel_nix_cores": 4,
    "keel_nix_min_free": "10737418240",
    "keel_nix_max_free": "21474836480",
}


def parse_ini_lines(text):
    settings = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        settings[key.strip()] = value.strip()
    return settings


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class SyntaxCheckTest(unittest.TestCase):
    def test_nix_role_passes_syntax_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "nix-role-check.yaml"
            playbook.write_text(
                "- hosts: localhost\n"
                "  gather_facts: false\n"
                "  roles:\n"
                "    - role: nix\n")
            env = dict(os.environ,
                       ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", str(FIXTURE_INVENTORY),
                 "--syntax-check", str(playbook)],
                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class NixConfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = parse_ini_lines(
            render_template("nix.conf.j2", NIX_CONF_VARIABLES))

    def test_enables_flakes_and_sandbox(self):
        self.assertEqual(self.settings["experimental-features"],
                         "nix-command flakes")
        self.assertEqual(self.settings["sandbox"], "true")

    def test_allows_the_exec_user_as_an_untrusted_client(self):
        allowed = self.settings["allowed-users"].split()
        self.assertIn(EXEC_USER, allowed)
        self.assertIn("root", allowed)

    def test_trusted_users_is_root_only(self):
        trusted = self.settings["trusted-users"].split()
        self.assertEqual(trusted, ["root"])

    def test_resource_limits_come_from_the_variables(self):
        self.assertEqual(self.settings["max-jobs"], "2")
        self.assertEqual(self.settings["cores"], "4")
        self.assertEqual(self.settings["min-free"], "10737418240")
        self.assertEqual(self.settings["max-free"], "21474836480")


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class KeelEnvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "home"
        cls.home.mkdir()
        cls.local_bin = cls.home / ".local" / "bin"
        cls.rendered = Path(cls.tmp.name) / "keel-env.sh"
        cls.rendered.write_text(render_template("keel-env.sh.j2", {}))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bash(self, script, path=None):
        env = {"HOME": str(self.home),
               "PATH": path if path is not None else "/usr/bin:/bin"}
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script],
            env=env, capture_output=True, text=True, check=True)

    def sourced_path(self, path, times=1):
        source = f'source "{self.rendered}"\n' * times
        script = source + 'printf "%s\\n" "$PATH"'
        return self.run_bash(script, path=path).stdout.strip()

    def test_exports_nix_remote_and_prepends_local_bin(self):
        script = (f'source "{self.rendered}"\n'
                  'printf "%s\\n%s\\n" "$NIX_REMOTE" "$PATH"')
        out = self.run_bash(script).stdout.splitlines()
        self.assertEqual(out[0], "daemon")
        self.assertEqual(out[1], f"{self.local_bin}:/usr/bin:/bin")

    def test_local_bin_already_on_path_but_not_first_moves_to_front(self):
        path = f"/usr/bin:{self.local_bin}:/bin"
        out = self.sourced_path(path).split(":")
        self.assertEqual(out[0], str(self.local_bin))
        self.assertEqual(out.count(str(self.local_bin)), 1)
        self.assertEqual(out[1:], ["/usr/bin", "/bin"])

    def test_local_bin_on_path_twice_collapses_to_one_entry_at_front(self):
        entry = f"{self.home}/.local/bin"
        path = f"{entry}:/usr/bin:{entry}"
        out = self.sourced_path(path).split(":")
        self.assertEqual(out[0], entry)
        self.assertEqual(out.count(entry), 1)
        self.assertEqual(out[1:], ["/usr/bin"])

    def test_sourcing_twice_does_not_duplicate_local_bin(self):
        path = self.sourced_path(f"/usr/bin:{self.local_bin}:/bin", times=2)
        entries = path.split(":")
        self.assertEqual(entries[0], str(self.local_bin))
        self.assertEqual(entries.count(str(self.local_bin)), 1)


class KeelNixBuildLinkTest(unittest.TestCase):
    SCRIPT = ROLE_DIR / "files" / "keel-nix-build-link"

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        tmp = Path(tmp_dir.name)
        self.store_a = tmp / "store-a"
        self.store_b = tmp / "store-b"
        self.store_a.mkdir()
        self.store_b.mkdir()
        self.out_link = tmp / "out-link"
        self.flake_dir = tmp / "flake"
        self.flake_dir.mkdir()
        (self.flake_dir / "flake.nix").write_text("{}")
        self.target_file = tmp / "target"
        self.target_file.write_text(str(self.store_a))
        self.bin_dir = tmp / "bin"
        self.bin_dir.mkdir()
        stub = self.bin_dir / "nix"
        stub.write_text(textwrap.dedent("""\
            #!/bin/bash
            set -euo pipefail
            out_link=""
            while [[ $# -gt 0 ]]; do
              case "$1" in
                --out-link) out_link="$2"; shift 2 ;;
                *) shift ;;
              esac
            done
            if [[ "${STUB_NIX_FAIL:-0}" == "1" ]]; then
              echo "stub nix: build failed" >&2
              exit 1
            fi
            ln -sfn "$(cat "$STUB_TARGET_FILE")" "$out_link"
            """))
        stub.chmod(0o755)

    def run_helper(self, extra_env=None):
        env = {
            "PATH": f"{self.bin_dir}:/usr/bin:/bin",
            "STUB_TARGET_FILE": str(self.target_file),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(self.SCRIPT), str(self.flake_dir), "keel-node-tools",
             str(self.out_link)],
            env=env, capture_output=True, text=True)

    def test_first_run_prints_changed(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "CHANGED")

    def test_rerun_with_same_target_prints_unchanged(self):
        self.run_helper()
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "UNCHANGED")

    def test_target_update_prints_changed(self):
        self.run_helper()
        self.target_file.write_text(str(self.store_b))
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "CHANGED")
        self.assertEqual(os.readlink(self.out_link), str(self.store_b))

    def test_nix_failure_propagates_non_zero(self):
        result = self.run_helper({"STUB_NIX_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


def load_role_yaml(relative_path):
    with open(ROLE_DIR / relative_path) as handle:
        return yaml.safe_load(handle)


def is_systemd_service_task(task):
    return "ansible.builtin.systemd_service" in task


SERVICE_CHECK_MODE_GUARD = (
    "not (ansible_check_mode and keel_nix_pkg is changed)")
HANDLER_CHECK_MODE_GUARD = "not ansible_check_mode"


class CheckModeGuardsTest(unittest.TestCase):
    def test_service_tasks_are_guarded_by_the_package_result(self):
        tasks = load_role_yaml("tasks/main.yaml")
        service_tasks = [t for t in tasks if is_systemd_service_task(t)]
        self.assertTrue(service_tasks, "expected at least one systemd service task")
        for task in service_tasks:
            self.assertEqual(task.get("when"), SERVICE_CHECK_MODE_GUARD,
                             task["name"])

    def test_restart_handler_is_guarded_for_check_mode(self):
        handlers = load_role_yaml("handlers/main.yaml")
        service_handlers = [t for t in handlers if is_systemd_service_task(t)]
        self.assertTrue(service_handlers, "expected a nix-daemon restart handler")
        for handler in service_handlers:
            self.assertEqual(handler.get("when"), HANDLER_CHECK_MODE_GUARD,
                             handler["name"])

    def test_nix_conf_change_notifies_the_restart_handler(self):
        tasks = load_role_yaml("tasks/main.yaml")
        render = next(t for t in tasks
                      if t.get("name") == "Render /etc/nix/nix.conf")
        self.assertIn("Restart nix-daemon", str(render.get("notify", "")))
        handlers = load_role_yaml("handlers/main.yaml")
        handler_names = [h.get("name") for h in handlers]
        self.assertIn("Restart nix-daemon", handler_names)


class DirectoryOwnershipTest(unittest.TestCase):
    """Every directory in the exec user's state chain is managed, and owns its
    own entry, so a parent never survives with root ownership."""

    EXEC_USER = "{{ keel_exec_user }}"
    STATE_CHAIN = [
        "/home/{{ keel_exec_user }}/.local",
        "/home/{{ keel_exec_user }}/.local/state",
        "/home/{{ keel_exec_user }}/.local/state/keel",
        "/home/{{ keel_exec_user }}/.local/state/keel/flake",
    ]

    def directory_tasks(self):
        tasks = load_role_yaml("tasks/main.yaml")
        return [task for task in tasks
                if task.get("ansible.builtin.file", {}).get("state") == "directory"]

    def state_chain_task(self):
        chain_tasks = [task for task in self.directory_tasks()
                       if isinstance(task.get("loop"), list)]
        self.assertEqual(len(chain_tasks), 1,
                         "expected one task looping over the state chain")
        return chain_tasks[0]

    def test_state_chain_creates_parents_before_children(self):
        self.assertEqual(self.state_chain_task()["loop"], self.STATE_CHAIN)

    def test_state_chain_is_owned_by_the_exec_user(self):
        module = self.state_chain_task()["ansible.builtin.file"]
        self.assertEqual(module.get("owner"), self.EXEC_USER)
        self.assertEqual(module.get("group"), self.EXEC_USER)
        self.assertEqual(module.get("mode"), "0755")

    def test_bashrc_d_is_owned_by_the_exec_user(self):
        bashrc_d = "/home/{{ keel_exec_user }}/.bashrc.d"
        tasks = [task["ansible.builtin.file"] for task in self.directory_tasks()
                 if task["ansible.builtin.file"].get("path") == bashrc_d]
        self.assertEqual(len(tasks), 1, "~/.bashrc.d is not managed")
        self.assertEqual(tasks[0].get("owner"), self.EXEC_USER)
        self.assertEqual(tasks[0].get("group"), self.EXEC_USER)


if __name__ == "__main__":
    unittest.main()
