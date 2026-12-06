"""keel-configure: argument handling, role selection, and the ansible call."""

import contextlib
import os
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "keel/lib"


def _load_keel_modules():
    """Load keel's flat-layout modules under their own names.

    Capstan ships a module named "fleet" too, and unittest discovery puts
    both on one sys.modules. Seed keel's modules under the bare names while
    they load (keel's modules import each other by those names), then put
    the previous entries back.
    """
    saved = {}
    loaded = {}
    try:
        for name in ("fleet", "fleet_secrets", "configure"):
            saved[name] = sys.modules.get(name)
            spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            loaded[name] = module
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    return loaded["configure"], loaded["fleet_secrets"]


configure, fleet_secrets = _load_keel_modules()

ROOT_KEY = ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKynvMoNdUKv+6iPMbMm7Bs8W"
            "xC3MoVk8P2XfUJyG5sr keel-example-root")
EXEC_KEY = ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIASPNPn5kCKNgHZOJcnPITkSf"
            "aN5IyCPEPRpxNLbOXau keel-example-execution")

FLEET = f"""\
project_id: 00000000-0000-4000-8000-000000000001
secrets:
  - github-token
ssh_keys:
  root: {ROOT_KEY}
  execution: {EXEC_KEY}
git:
  name: Alex Example
  email: alex@example.com
defaults:
  role: builder
"""

ADOPT_NODE = """\
name: adopt-1
provider: adopt
adopt:
  address: adopt-1.example.ts.net
  user: w3irdrobot
tools: [codex]
"""

AWS_NODE = """\
name: aws-1
provider: aws
os: fedora
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex]
"""

ALWAYS_ROLES = ["base", "nix", "runtime", "git", "agentfiles"]


def write_fleet(root, nodes):
    root.mkdir(parents=True, exist_ok=True)
    (root / "fleet.yaml").write_text(FLEET, encoding="utf-8")
    nodes_dir = root / "nodes"
    nodes_dir.mkdir(exist_ok=True)
    for name, text in nodes.items():
        (nodes_dir / name).write_text(text, encoding="utf-8")


def make_role_tree(root, names):
    for name in names:
        tasks = root / name / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "main.yml").write_text("---\n", encoding="utf-8")


class SelectRolesTest(unittest.TestCase):
    def test_always_roles_come_first_and_agentfiles_last(self):
        selected = configure.select_roles(["paseo", "codex"])
        self.assertEqual(selected[:4], ["base", "nix", "runtime", "git"])
        self.assertEqual(selected[-1], "agentfiles")
        self.assertEqual(selected[4:-1], ["codex", "paseo"])

    def test_no_tools_selects_only_the_always_roles(self):
        self.assertEqual(configure.select_roles([]), ALWAYS_ROLES)


