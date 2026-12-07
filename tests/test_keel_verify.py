"""keel-verify: role contract, report formatting, CLI checks, and playbook runs."""

import contextlib
import getpass
import grp
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "keel/lib"
REAL_ROLES = ROOT / "keel/ansible/roles"
TOFU_OUTPUT = ROOT / "tests/fixtures/keel-tofu-output.json"


def _load_keel_modules():
    """Load keel's flat-layout modules without colliding with capstan's fleet."""
    saved = {}
    loaded = {}
    try:
        for name in ("fleet", "fleet_secrets", "create", "configure", "verify"):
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
    return loaded["configure"], loaded["verify"]


configure, verify = _load_keel_modules()

ROOT_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKynvMoNdUKv+6iPMbMm7Bs8W"
    "xC3MoVk8P2XfUJyG5sr keel-example-root"
)
EXEC_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIASPNPn5kCKNgHZOJcnPITkSf"
    "aN5IyCPEPRpxNLbOXau keel-example-execution"
)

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
  user: root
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
SAMPLE_CONTEXT = {
    "node": "builder-1",
    "host": "builder-1.example.ts.net",
    "user": "root",
    "execution_user": "w3irdrobot",
}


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


def write_fleet(root, nodes):
    root.mkdir(parents=True, exist_ok=True)
    (root / "fleet.yaml").write_text(FLEET, encoding="utf-8")
    nodes_dir = root / "nodes"
    nodes_dir.mkdir(exist_ok=True)
    for name, text in nodes.items():
        (nodes_dir / name).write_text(text, encoding="utf-8")


def write_role(root, name, verify_tasks="---\n", keel_yml=None):
    tasks_dir = root / name / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "verify.yml").write_text(verify_tasks, encoding="utf-8")
    if keel_yml is not None:
        (root / name / "keel.yml").write_text(keel_yml, encoding="utf-8")


