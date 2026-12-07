"""keel-configure: argument handling, role selection, and the ansible call."""

import contextlib
import os
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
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
        for name in ("fleet", "fleet_secrets", "create", "configure"):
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
    return loaded["configure"], loaded["fleet_secrets"], loaded["create"]


configure, fleet_secrets, create = _load_keel_modules()

FIXTURE = ROOT / "tests/fixtures/keel-tofu-output.json"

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
  user: alex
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

KACHE_NODE = """\
name: kache-1
provider: adopt
adopt:
  address: kache-1.example.ts.net
  user: root
tools: [codex]
kache:
  bucket: example-build-cache
  region: us-east-2
"""

ALWAYS_ROLES = ["base", "nix", "runtime", "git", "agentfiles"]
TEST_EXECUTION_USER = "keel-test-user"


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

    # configure.execution_user_default() reads the base role's defaults.
    defaults = root / "base" / "defaults"
    defaults.mkdir(parents=True, exist_ok=True)
    (defaults / "main.yml").write_text(
        f"---\nkeel_execution_user: {TEST_EXECUTION_USER}\n", encoding="utf-8")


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


class FleetRolesTest(unittest.TestCase):
    """A temp fleet and role tree, plus the stubs the configure tests use."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.fleet = self.tmpdir / "fleet"
        write_fleet(self.fleet, {"adopt-1.yaml": ADOPT_NODE,
                                 "aws-1.yaml": AWS_NODE,
                                 "kache-1.yaml": KACHE_NODE})
        self.roles = self.tmpdir / "roles"
        make_role_tree(self.roles, ALWAYS_ROLES + ["codex"])

    def patch_roles_dir(self):
        return mock.patch.object(configure, "ROLES_DIR", self.roles)

    def fake_ansible_run(self, returncode=0):
        """Stub unlock and ansible-playbook; capture what they receive."""
        captured = {}

        def fake_unlock(_fleet_dir):
            # Every secret shape a fleet can name, including ones no role
            # reads; keel-configure must pass only the role secrets on.
            return {"github-token": "secret-value-that-must-not-leak",
                    "state-passphrase": "state-passphrase-value",
                    "proxmox-api-token": "proxmox-token-value",
                    "kache-s3-access-key": "kache-access-value",
                    "kache-s3-secret-key": "kache-secret-value",
                    "other-secret": "other-secret-value"}

        def fake_run(command, **kwargs):
            captured["argv"] = list(command)
            captured["env"] = kwargs.get("env", {})
            vars_path = command[command.index("-e") + 1].removeprefix("@")
            inventory_path = command[command.index("-i") + 1]
            # The exact bytes keel-configure hands ansible-playbook, so a
            # test can replay the payload against the real role.
            captured["vars_text"] = Path(vars_path).read_text(encoding="utf-8")
            captured["vars"] = json.loads(captured["vars_text"])
            with open(inventory_path, encoding="utf-8") as handle:
                captured["inventory"] = json.load(handle)
            captured["vars_path"] = vars_path
            captured["inventory_path"] = inventory_path
            return mock.Mock(returncode=returncode)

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


    def stub_created_node(self, outputs, tailnet=None):
        """Stub unlock, OpenTofu output, and the tailnet for created nodes."""
        patchers = [
            mock.patch.object(configure.fleet_secrets, "unlock",
                              lambda _fleet_dir: {"state-passphrase": "stub"}),
            mock.patch.object(configure.create, "root_outputs",
                              lambda _fleet_dir, _passphrase: outputs),
            mock.patch.object(configure, "tailnet_address",
                              lambda _node_name: tailnet),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    CREATED_OUTPUTS = {
        "aws_nodes": {
            "aws-1": {
                "address": "203.0.113.10",
                "admin_user": "w3irdrobot",
                "data_volume_id": "vol-00112233445566777",
                "provider_id": "i-0123456789abcdef0",
            }
        }
    }

class ConfigureTest(FleetRolesTest):
    """keel-configure's CLI checks, on the standard fleet fixtures."""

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
        self.assertEqual(captured["vars"]["keel_tools"], ["codex"])

    def test_data_device_must_be_absolute(self):
        code, _, stderr = run_configure(
            [str(self.fleet), "adopt-1", "--data-device", "sdb"])
        self.assertEqual(code, 2)
        self.assertIn("--data-device", stderr)

    def test_created_node_inventory_comes_from_opentofu_output(self):
        with self.patch_roles_dir():
            self.stub_created_node(self.CREATED_OUTPUTS)
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 0)
        host = captured["inventory"]["all"]["hosts"]["aws-1"]
        self.assertEqual(host["ansible_host"], "203.0.113.10")
        self.assertEqual(host["ansible_user"], "root")
        # The volume ID, not a device path: the base role resolves it on the
        # node, where the attachment name does not exist.
        self.assertEqual(captured["vars"]["keel_data_device"], "")
        self.assertEqual(captured["vars"]["keel_data_volume_id"],
                         "vol-00112233445566777")

    def test_the_recorded_opentofu_output_flows_into_the_role_vars(self):
        # The committed `tofu output -json` recording, unchanged, through
        # keel-configure and into the playbook's extra vars — the same
        # values the base role's resolver then globs /dev/disk/by-id with.
        outputs = json.loads(FIXTURE.read_text(encoding="utf-8"))
        entry = outputs["aws_nodes"]["value"]["builder-1"]
        with self.patch_roles_dir():
            self.stub_created_node({"aws_nodes": {"aws-1": entry}})
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["vars"]["keel_data_volume_id"],
                         entry["data_volume_id"])
        self.assertEqual(captured["vars"]["keel_data_device"], "")

    def test_the_tailnet_address_wins_once_the_node_joined(self):
        with self.patch_roles_dir():
            self.stub_created_node(self.CREATED_OUTPUTS,
                                   tailnet="100.64.0.7")
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 0)
        host = captured["inventory"]["all"]["hosts"]["aws-1"]
        self.assertEqual(host["ansible_host"], "100.64.0.7")

    def test_created_node_without_state_entry_says_run_keel_create_first(self):
        with self.patch_roles_dir():
            self.stub_created_node({"aws_nodes": {}})
            with mock.patch.object(configure.subprocess, "run") as run:
                code, _, stderr = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("run keel-create first", stderr)
        run.assert_not_called()

    def test_created_node_refuses_a_manual_data_device(self):
        with self.patch_roles_dir():
            self.stub_created_node(self.CREATED_OUTPUTS)
            code, _, stderr = run_configure(
                [str(self.fleet), "aws-1", "--data-device", "/dev/sdb"])
        self.assertEqual(code, 2)
        self.assertIn("--data-device", stderr)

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

    def test_ansible_receives_only_the_secrets_roles_read(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 0)
        secret_keys = sorted(key for key in captured["env"]
                            if key.startswith("KEEL_SECRET_"))
        self.assertEqual(secret_keys, [
            "KEEL_SECRET_GITHUB_TOKEN",
            "KEEL_SECRET_KACHE_S3_ACCESS_KEY",
            "KEEL_SECRET_KACHE_S3_SECRET_KEY",
        ])
        # The secrets keel-configure itself uses must not leak into the
        # playbook's environment.
        combined = " ".join(f"{key}={value}" for key, value
                            in captured["env"].items())
        self.assertNotIn("state-passphrase-value", combined)
        self.assertNotIn("proxmox-token-value", combined)
        self.assertNotIn("other-secret-value", combined)

    def test_verbosity_settings_are_stripped_from_the_ansible_environment(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            with mock.patch.dict(os.environ, {
                    "ANSIBLE_VERBOSITY": "6",
                    "ANSIBLE_DEBUG": "1",
                    "ANSIBLE_LOG_PATH": "/operator/ansible.log",
                    "ANSIBLE_LOG_VERBOSITY": "4"}):
                code, _, _ = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 0)
        self.assertNotIn("ANSIBLE_VERBOSITY", captured["env"])
        self.assertNotIn("ANSIBLE_DEBUG", captured["env"])
        self.assertNotIn("ANSIBLE_LOG_PATH", captured["env"])
        self.assertNotIn("ANSIBLE_LOG_VERBOSITY", captured["env"])

    def test_inventory_uses_the_adopt_address_and_user(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure(
                [str(self.fleet), "adopt-1", "--data-device", "/dev/sdb"])
        self.assertEqual(code, 0)
        host = captured["inventory"]["all"]["hosts"]["adopt-1"]
        self.assertEqual(host["ansible_host"], "adopt-1.example.ts.net")
        self.assertEqual(host["ansible_user"], "alex")
        self.assertEqual(captured["vars"]["keel_data_device"], "/dev/sdb")
        self.assertEqual(captured["vars"]["keel_execution_user"],
                         TEST_EXECUTION_USER)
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

    def test_execution_user_and_kache_settings_reach_the_playbook(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "kache-1"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["vars"]["keel_execution_user"],
                         TEST_EXECUTION_USER)
        self.assertEqual(captured["vars"]["keel_kache"],
                         {"bucket": "example-build-cache",
                          "region": "us-east-2"})

    def test_a_node_without_kache_passes_an_empty_mapping(self):
        with self.patch_roles_dir():
            captured = self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 0)
        self.assertEqual(captured["vars"]["keel_kache"], {})

    def test_a_missing_base_defaults_file_stops_before_ansible(self):
        (self.roles / "base" / "defaults" / "main.yml").unlink()
        with self.patch_roles_dir():
            with mock.patch.object(configure.fleet_secrets, "unlock",
                                   lambda _fleet_dir: {
                                       "github-token": "secret-value",
                                   }):
                with mock.patch.object(configure.subprocess, "run") as run:
                    code, _, stderr = run_configure([str(self.fleet), "adopt-1"])
        self.assertEqual(code, 1)
        self.assertIn("could not read", stderr)
        self.assertIn("roles/base/defaults/main.yml", stderr)
        run.assert_not_called()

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