def run_configure(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = configure.configure(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.fleet = self.tmpdir / "fleet"
        write_fleet(self.fleet, {"adopt-1.yaml": ADOPT_NODE,
                                 "aws-1.yaml": AWS_NODE})
        self.roles = self.tmpdir / "roles"
        make_role_tree(self.roles, ALWAYS_ROLES + ["codex"])

    def patch_roles_dir(self):
        return mock.patch.object(configure, "ROLES_DIR", self.roles)

    def fake_ansible_run(self):
        """Stub unlock and ansible-playbook; capture what they receive."""
        captured = {}

        def fake_unlock(_fleet_dir):
            return {"github-token": "secret-value-that-must-not-leak"}

        def fake_run(command, **kwargs):
            captured["argv"] = list(command)
            captured["env"] = kwargs.get("env", {})
            vars_path = command[command.index("-e") + 1].removeprefix("@")
            inventory_path = command[command.index("-i") + 1]
            with open(vars_path, encoding="utf-8") as handle:
                captured["vars"] = json.load(handle)
            with open(inventory_path, encoding="utf-8") as handle:
                captured["inventory"] = json.load(handle)
            captured["vars_path"] = vars_path
            captured["inventory_path"] = inventory_path
            return mock.Mock(returncode=0)

        patchers = [
            mock.patch.object(configure.fleet_secrets, "unlock", fake_unlock),
            mock.patch.object(configure.fleet_secrets, "find_tool",
                              lambda name: "/bin/true"),
            mock.patch.object(configure.subprocess, "run", fake_run),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        return captured

    def test_a_node_selecting_a_role_with_no_directory_stops_before_ansible(self):
        # Point ROLES_DIR at an empty tree: every role is missing.
        empty = self.tmpdir / "empty-roles"
        empty.mkdir()
        with mock.patch.object(configure, "ROLES_DIR", empty):
            with mock.patch.object(configure.subprocess, "run") as run:
                code, _, stderr = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 1)
        self.assertIn("codex", stderr)
        self.assertIn("nix", stderr)
        run.assert_not_called()

    def test_missing_role_is_reported_by_name(self):
        # nix has no tasks/main.yml in this tree.
        (self.roles / "nix" / "tasks" / "main.yml").unlink()
        with self.patch_roles_dir():
            with mock.patch.object(configure.subprocess, "run") as run:
                code, _, stderr = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 1)
        self.assertIn("'nix'", stderr)
        run.assert_not_called()

    def test_role_flag_rejects_a_role_the_node_does_not_select(self):
        with self.patch_roles_dir():
            code, _, stderr = run_configure(
                [str(self.fleet), "adopt-1", "--role", "maple"])
        self.assertEqual(code, 2)
        self.assertIn("maple", stderr)

    def test_role_flag_limits_the_run(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure(
                [str(self.fleet), "adopt-1", "--role", "base"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["vars"]["keel_roles"], ["base"])

    def test_data_device_must_be_absolute(self):
        code, _, stderr = run_configure(
            [str(self.fleet), "adopt-1", "--data-device", "sdb"])
        self.assertEqual(code, 2)
        self.assertIn("--data-device", stderr)

    def test_created_nodes_are_refused_for_now(self):
        with self.patch_roles_dir():
            code, _, stderr = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("ticket 014", stderr)

    def test_secrets_reach_the_environment_but_never_argv(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 0)
        self.assertNotIn("secret-value-that-must-not-leak",
                         " ".join(captured["argv"]))
        self.assertEqual(captured["env"]["KEEL_SECRET_GITHUB_TOKEN"],
                         "secret-value-that-must-not-leak")
        self.assertFalse(Path(captured["vars_path"]).exists(),
                         "vars file must be removed after the run")
        self.assertFalse(Path(captured["inventory_path"]).exists(),
                         "inventory must be removed after the run")

    def test_verbosity_settings_are_stripped_from_the_ansible_environment(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            with mock.patch.dict(os.environ, {
                    "ANSIBLE_VERBOSITY": "6",
                    "ANSIBLE_DEBUG": "1"}):
                code, _, _ = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 0)
        self.assertNotIn("ANSIBLE_VERBOSITY", captured["env"])
        self.assertNotIn("ANSIBLE_DEBUG", captured["env"])

    def test_inventory_uses_the_adopt_address_and_user(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure(
                [str(self.fleet), "adopt-1", "--data-device", "/dev/sdb"])
        self.assertEqual(code, 0)
        host = captured["inventory"]["all"]["hosts"]["adopt-1"]
        self.assertEqual(host["ansible_host"], "adopt-1.example.ts.net")
        self.assertEqual(host["ansible_user"], "w3irdrobot")
        self.assertEqual(captured["vars"]["keel_data_device"], "/dev/sdb")
        self.assertEqual(captured["vars"]["keel_execution_user"], "w3irdrobot")
        self.assertEqual(captured["vars"]["keel_git_name"], "Alex Example")
        self.assertEqual(captured["vars"]["keel_git_email"], "alex@example.com")
        self.assertTrue(captured["vars"]["keel_git_token_configured"])

    def test_node_git_override_and_absent_github_token_reach_ansible(self):
        fleet_without_gh = FLEET.replace("  - github-token\n", "  - other-secret\n")
        (self.fleet / "fleet.yaml").write_text(fleet_without_gh, encoding="utf-8")
        override_node = ADOPT_NODE + "git:\n  email: adopt@example.com\n"
        (self.fleet / "nodes" / "adopt-1.yaml").write_text(
            override_node, encoding="utf-8")
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure(
                [str(self.fleet), "adopt-1", "--role", "git"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["vars"]["keel_git_name"], "Alex Example")
        self.assertEqual(captured["vars"]["keel_git_email"], "adopt@example.com")
        self.assertFalse(captured["vars"]["keel_git_token_configured"])

    def test_unlock_failure_stops_before_ansible(self):
        def fail_unlock(_fleet_dir):
            raise fleet_secrets.NotOnboarded(
                "this machine isn't onboarded for fleet; run keel-onboard")

        with self.patch_roles_dir():
            with mock.patch.object(configure.fleet_secrets, "unlock",
                                   fail_unlock):
                with mock.patch.object(configure.subprocess, "run") as run:
                    code, _, stderr = run_configure([str(self.fleet),
                                                     "adopt-1"])
        self.assertEqual(code, 1)
        self.assertIn("keel-onboard", stderr)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