def run_verify(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = verify.verify(argv)
    return code, stdout.getvalue(), stderr.getvalue()


def make_ansible_json(node, *, manual_checks=None, changed=0, unreachable=0):
    summary = {
        "failures": {},
        "manual_checks": manual_checks or {},
        "reboot_pending": False,
        "reboot_reason": "",
    }
    host_entry = {"keel_verify_summary": summary}
    if unreachable:
        host_entry = {"unreachable": True, "msg": "ssh connection refused"}
    return json.dumps({
        "plays": [{
            "tasks": [{
                "task": {"name": verify.SUMMARY_TASK_NAME},
                "hosts": {node: host_entry},
            }],
        }],
        "stats": {
            node: {
                "changed": changed,
                "failures": 0,
                "ignored": 0,
                "ok": 4,
                "rescued": 0,
                "skipped": 0,
                "unreachable": unreachable,
            },
        },
    })


class ManualStepsContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.roles = Path(self.tmp.name) / "roles"
        self.roles.mkdir()

    def test_missing_keel_yml_returns_no_manual_steps(self):
        write_role(self.roles, "nix")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            steps = verify.load_role_manual_steps("nix", context=SAMPLE_CONTEXT)
        self.assertEqual(steps, [])

    def test_valid_keel_yml_expands_placeholders(self):
        write_role(self.roles, "git", keel_yml="""\
manual_steps:
  - name: signing-key
    description: Add {node}'s signing key to GitHub
    page: https://github.com/settings/ssh/new
  - name: gh-login
    description: Log {node} into GitHub CLI
    command: ssh {execution_user}@{host} gh auth login
    check: gh auth status
""")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            steps = verify.load_role_manual_steps("git", context=SAMPLE_CONTEXT)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0].description,
                         "Add builder-1's signing key to GitHub")
        self.assertEqual(steps[0].page, "https://github.com/settings/ssh/new")
        self.assertIsNone(steps[0].command)
        self.assertIsNone(steps[0].check)
        self.assertEqual(steps[1].command,
                         "ssh w3irdrobot@builder-1.example.ts.net gh auth login")
        self.assertEqual(steps[1].check, "gh auth status")

    def test_real_base_keel_yml_loads_tailscale_login_step(self):
        steps = verify.load_role_manual_steps("base", context=SAMPLE_CONTEXT)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0].name, "tailscale-login")
        self.assertIn("builder-1", steps[0].description)
        self.assertIn("builder-1.example.ts.net", steps[0].command)
        self.assertIn("tailscale up", steps[0].command)
        self.assertIsNotNone(steps[0].check)

    def test_real_maple_keel_yml_lists_pairing(self):
        steps = verify.load_role_manual_steps("maple", context=SAMPLE_CONTEXT)
        self.assertEqual([step.name for step in steps], ["pair"])
        self.assertIn("w3irdrobot@builder-1.example.ts.net", steps[0].command)
        self.assertIn("maple-agent remote begin-pairing", steps[0].command)
        self.assertEqual(
            steps[0].check,
            "sudo -H -u w3irdrobot -- /usr/local/libexec/keel/maple-paired")

    def test_real_paseo_keel_yml_prints_host_add_for_this_node(self):
        steps = verify.load_role_manual_steps("paseo", context=SAMPLE_CONTEXT)
        self.assertEqual([step.name for step in steps], ["host-add"])
        self.assertEqual(
            steps[0].command,
            "paseo host add ssh://w3irdrobot@builder-1.example.ts.net "
            "--label builder-1")
        self.assertIsNone(steps[0].check)

    def test_unknown_top_level_key_is_rejected(self):
        write_role(self.roles, "base", keel_yml="extra: true\n")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            with self.assertRaisesRegex(verify.VerifyError, "unknown key"):
                verify.load_role_manual_steps("base", context=SAMPLE_CONTEXT)

    def test_step_without_command_or_page_is_rejected(self):
        write_role(self.roles, "base", keel_yml="""\
manual_steps:
  - name: missing-action
    description: Do something on {node}
""")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            with self.assertRaisesRegex(verify.VerifyError, "command.*page"):
                verify.load_role_manual_steps("base", context=SAMPLE_CONTEXT)

    def test_duplicate_step_names_are_rejected(self):
        write_role(self.roles, "base", keel_yml="""\
manual_steps:
  - name: login
    description: First login on {node}
    command: login-a
  - name: login
    description: Second login on {node}
    command: login-b
""")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            with self.assertRaisesRegex(verify.VerifyError, "duplicate"):
                verify.load_role_manual_steps("base", context=SAMPLE_CONTEXT)

    def test_unknown_placeholder_is_rejected(self):
        write_role(self.roles, "base", keel_yml="""\
manual_steps:
  - name: login
    description: Log in on {unknown_field}
    command: tailscale up
""")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            with self.assertRaisesRegex(verify.VerifyError, "placeholder"):
                verify.load_role_manual_steps("base", context=SAMPLE_CONTEXT)

    def test_unless_secret_hides_step_only_when_secret_is_configured(self):
        write_role(self.roles, "git", keel_yml="""\
manual_steps:
  - name: github-signing-key
    description: Add {node}'s signing key to GitHub
    page: https://github.com/settings/ssh/new
  - name: gh-login
    description: Log {execution_user} on {node} into GitHub CLI
    command: ssh {execution_user}@{host} gh auth login
    check: sudo -H -u {execution_user} -- gh auth status
    unless_secret: github-token
""")
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            without_token = verify.load_role_manual_steps(
                "git", context=SAMPLE_CONTEXT, secrets=[])
            with_token = verify.load_role_manual_steps(
                "git", context=SAMPLE_CONTEXT, secrets=["github-token"])
        self.assertEqual([s.name for s in without_token],
                         ["github-signing-key", "gh-login"])
        self.assertEqual([s.name for s in with_token],
                         ["github-signing-key"])