# The shape of `tailscale status --json` on a logged-in machine, with the
# identifying details swapped for documentation addresses. Recorded from a
# real tailnet; the live test below checks the parser against the real thing.
TAILSCALE_STATUS = {
    "Self": {"HostName": "agent-node",
             "TailscaleIPs": ["100.70.144.22", "fd7a:115c:a1e0::1"]},
    "Peer": {
        "nodekey:0001": {"HostName": "builder-1", "Online": True,
                          "TailscaleIPs": ["100.64.0.7", "fd7a:115c:a1e0::2"]},
        "nodekey:0002": {"HostName": "Alex’s Mac Mini", "Online": True,
                          "TailscaleIPs": ["100.91.211.121"]},
    },
}


def stub_tailscale_status(payload, returncode=0):
    """Point tailnet_address at a stub tailscale printing the given status."""
    result = mock.Mock(returncode=returncode,
                       stdout=json.dumps(payload).encode())
    return mock.patch.object(configure.subprocess, "run",
                             mock.Mock(return_value=result))


class TailnetAddressTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(configure.fleet_secrets, "find_tool",
                                    lambda _name: "/usr/bin/tailscale")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_nodes_peer_address_is_its_first_ipv4(self):
        with stub_tailscale_status(TAILSCALE_STATUS):
            self.assertEqual(configure.tailnet_address("builder-1"),
                             "100.64.0.7")

    def test_peer_names_match_case_insensitively(self):
        with stub_tailscale_status(TAILSCALE_STATUS):
            self.assertEqual(configure.tailnet_address("Builder-1"),
                             "100.64.0.7")

    def test_a_node_with_no_peer_is_not_found(self):
        with stub_tailscale_status(TAILSCALE_STATUS):
            self.assertIsNone(configure.tailnet_address("builder-2"))

    def test_an_online_peer_wins_over_an_offline_one(self):
        status = {"Peer": {
            "nodekey:stale": {"HostName": "builder-1", "Online": False,
                              "TailscaleIPs": ["100.64.0.99"]},
            "nodekey:fresh": {"HostName": "builder-1", "Online": True,
                              "TailscaleIPs": ["100.64.0.7"]},
        }}
        with stub_tailscale_status(status):
            self.assertEqual(configure.tailnet_address("builder-1"),
                             "100.64.0.7")

    def test_two_online_peers_with_the_same_name_fail_naming_both(self):
        status = {"Peer": {
            "nodekey:0001": {"HostName": "builder-1", "Online": True,
                             "DNSName": "builder-1.tail.example.ts.net.",
                             "TailscaleIPs": ["100.64.0.7"]},
            "nodekey:0002": {"HostName": "builder-1", "Online": True,
                             "DNSName": "builder-1-2.tail.example.ts.net.",
                             "TailscaleIPs": ["100.64.0.8"]},
        }}
        with stub_tailscale_status(status):
            with self.assertRaises(configure.ConfigureError) as raised:
                configure.tailnet_address("builder-1")
        message = str(raised.exception)
        self.assertIn("100.64.0.7", message)
        self.assertIn("100.64.0.8", message)
        self.assertIn("builder-1.tail.example.ts.net.", message)
        self.assertIn("builder-1-2.tail.example.ts.net.", message)

    def test_an_offline_only_peer_counts_as_not_found(self):
        status = {"Peer": {
            "nodekey:stale": {"HostName": "builder-1", "Online": False,
                              "TailscaleIPs": ["100.64.0.99"]},
        }}
        with stub_tailscale_status(status):
            self.assertIsNone(configure.tailnet_address("builder-1"))

    def test_a_machine_not_logged_in_finds_nothing(self):
        with stub_tailscale_status(TAILSCALE_STATUS, returncode=1):
            self.assertIsNone(configure.tailnet_address("builder-1"))

    def test_unparsable_status_finds_nothing(self):
        result = mock.Mock(returncode=0, stdout=b"not json")
        with mock.patch.object(configure.subprocess, "run",
                               mock.Mock(return_value=result)):
            self.assertIsNone(configure.tailnet_address("builder-1"))

    def test_no_local_tailscale_finds_nothing(self):
        def missing(_name):
            raise fleet_secrets.SecretsError("tailscale not found")

        with mock.patch.object(configure.fleet_secrets, "find_tool", missing):
            self.assertIsNone(configure.tailnet_address("builder-1"))

    @unittest.skipUnless(shutil.which("tailscale"), "no local tailscale")
    def test_the_parser_reads_this_machines_real_status(self):
        probe = subprocess.run(["tailscale", "status", "--json"],
                               capture_output=True, check=False)
        if probe.returncode != 0:
            self.skipTest("this machine is not logged in to a tailnet")
        peers = [peer for peer in json.loads(probe.stdout)["Peer"].values()
                 if peer.get("HostName") and peer.get("TailscaleIPs")]
        peer = peers[0]
        expected = peer["TailscaleIPs"][0]
        self.assertEqual(configure.tailnet_address(peer["HostName"]), expected)