class ReportFormattingTest(unittest.TestCase):
    def test_verified_role_with_done_manual_step_and_no_reboot(self):
        step = verify.ManualStep(
            role="base",
            name="tailscale-login",
            description="Join builder-1 to the tailnet",
            command="ssh root@builder-1.example.ts.net tailscale up",
            page=None,
            check="tailscale status --peers=false",
        )
        report = verify.VerifyReport(
            node="builder-1",
            roles=[verify.RoleResult("base", "verified", None, [])],
            manual_steps=[verify.ManualStepResult(step, done=True)],
            reboot_pending=False,
            reboot_reason="",
            changed_tasks=0,
        )
        rendered = verify.format_report(report)
        self.assertTrue(verify.report_passed(report))
        self.assertIn("Node: builder-1", rendered)
        self.assertIn("base: verified", rendered)
        self.assertIn("Reboot: none", rendered)
        self.assertIn("Manual steps for builder-1:", rendered)
        self.assertIn(
            "[x] base / tailscale-login: Join builder-1 to the tailnet (done)",
            rendered,
        )
        self.assertNotIn("command:", rendered)

    def test_awaiting_manual_steps_print_node_command_and_page(self):
        ts_step = verify.ManualStep(
            role="base",
            name="tailscale-login",
            description="Join builder-1 to the tailnet",
            command="ssh root@builder-1.example.ts.net tailscale up",
            page=None,
            check="tailscale status --peers=false",
        )
        key_step = verify.ManualStep(
            role="git",
            name="github-signing-key",
            description="Add builder-1's signing key to GitHub",
            command=None,
            page="https://github.com/settings/ssh/new",
            check=None,
        )
        report = verify.VerifyReport(
            node="builder-1",
            roles=[
                verify.RoleResult("base", "awaiting", None, ["tailscale-login"]),
                verify.RoleResult("git", "awaiting", None, ["github-signing-key"]),
            ],
            manual_steps=[
                verify.ManualStepResult(ts_step, done=False),
                verify.ManualStepResult(key_step, done=False),
            ],
            reboot_pending=False,
            reboot_reason="",
            changed_tasks=0,
        )
        rendered = verify.format_report(report)
        self.assertTrue(verify.report_passed(report))
        self.assertIn("base: awaiting tailscale-login", rendered)
        self.assertIn("git: awaiting github-signing-key", rendered)
        self.assertIn("Manual steps for builder-1:", rendered)
        self.assertIn("[ ] base / tailscale-login: Join builder-1 to the tailnet",
                      rendered)
        self.assertIn("command: ssh root@builder-1.example.ts.net tailscale up",
                      rendered)
        self.assertIn("page: https://github.com/settings/ssh/new", rendered)

    def test_awaiting_manual_step_prints_detail_lines(self):
        key_step = verify.ManualStep(
            role="git",
            name="github-signing-key",
            description="Add builder-1's signing key to GitHub",
            command=None,
            page="https://github.com/settings/ssh/new",
            check=None,
        )
        report = verify.VerifyReport(
            node="builder-1",
            roles=[verify.RoleResult("git", "awaiting", None,
                                     ["github-signing-key"])],
            manual_steps=[verify.ManualStepResult(
                key_step, done=False, detail=EXEC_KEY)],
            reboot_pending=False,
            reboot_reason="",
            changed_tasks=0,
        )
        rendered = verify.format_report(report)
        self.assertIn("page: https://github.com/settings/ssh/new", rendered)
        self.assertIn(f"      {EXEC_KEY}", rendered)

    def test_failed_role_and_pending_reboot_format_clearly(self):
        report = verify.VerifyReport(
            node="builder-1",
            roles=[
                verify.RoleResult(
                    "base",
                    "failed",
                    "Assert the automatic-updates timer is enabled: "
                    "automatic updates timer dnf5-automatic.timer is not enabled",
                    [],
                ),
                verify.RoleResult("nix", "verified", None, []),
            ],
            manual_steps=[],
            reboot_pending=True,
            reboot_reason="Core libraries updated:\n  * kernel-core\n",
            changed_tasks=0,
        )
        rendered = verify.format_report(report)
        self.assertFalse(verify.report_passed(report))
        self.assertIn(
            "base: failed — Assert the automatic-updates timer is enabled: "
            "automatic updates timer dnf5-automatic.timer is not enabled",
            rendered,
        )
        self.assertIn("nix: verified", rendered)
        self.assertIn("Reboot: pending", rendered)
        self.assertIn("* kernel-core", rendered)

    def test_changed_tasks_fails_the_report(self):
        report = verify.VerifyReport(
            node="builder-1",
            roles=[verify.RoleResult("base", "verified", None, [])],
            manual_steps=[],
            reboot_pending=False,
            reboot_reason="",
            changed_tasks=1,
        )
        self.assertFalse(verify.report_passed(report))


class VerifyCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.fleet = self.tmpdir / "fleet"
        write_fleet(self.fleet, {"adopt-1.yaml": ADOPT_NODE,
                                 "aws-1.yaml": AWS_NODE})
        self.roles = self.tmpdir / "roles"
        for name in ALWAYS_ROLES + ["codex"]:
            write_role(self.roles, name)
        write_role(
            self.roles,
            "base",
            keel_yml=(REAL_ROLES / "base/keel.yml").read_text(encoding="utf-8"),
        )

    def patch_roles_dir(self):
        return mock.patch.object(verify, "ROLES_DIR", self.roles)

    def stub_ansible(self, stdout, returncode=0, stderr="", *, allow_unlock=False):
        captured = {}

        def fake_run(command, **kwargs):
            captured["argv"] = list(command)
            captured["env"] = kwargs.get("env", {})
            vars_path = command[command.index("-e") + 1].removeprefix("@")
            inventory_path = command[command.index("-i") + 1]
            with open(vars_path, encoding="utf-8") as handle:
                captured["vars"] = json.load(handle)
            with open(inventory_path, encoding="utf-8") as handle:
                captured["inventory"] = json.load(handle)
            return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)

        patchers = [
            mock.patch.object(verify.fleet_secrets, "find_tool",
                              lambda _name: "/bin/true"),
            mock.patch.object(verify.subprocess, "run", fake_run),
        ]
        if not allow_unlock:
            patchers.append(mock.patch.object(
                verify.fleet_secrets, "unlock",
                side_effect=AssertionError("verify must not unlock secrets")))
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        return captured

    def test_missing_verify_tasks_stops_before_ansible(self):
        (self.roles / "nix" / "tasks" / "verify.yml").unlink()
        with self.patch_roles_dir():
            with mock.patch.object(verify.subprocess, "run") as run:
                code, _, stderr = run_verify([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 1)
        self.assertIn("'nix'", stderr)
        run.assert_not_called()

    def test_role_flag_rejects_unselected_role(self):
        with self.patch_roles_dir():
            code, _, stderr = run_verify(
                [str(self.fleet), "adopt-1", "--role", "maple"])
        self.assertEqual(code, 2)
        self.assertIn("maple", stderr)

    def test_data_device_must_be_absolute(self):
        code, _, stderr = run_verify(
            [str(self.fleet), "adopt-1", "--data-device", "sdb"])
        self.assertEqual(code, 2)
        self.assertIn("--data-device", stderr)

    def test_a_created_node_off_the_tailnet_is_refused_with_guidance(self):
        with self.patch_roles_dir():
            with mock.patch.object(verify.configure, "tailnet_address",
                                   lambda _name: None):
                code, _, stderr = run_verify([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("not on this tailnet", stderr)
        self.assertIn("keel-configure", stderr)

    def test_a_created_node_on_the_tailnet_connects_there(self):
        with self.patch_roles_dir():
            with mock.patch.object(verify.configure, "tailnet_address",
                                   lambda _name: "100.64.0.5"):
                captured = self.stub_ansible(make_ansible_json("aws-1"))
                code, _, _ = run_verify(
                    [str(self.fleet), "aws-1", "--role", "git"])
        self.assertEqual(code, 0)
        host = captured["inventory"]["all"]["hosts"]["aws-1"]
        self.assertEqual(host["ansible_host"], "100.64.0.5")
        self.assertEqual(host["ansible_user"], "root")

    def test_base_verification_reads_the_created_nodes_data_volume(self):
        entry = configure.create._output_values(
            json.loads(TOFU_OUTPUT.read_text(encoding="utf-8"))
        )["aws_nodes"]["builder-1"]
        outputs = {"aws_nodes": {"aws-1": entry}}
        args = [str(self.fleet), "aws-1", "--role", "base"]
        verified = self.stub_ansible(make_ansible_json("aws-1"))

        # stub_ansible refuses secret unlocks and configure and verify share
        # one fleet_secrets module, so this patch is what lets the run read
        # the encrypted state.
        with (
            self.patch_roles_dir(),
            mock.patch.object(
                configure.fleet_secrets, "unlock",
                return_value={"state-passphrase": "test-passphrase"}),
            mock.patch.object(
                configure.create, "root_outputs", return_value=outputs),
            mock.patch.object(
                configure, "tailnet_address", return_value="100.64.0.5"),
            mock.patch.object(
                configure, "_run_playbook", return_value=0) as apply,
            mock.patch.object(configure, "_close_bootstrap", return_value=0),
        ):
            self.assertEqual(configure.configure(args), 0)
            code, _, stderr = run_verify(args)

        self.assertEqual(code, 0, stderr)
        # _run_playbook(ansible_playbook, inventory, extra_vars, secret_env)
        configured_vars = apply.call_args.args[2]
        self.assertEqual(verified["vars"]["keel_data_volume_id"],
                         entry["data_volume_id"])
        self.assertEqual(verified["vars"]["keel_data_device"],
                         configured_vars["keel_data_device"])
        self.assertEqual(verified["vars"]["keel_data_volume_id"],
                         configured_vars["keel_data_volume_id"])

    def test_created_node_reads_its_volume_with_only_the_state_passphrase(self):
        fleet_config = FLEET.replace(
            "  - github-token\n", "  - state-passphrase\n  - proxmox-api-token\n")
        (self.fleet / "fleet.yaml").write_text(fleet_config, encoding="utf-8")
        passphrase = "state-test-canary"
        bws_output = json.dumps([{"key": "state-passphrase", "value": passphrase}])
        outputs = verify.create._output_values(
            json.loads(TOFU_OUTPUT.read_text(encoding="utf-8")))
        entry = outputs["aws_nodes"]["builder-1"]
        outputs = {"aws_nodes": {"aws-1": entry}}
        captured = self.stub_ansible(make_ansible_json("aws-1"), allow_unlock=True)

        with (
            self.patch_roles_dir(),
            mock.patch.object(verify.configure, "tailnet_address", return_value="100.64.0.5"),
            mock.patch.object(verify.fleet_secrets, "_require_token"),
            mock.patch.object(verify.fleet_secrets, "decrypt_token", return_value="test-token"),
            mock.patch.object(verify.fleet_secrets, "_run", return_value=bws_output),
            mock.patch.object(verify.create, "root_outputs", return_value=outputs) as read_state,
        ):
            code, _, stderr = run_verify([str(self.fleet), "aws-1", "--role", "base"])

        self.assertEqual(code, 0, stderr)
        read_state.assert_called_once_with(self.fleet, passphrase)
        self.assertEqual(captured["vars"]["keel_data_volume_id"], entry["data_volume_id"])
        self.assertNotIn(passphrase, json.dumps(captured))

    def test_verify_does_not_unlock_secrets_and_sets_json_callback(self):
        stdout = make_ansible_json(
            "adopt-1",
            manual_checks={"base/tailscale-login": False},
        )
        with self.patch_roles_dir():
            captured = self.stub_ansible(stdout)
            with mock.patch.dict(os.environ, {
                    "ANSIBLE_VERBOSITY": "4",
                    "ANSIBLE_DEBUG": "1",
                    "ANSIBLE_LOG_PATH": "/operator/ansible.log",
                    "ANSIBLE_LOG_VERBOSITY": "4"}):
                code, out, _ = run_verify(
                    [str(self.fleet), "adopt-1", "--role", "base"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["env"]["ANSIBLE_STDOUT_CALLBACK"],
                         "ansible.posix.json")
        self.assertNotIn("ANSIBLE_VERBOSITY", captured["env"])
        self.assertNotIn("ANSIBLE_DEBUG", captured["env"])
        self.assertNotIn("ANSIBLE_LOG_PATH", captured["env"])
        self.assertNotIn("ANSIBLE_LOG_VERBOSITY", captured["env"])
        self.assertEqual(captured["vars"]["keel_roles"], ["base"])
        self.assertEqual(captured["vars"]["keel_tools"], ["codex"])
        self.assertEqual(captured["vars"]["keel_execution_user"], "w3irdrobot")
        self.assertEqual(captured["vars"]["keel_git_name"], "Alex Example")
        self.assertEqual(captured["vars"]["keel_git_email"], "alex@example.com")
        self.assertTrue(captured["vars"]["keel_git_token_configured"])
        self.assertIn("base: awaiting tailscale-login", out)

    def test_changed_tasks_exits_nonzero_with_error(self):
        stdout = make_ansible_json(
            "adopt-1",
            manual_checks={"base/tailscale-login": True},
            changed=2,
        )
        with self.patch_roles_dir():
            self.stub_ansible(stdout)
            code, _, stderr = run_verify(
                [str(self.fleet), "adopt-1", "--role", "base"])
        self.assertEqual(code, 1)
        self.assertIn("changed 2 task(s)", stderr)

    def test_unreachable_host_exits_nonzero_with_reason(self):
        stdout = make_ansible_json("adopt-1", unreachable=1)
        with self.patch_roles_dir():
            self.stub_ansible(stdout, returncode=4)
            code, _, stderr = run_verify(
                [str(self.fleet), "adopt-1", "--role", "base"])
        self.assertEqual(code, 1)
        self.assertIn("could not reach adopt-1", stderr)
        self.assertIn("ssh connection refused", stderr)


_ANSIBLE_PLAYBOOK = find_ansible_playbook()
if not _ANSIBLE_PLAYBOOK and os.environ.get("CI"):
    raise RuntimeError(
        "ansible-playbook not available; the check job builds keel-tools, "
        "which include it")


@unittest.skipUnless(_ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class RealAnsibleVerifyTest(unittest.TestCase):
    """Push real playbook output through parse_ansible_output."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.roles = self.tmpdir / "roles"
        self.roles.mkdir()

    def run_real_verify(self, selected_roles):
        context = {
            "node": "localhost",
            "host": "localhost",
            "user": getpass.getuser(),
            "execution_user": getpass.getuser(),
        }
        with mock.patch.object(verify, "ROLES_DIR", self.roles):
            manual_steps = []
            for role in selected_roles:
                manual_steps.extend(
                    verify.load_role_manual_steps(role, context=context))

        manual_checks = [
            {"role": step.role, "step": step.name, "command": step.check}
            for step in manual_steps
            if step.check is not None
        ]
        stdout = self.run_verify_playbook(selected_roles, manual_checks)
        return verify.parse_ansible_output(
            stdout, "localhost", selected_roles, manual_steps)

    def run_verify_playbook(self, selected_roles, manual_checks):
        extra_vars = {
            "keel_node_name": "localhost",
            "keel_roles": selected_roles,
            "keel_manual_checks": manual_checks,
            # The playbook gates on the distribution; stand in for a Fedora
            # node, which is all keel supports.
            "ansible_distribution": "Fedora",
        }
        inventory = {"all": {"hosts": {"localhost": {
            "ansible_connection": "local",
            "ansible_become": False,
        }}}}
        with mock.patch.dict(os.environ, {"ANSIBLE_ROLES_PATH": str(self.roles)}):
            rc, stdout, stderr = verify._run_verify_playbook(
                _ANSIBLE_PLAYBOOK, inventory, extra_vars)
        self.assertEqual(rc, 0, stdout + stderr)
        return stdout

    def run_manual_check(self, sentinel):
        write_role(self.roles, "alpha", verify_tasks="""\
- name: Check alpha passes
  ansible.builtin.assert:
    that: true
""")
        check = self.tmpdir / "manual-check"
        check.write_text(f"#!/bin/sh\nprintf '%s\\n' '{sentinel}'\n"
                         f"printf '%s\\n' '{sentinel}' >&2\n", encoding="utf-8")
        check.chmod(0o700)
        stdout = self.run_verify_playbook(
            ["alpha"], [{"role": "alpha", "step": "login", "command": str(check)}])
        self.assertIn('"alpha/login": true', stdout)
        return stdout

    def test_manual_check_output_stays_out_of_json_and_ansible_log(self):
        sentinel = "PRIVATE-MANUAL-CHECK-OUTPUT"
        log = self.tmpdir / "ansible.log"
        cfg = self.tmpdir / "ansible.cfg"
        cfg.write_text(f"[defaults]\nlog_path = {log}\nlog_verbosity = 4\n",
                       encoding="utf-8")
        with mock.patch.object(configure, "ANSIBLE_CFG", cfg):
            stdout = self.run_manual_check(sentinel)
        self.assertNotIn(sentinel, stdout)
        self.assertNotIn(sentinel, log.read_text(encoding="utf-8"))

    def test_operator_log_path_does_not_receive_manual_check_output(self):
        sentinel = "PRIVATE-MANUAL-CHECK-OUTPUT"
        log = self.tmpdir / "operator.log"
        with mock.patch.dict(os.environ, {
                "ANSIBLE_LOG_PATH": str(log), "ANSIBLE_LOG_VERBOSITY": "4"}):
            stdout = self.run_manual_check(sentinel)
        self.assertNotIn(sentinel, stdout)
        self.assertFalse(log.exists())

    def test_passing_role_with_done_and_pending_manual_steps(self):
        write_role(self.roles, "alpha", verify_tasks="""\
---
- name: Check alpha passes
  ansible.builtin.assert:
    that:
      - true
""", keel_yml="""\
manual_steps:
  - name: already-done
    description: Step done on {node}
    command: echo done
    check: /bin/true
""")
        write_role(self.roles, "beta", verify_tasks="""\
---
- name: Check beta passes
  ansible.builtin.assert:
    that:
      - true
""", keel_yml="""\
manual_steps:
  - name: needs-login
    description: Log {node} in
    command: login-cmd {node}
    check: /bin/false
""")
        report = self.run_real_verify(["alpha", "beta"])
        self.assertTrue(verify.report_passed(report))
        self.assertEqual(report.changed_tasks, 0)
        self.assertEqual([(r.role, r.status, r.awaiting) for r in report.roles], [
            ("alpha", "verified", []),
            ("beta", "awaiting", ["needs-login"]),
        ])
        rendered = verify.format_report(report)
        self.assertIn("[x] alpha / already-done: Step done on localhost (done)",
                      rendered)
        self.assertIn("[ ] beta / needs-login: Log localhost in", rendered)
        self.assertIn("command: login-cmd localhost", rendered)

    def test_failing_role_names_check_without_skipping_later_roles(self):
        write_role(self.roles, "broken", verify_tasks="""\
---
- name: Record reboot status before failing
  ansible.builtin.set_fact:
    keel_reboot_pending: true
    keel_reboot_reason: "kernel updated"

- name: Assert update timer is enabled
  ansible.builtin.assert:
    that:
      - false
    fail_msg: "dnf5-automatic.timer is not enabled"
""")
        write_role(self.roles, "healthy", verify_tasks="""\
---
- name: Check healthy passes
  ansible.builtin.assert:
    that:
      - true
""")
        report = self.run_real_verify(["broken", "healthy"])
        self.assertFalse(verify.report_passed(report))
        self.assertEqual(report.changed_tasks, 0)
        self.assertTrue(report.reboot_pending)
        self.assertEqual(report.reboot_reason, "kernel updated")
        self.assertEqual(report.roles[0].status, "failed")
        self.assertIn("Assert update timer is enabled", report.roles[0].failure)
        self.assertIn("dnf5-automatic.timer is not enabled",
                      report.roles[0].failure)
        self.assertEqual(report.roles[1].status, "verified")

    def test_looped_assertion_failure_reports_failed_item_message(self):
        write_role(self.roles, "loopfail", verify_tasks="""\
---
- name: Assert items are valid
  ansible.builtin.assert:
    that:
      - item != 'bad'
    fail_msg: "item {{ item }} failed verification"
  loop:
    - ok
    - bad
""")
        report = self.run_real_verify(["loopfail"])
        self.assertFalse(verify.report_passed(report))
        self.assertEqual(report.roles[0].status, "failed")
        self.assertIn("item bad failed verification", report.roles[0].failure)

    def test_mutating_verify_task_is_caught_via_changed_count(self):
        write_role(self.roles, "mutator", verify_tasks="""\
---
- name: Accidentally report a change
  ansible.builtin.command:
    argv:
      - /bin/true
  changed_when: true
""")
        report = self.run_real_verify(["mutator"])
        self.assertEqual(report.changed_tasks, 1)
        self.assertFalse(verify.report_passed(report))

    def test_manual_details_from_role_verify_appear_in_report(self):
        write_role(self.roles, "keygen", verify_tasks="""\
---
- name: Record generated public key for manual step
  ansible.builtin.set_fact:
    keel_manual_details: >-
      {{ keel_manual_details | default({}) | combine({
           'keygen/add-key': 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITEST key@node'
         }) }}
""", keel_yml="""\
manual_steps:
  - name: add-key
    description: Add {node}'s public key
    page: https://github.com/settings/ssh/new
""")
        report = self.run_real_verify(["keygen"])
        self.assertTrue(verify.report_passed(report))
        self.assertEqual(report.changed_tasks, 0)
        rendered = verify.format_report(report)
        self.assertIn("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITEST key@node",
                      rendered)


@unittest.skipUnless(_ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class BaseDiskVerifyTest(unittest.TestCase):
    """Exercise base/tasks/verify_disk.yml through real ansible-playbook."""

    UUID = "11111111-2222-4333-8444-555555555555"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.device = self.tmpdir / "fake-disk"
        self.device.write_bytes(b"")
        self.top_mount = self.tmpdir / "srv-agent-data"
        self.top_mount.mkdir()
        self.home = self.tmpdir / "home"
        self.home.mkdir()
        self.projects_mount = self.tmpdir / "projects"
        self.projects_mount.mkdir()
        self.projects_home = self.home / "projects"
        self.nix_mount = self.tmpdir / "nix"
        self.nix_mount.mkdir()
        self.fstab = self.tmpdir / "fstab"
        entries = [
            (self.top_mount, "defaults,subvolid=5,nofail"),
            (self.projects_mount, "defaults,subvol=@projects,nofail"),
            (self.nix_mount, "defaults,subvol=@nix,nofail"),
        ]
        self.fstab.write_text(
            "".join(f"UUID={self.UUID} {path} btrfs {options} 0 0\n"
                    for path, options in entries),
            encoding="utf-8")
        self.stub_bin = self.tmpdir / "bin"
        self.stub_bin.mkdir()
        self.user = getpass.getuser()
        self.group = grp.getgrgid(os.getgid()).gr_name

    def write_stub(self, name, body):
        path = self.stub_bin / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def install_healthy_stubs(self, *, missing_subvol=None):
        self.write_stub("blkid", f"""\
if [ "$2" = "TYPE" ]; then echo "btrfs"; exit 0; fi
if [ "$2" = "UUID" ]; then echo "{self.UUID}"; exit 0; fi
exit 1
""")
        subvol_lines = []
        if missing_subvol != "@projects":
            subvol_lines.append("echo 'ID 256 gen 1 top level 5 path @projects'")
        if missing_subvol != "@nix":
            subvol_lines.append("echo 'ID 257 gen 1 top level 5 path @nix'")
        self.write_stub("btrfs", "\n".join(subvol_lines))
        self.write_stub("findmnt", f"""\
emit_mount() {{
  printf '%s' '{{"filesystems":[{{"fstype":"btrfs","uuid":"'
  printf '%s' "{self.UUID}"
  printf '%s' '","options":"'
  printf '%s' "$1"
  printf '"}}]}}\n'
}}
mountpoint="$3"
if [ "$mountpoint" = "{self.top_mount}" ]; then
  emit_mount "rw,subvolid=5,subvol=/"
  exit 0
fi
if [ "$mountpoint" = "{self.projects_mount}" ]; then
  emit_mount "rw,subvolid=256,subvol=/@projects"
  exit 0
fi
if [ "$mountpoint" = "{self.nix_mount}" ]; then
  emit_mount "rw,subvolid=257,subvol=/@nix"
  exit 0
fi
exit 1
""")

    def link_home_paths(self):
        self.projects_home.symlink_to(self.projects_mount)

    def run_verify_disk(self, device=None):
        scenario = self.tmpdir / "verify_disk_scenario.yml"
        scenario.write_text("""\
---
- name: Exercise base disk verification
  hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Run base verify_disk tasks
      ansible.builtin.import_role:
        name: base
        tasks_from: verify_disk
""", encoding="utf-8")
        vars_path = self.tmpdir / "disk_vars.json"
        vars_path.write_text(json.dumps({
            "keel_resolved_data_device": str(device or self.device),
            "keel_data_top_mount": str(self.top_mount),
            "keel_execution_user": self.user,
            "keel_execution_user_home": str(self.home),
            "keel_fstab": str(self.fstab),
            "keel_subvolumes": [
                {"name": "@projects", "path": str(self.projects_mount),
                 "home": str(self.projects_home)},
                {"name": "@nix", "path": str(self.nix_mount)},
            ],
        }), encoding="utf-8")

        env = os.environ.copy()
        env["PATH"] = f"{self.stub_bin}:{env.get('PATH', '')}"
        env["ANSIBLE_ROLES_PATH"] = str(REAL_ROLES)
        env["ANSIBLE_CONFIG"] = str(configure.ANSIBLE_CFG)
        return subprocess.run(
            [_ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
             "-e", f"@{vars_path}", str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def test_healthy_btrfs_mounts_pass_with_zero_changes(self):
        self.install_healthy_stubs()
        self.link_home_paths()
        result = self.run_verify_disk()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("changed=0", result.stdout)

    def test_missing_device_fails_naming_the_device(self):
        # A boot with the data volume absent must leave the node up, and
        # keel-verify must say which device is missing.
        missing = self.tmpdir / "missing-device"
        result = self.run_verify_disk(device=missing)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not exist", result.stdout)
        self.assertIn(str(missing), result.stdout)

    def test_missing_subvolume_fails_naming_the_subvolume(self):
        self.install_healthy_stubs(missing_subvol="@projects")
        self.link_home_paths()
        result = self.run_verify_disk()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("@projects", result.stdout)

    def test_non_btrfs_device_fails_naming_filesystem(self):
        self.write_stub("blkid", "echo ext4\n")
        self.link_home_paths()
        result = self.run_verify_disk()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not hold a btrfs filesystem", result.stdout)
        self.assertIn("ext4", result.stdout)

    def test_a_real_directory_at_a_home_path_fails_naming_it(self):
        self.install_healthy_stubs()
        self.projects_home.mkdir()
        result = self.run_verify_disk()
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("must be a symlink", combined)
        self.assertIn(str(self.projects_home), combined)

    def test_a_home_path_pointing_elsewhere_fails_naming_it(self):
        self.install_healthy_stubs()
        elsewhere = self.tmpdir / "elsewhere"
        elsewhere.mkdir()
        self.projects_home.symlink_to(elsewhere)
        result = self.run_verify_disk()
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("must be a symlink", combined)
        self.assertIn(str(self.projects_home), combined)

    def test_an_fstab_mount_point_under_the_home_fails_naming_it(self):
        self.install_healthy_stubs()
        self.link_home_paths()
        with self.fstab.open("a", encoding="utf-8") as handle:
            handle.write(
                f"UUID={self.UUID} {self.home / 'projects'} "
                "btrfs defaults,nofail 0 0\n")
        result = self.run_verify_disk()
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("under the execution user's home", combined)
        self.assertIn(str(self.home / "projects"), combined)


if __name__ == "__main__":
    unittest.main()