class BootstrapCloseTest(FleetRolesTest):
    """The post-playbook step that closes a created node's bootstrap rule."""

    BOOTSTRAP_CIDR = "198.51.100.7/32"

    def setUp(self):
        super().setUp()
        self.tofu_dir = self.fleet / "tofu"
        self.tofu_dir.mkdir()
        create.write_bootstrap(self.tofu_dir, {"aws-1": self.BOOTSTRAP_CIDR})
        # The tailnet wait must not spend its real timeout in a test.
        timeout = mock.patch.object(configure, "TAILNET_SSH_TIMEOUT_SECONDS", 0)
        timeout.start()
        self.addCleanup(timeout.stop)

    def stub_close_inputs(self, *, tailnet, ssh_answers):
        self.stub_created_node(self.CREATED_OUTPUTS, tailnet=tailnet)
        patcher = mock.patch.object(configure, "_ssh_check",
                                    lambda _user, _address: ssh_answers)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stub_apply(self, applied):
        applied_mock = mock.Mock(return_value=applied)
        patcher = mock.patch.object(configure.create, "plan_and_apply",
                                    applied_mock)
        patcher.start()
        self.addCleanup(patcher.stop)
        return applied_mock

    def recorded_bootstrap(self):
        return json.loads(
            (self.tofu_dir / "bootstrap.json").read_text(encoding="utf-8"))

    def rendered_cidrs(self):
        values = json.loads(
            (self.tofu_dir / "nodes.auto.tfvars.json").read_text(
                encoding="utf-8"))
        return values.get("bootstrap_cidrs")

    def test_a_node_not_on_the_tailnet_keeps_its_rule(self):
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet=None, ssh_answers=False)
            apply = self.stub_apply(True)
            self.fake_ansible_run()
            code, _, stderr = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("stays open", stderr)
        apply.assert_not_called()
        self.assertEqual(self.recorded_bootstrap(),
                         {"aws-1": self.BOOTSTRAP_CIDR})

    def test_a_node_not_answering_ssh_keeps_its_rule(self):
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet="100.64.0.7", ssh_answers=False)
            apply = self.stub_apply(True)
            self.fake_ansible_run()
            code, _, stderr = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("stays open", stderr)
        apply.assert_not_called()
        self.assertEqual(self.recorded_bootstrap(),
                         {"aws-1": self.BOOTSTRAP_CIDR})

    def test_a_failing_playbook_never_reaches_the_close(self):
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet="100.64.0.7", ssh_answers=True)
            apply = self.stub_apply(True)
            self.fake_ansible_run(returncode=3)
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 3)
        apply.assert_not_called()
        self.assertEqual(self.recorded_bootstrap(),
                         {"aws-1": self.BOOTSTRAP_CIDR})

    def test_an_answering_node_renders_the_rule_off_and_applies(self):
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet="100.64.0.7", ssh_answers=True)
            apply = self.stub_apply(True)
            self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 0)
        apply.assert_called_once()
        self.assertEqual(self.recorded_bootstrap(), {})
        self.assertEqual(self.rendered_cidrs(), {})

    def test_a_declined_apply_restores_the_recorded_rule(self):
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet="100.64.0.7", ssh_answers=True)
            self.stub_apply(False)
            self.fake_ansible_run()
            code, _, stderr = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 1)
        self.assertIn("still open", stderr)
        self.assertIn("rerun keel-configure", stderr)
        self.assertIn(self.BOOTSTRAP_CIDR, stderr)
        self.assertEqual(self.recorded_bootstrap(),
                         {"aws-1": self.BOOTSTRAP_CIDR})
        self.assertEqual(self.rendered_cidrs(),
                         {"aws-1": self.BOOTSTRAP_CIDR})

    def test_a_node_with_no_open_rule_closes_nothing(self):
        create.write_bootstrap(self.tofu_dir, {})
        with self.patch_roles_dir():
            self.stub_close_inputs(tailnet="100.64.0.7", ssh_answers=True)
            apply = self.stub_apply(True)
            self.fake_ansible_run()
            code, _, _ = run_configure([str(self.fleet), "aws-1"])
        self.assertEqual(code, 0)
        apply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
