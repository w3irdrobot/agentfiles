"""keel configure against stub tofu, ansible-playbook, ssh, and tailscale.

Inventory generation needs a real jq, so these tests skip without one. When
KEEL_TOOLS also holds ansible-inventory or ansible-playbook, the generated
inventory is checked against the real Ansible parsers at the path keel passes.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml

from tests.pty_support import run_pty

ROOT = Path(__file__).resolve().parents[1]
KEEL = ROOT / "keel/bin/keel"

# A real throwaway ed25519 public key: `keel configure` validates every key
# file with ssh-keygen, the same check `keel init` runs on a key file.
FLEET_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e/CRAz5WlDCD/V9Dsn6Vm"
    " fixture-a@example\n"
)


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_JQ = real_tool("jq")
REAL_ANSIBLE_INVENTORY = real_tool("ansible-inventory")
REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")

# Configure asks for the fleet's Git settings on a terminal when keel.yaml is
# missing; these empty lines accept the defaults.
ACCEPT_GIT_PROMPT_DEFAULTS = b"\n\n\n"

NODES = {
    "personal-1": {
        "public_ip": "198.51.100.10",
        "admin_user": "fedora",
        "exec_user": "agent",
        "data_device_name": "/dev/nvme1n1",
        "data_volume_id": "vol-0123456789abcdef0",
    },
    "personal-2": {
        "public_ip": "198.51.100.11",
        "admin_user": "fedora",
        "exec_user": "agent",
        "data_device_name": "/dev/nvme2n1",
        "data_volume_id": "vol-0123456789abcdef1",
    },
}

# Every stub records its arguments and whether secrets reached its
# environment, so the tests can check secret isolation.
RECORD_CALL = """\
import json, os, sys
from pathlib import Path
scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
call = {"command": Path(sys.argv[0]).name, "args": sys.argv[1:],
        "has_encryption": "TF_ENCRYPTION" in os.environ,
        "has_bws_token": "BWS_ACCESS_TOKEN" in os.environ,
        "hindsight_llm_api_key": os.environ.get("KEEL_HINDSIGHT_LLM_API_KEY"),
        "ansible_config": os.environ.get("ANSIBLE_CONFIG")}
with open(scratch / "calls.jsonl", "a") as log:
    log.write(json.dumps(call) + "\\n")
"""


def python_wrapper(real_python):
    """Run the real helper while recording whether secrets reached it."""
    return textwrap.dedent(f"""\
        #!{real_python}
        import json, os, sys
        from pathlib import Path
        scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
        call = {{"command": "python3", "args": sys.argv[1:],
                "has_encryption": "TF_ENCRYPTION" in os.environ,
                "has_bws_token": "BWS_ACCESS_TOKEN" in os.environ,
                "hindsight_llm_api_key": os.environ.get("KEEL_HINDSIGHT_LLM_API_KEY")}}
        with open(scratch / "calls.jsonl", "a") as log:
            log.write(json.dumps(call) + "\\n")
        os.execv({str(real_python)!r}, [{str(real_python)!r}, *sys.argv[1:]])
        """)


STUBS = {
    "tofu": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["version"]:
            print("OpenTofu v0.0.0-stub")
        elif sys.argv[2:] == ["output", "-json"]:
            raw_outputs = scratch / "tofu-outputs.json"
            if raw_outputs.exists():
                sys.stdout.write(raw_outputs.read_text())
            else:
                nodes = scratch / "nodes.json"
                if not nodes.exists():
                    sys.exit("No outputs found")
                outputs = {"nodes": {"value": json.loads(nodes.read_text())}}
                bucket = scratch / "kache_bucket.json"
                if bucket.exists():
                    outputs["kache_bucket"] = {
                        "value": json.loads(bucket.read_text())
                    }
                sys.stdout.write(json.dumps(outputs))
        """),
    "age": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("age-0.0-stub")
        elif sys.argv[1] == "--decrypt":
            print("fixture token")
        """),
    "age-plugin-yubikey": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("age-plugin-yubikey-0.0-stub")
        """),
    "bws": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("bws-0.0-stub")
        else:
            extra = scratch / "bws-extra-secrets.json"
            print(json.dumps([{"key": "tofu_state_passphrase",
                               "value": "fixture state passphrase"}]
                             + (json.loads(extra.read_text()) if extra.exists() else [])))
        """),
    "ansible-playbook": RECORD_CALL + textwrap.dedent("""\
        import shutil
        if sys.argv[1:] == ["--version"]:
            print("ansible-playbook 0.0.0-stub")
        else:
            inventory = Path(sys.argv[sys.argv.index("-i") + 1])
            shutil.copyfile(inventory, scratch / "inventory.json")
            mode = inventory.stat().st_mode
            dir_mode = inventory.parent.stat().st_mode
            (scratch / "inventory-mode.txt").write_text(oct(mode))
            (scratch / "inventory-dir-mode.txt").write_text(oct(dir_mode))
            exit_code = scratch / "ansible-exit.txt"
            if exit_code.exists():
                codes = exit_code.read_text().splitlines()
                if len(codes) > 1:
                    exit_code.write_text("\\n".join(codes[1:]) + "\\n")
                sys.exit(int(codes[0].strip()))
        """),
    "ssh": RECORD_CALL + textwrap.dedent("""\
        args = sys.argv[1:]
        destination = next((arg for arg in args if "@" in arg), "")
        address = destination.split("@", 1)[1] if destination else ""
        command = args[args.index(destination) + 1:] if destination else []

        def json_file(name, default):
            path = scratch / name
            return json.loads(path.read_text()) if path.exists() else default

        if command[:3] == ["tailscale", "status", "--json"]:
            states = json_file("remote-states.json", {})
            state = states.get(address)
            if state is None:
                state_file = scratch / "remote-backend.txt"
                state = state_file.read_text().strip() if state_file.exists() else "Running"
            if state == "SSH_FAILS":
                sys.exit(255)
            print(json.dumps({"BackendState": state}))
        elif command[:2] == ["tailscale", "up"]:
            if (scratch / "join-fails.txt").exists():
                sys.exit(1)
            if (scratch / "join-updates-tailscale.txt").exists():
                node = command[command.index("--hostname") + 1]
                ips = json_file("join-ips.json", {})
                status = json_file("tailscale-status.json",
                                   {"BackendState": "Running", "Peer": {}})
                status.setdefault("Peer", {})["nodekey:" + node] = {
                    "HostName": node,
                    "TailscaleIPs": [ips.get(node, "100.64.0.50")],
                    "Online": True,
                }
                (scratch / "tailscale-status.json").write_text(json.dumps(status))
        elif command == ["true"]:
            if (scratch / "verify-fails.txt").exists():
                sys.exit(1)
        """),
    "tailscale": RECORD_CALL + textwrap.dedent("""\
        exit_code = scratch / "tailscale-exit.txt"
        if exit_code.exists():
            sys.exit(int(exit_code.read_text().strip()))
        status = scratch / "tailscale-status.json"
        if not status.exists():
            sys.exit(1)
        sys.stdout.write(status.read_text())
        """),
}


class ConfigureTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name) / "personal"
        self.scratch.mkdir()
        self.tools = self.scratch / "tools"
        self.bin_dir = self.scratch / "bin"
        (self.tools / "bin").mkdir(parents=True)
        self.bin_dir.mkdir()
        for name in ("tofu", "age", "age-plugin-yubikey", "bws",
                     "ansible-playbook"):
            self.write_stub(self.tools / f"bin/{name}", name)
        (self.tools / "bin/jq").symlink_to(REAL_JQ)
        (self.tools / "bin/python3").write_text(python_wrapper(sys.executable))
        (self.tools / "bin/python3").chmod(0o755)
        self.write_stub(self.bin_dir / "ssh", "ssh")
        self.write_stub(self.bin_dir / "tailscale", "tailscale")
        (self.scratch / "main.tf").write_text("# existing fleet\n")
        self.write_nodes(NODES)
        self.write_key("keys/root/alex.pub")
        self.write_key("keys/agent/alex.pub")
        self.environment = {
            "HOME": str(self.scratch),
            "PATH": f"{self.bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "KEEL_TOOLS": str(self.tools),
            "KEEL_TEST_SCRATCH": str(self.scratch),
        }
        self.state = self.scratch / ".local/state/keel"
        for file in (self.state / "tokens/personal.age",
                     self.state / "identities/personal.txt"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture")

    def write_stub(self, path, name):
        path.write_text(f"#!{sys.executable}\n" + STUBS[name])
        path.chmod(0o755)

    def write_nodes(self, nodes):
        (self.scratch / "nodes.json").write_text(json.dumps(nodes))

    def write_kache_bucket(self, bucket):
        (self.scratch / "kache_bucket.json").write_text(json.dumps(bucket))

    def write_tofu_outputs(self, outputs):
        (self.scratch / "tofu-outputs.json").write_text(json.dumps(outputs))

    def write_key(self, relative_path, line=FLEET_KEY):
        path = self.scratch / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(line)
        return path

    def peer(self, hostname, ips, online=True):
        return {"HostName": hostname, "TailscaleIPs": ips, "Online": online}

    def write_local_tailscale(self, peers=(), backend_state="Running"):
        status = {
            "BackendState": backend_state,
            "Peer": {
                f"nodekey:{index}": peer for index, peer in enumerate(peers)
            },
        }
        (self.scratch / "tailscale-status.json").write_text(json.dumps(status))

    def write_remote_states(self, states):
        (self.scratch / "remote-states.json").write_text(json.dumps(states))

    def keel(self, *args, env=None):
        environment = dict(self.environment)
        if env:
            environment.update(env)
        return subprocess.run(
            [str(KEEL), *args], env=environment, cwd=self.scratch,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )

    def run_pty(self, *args, input_bytes=b"", env=None):
        environment = dict(self.environment)
        if env:
            environment.update(env)
        return run_pty(
            [KEEL, *args],
            cwd=self.scratch,
            env=environment,
            input_bytes=input_bytes,
        )

    def all_calls(self):
        log = self.scratch / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def calls(self, command):
        return [call for call in self.all_calls() if call["command"] == command]

    def only_call(self, command):
        calls = self.calls(command)
        self.assertEqual(len(calls), 1, calls)
        return calls[0]

    def ansible_call(self):
        return self.only_call("ansible-playbook")

    def inventory_path(self):
        args = self.ansible_call()["args"]
        return Path(args[args.index("-i") + 1])

    def inventory(self):
        return json.loads((self.scratch / "inventory.json").read_text())

    def host(self, name):
        return self.inventory()["all"]["hosts"][name]

    def assert_fails(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)

    def assert_inventory_removed(self):
        inventory = self.inventory_path()
        self.assertFalse(inventory.exists())
        self.assertFalse(inventory.parent.exists())


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class InventoryTests(ConfigureTestCase):
    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
            self.peer("personal-2", ["100.64.0.11"]),
        ])

    def test_whole_fleet_inventory_has_every_host_and_variable(self):
        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            set(self.inventory()["all"]["hosts"]),
            {"personal-1", "personal-2"},
        )
        first = self.host("personal-1")
        self.assertEqual(first["ansible_host"], "100.64.0.10")
        self.assertEqual(first["ansible_user"], "fedora")
        self.assertEqual(
            first["ansible_ssh_common_args"],
            "-o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes"
            " -i './keys/root/alex.pub'",
        )
        self.assertEqual(first["keel_node_name"], "personal-1")
        self.assertEqual(first["keel_fleet_name"], "personal")
        self.assertEqual(first["keel_exec_user"], "agent")
        self.assertEqual(first["keel_data_device_name"], "/dev/nvme1n1")
        self.assertEqual(
            first["keel_data_volume_id"], "vol-0123456789abcdef0"
        )
        self.assertEqual(first["keel_agentfiles_root"], str(ROOT))
        self.assertEqual(
            first["keel_root_ssh_public_keys"],
            [FLEET_KEY.strip()],
        )
        self.assertEqual(
            first["keel_agent_ssh_public_keys"],
            [FLEET_KEY.strip()],
        )
        second = self.host("personal-2")
        self.assertEqual(
            second["keel_root_ssh_public_keys"],
            first["keel_root_ssh_public_keys"],
        )
        self.assertEqual(
            second["keel_agent_ssh_public_keys"],
            first["keel_agent_ssh_public_keys"],
        )
        self.assertTrue(first["keel_enable_podman"])
        self.assertTrue(first["keel_enable_kache"])
        self.assertFalse(first["keel_enable_git_signing"])
        self.assertEqual(first["keel_nix_max_jobs"], 2)
        self.assertEqual(first["keel_nix_cores"], 4)
        self.assertEqual(first["keel_nix_min_free"], "10737418240")
        self.assertEqual(first["keel_nix_max_free"], "21474836480")
        self.assertEqual(first["keel_kache_max_size"], "50GiB")
        self.assertTrue(first["keel_enable_kache_remote"])
        self.assertEqual(first["keel_kache_remote_prefix"], "artifacts")
        self.assertEqual(first["keel_kache_bucket"], "")
        self.assertEqual(first["keel_kache_region"], "")
        self.assertEqual(second["keel_kache_bucket"], "")
        self.assertEqual(second["keel_kache_region"], "")
        self.assertEqual(first["keel_cargo_jobs"], 4)
        self.assertEqual(first["keel_git_name"], "")
        self.assertEqual(first["keel_git_email"], "")
        self.assertTrue(first["keel_enable_claude"])
        self.assertTrue(first["keel_enable_codex"])
        self.assertTrue(first["keel_enable_agy"])
        self.assertTrue(first["keel_enable_capstan"])
        self.assertTrue(first["keel_enable_agentfiles_pull_timer"])
        self.assertEqual(first["keel_node_role"], "primary")
        self.assertEqual(first["keel_primary_node"], "personal-1")
        self.assertEqual(second["keel_node_role"], "worker")
        self.assertEqual(second["keel_primary_node"], "personal-1")
        self.assertFalse(first["keel_enable_hindsight"])
        self.assertTrue(first["keel_enable_hindsight_maple_proxy"])
        self.assertEqual(first["keel_hindsight_llm_provider"], "openai")
        self.assertEqual(
            first["keel_hindsight_llm_model"], "deepseek-v4-1-flash-1214"
        )
        self.assertEqual(first["keel_hindsight_llm_base_url"], "")
        mode = (self.scratch / "inventory-mode.txt").read_text()
        self.assertEqual(stat.S_IMODE(int(mode, 8)), 0o600)
        dir_mode = (self.scratch / "inventory-dir-mode.txt").read_text()
        self.assertEqual(stat.S_IMODE(int(dir_mode, 8)), 0o700)
        self.assertEqual(self.inventory_path().name, "inventory.json")
        self.assertNotIn("TF_ENCRYPTION", json.dumps(self.inventory()))
        self.assertNotIn("BWS_ACCESS_TOKEN", json.dumps(self.inventory()))

    def test_single_node_limits_the_inventory_to_that_node(self):
        result = self.keel("configure", "personal-2", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(self.inventory()["all"]["hosts"]), {"personal-2"})
        self.assertEqual(
            self.inventory()["all"]["children"],
            {"keel_targets": {"hosts": {"personal-2": {}}}},
        )
        self.assertEqual(self.host("personal-2")["ansible_host"], "100.64.0.11")

    def test_keel_yaml_defaults_and_node_overrides_reach_the_inventory(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              git_name: Alex
              git_email: alex@example.com
              git_signing: true
              kache: false
            nodes:
              personal-2:
                agy: false
                nix_cores: 8
            """))

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.host("personal-1")
        self.assertEqual(first["keel_git_name"], "Alex")
        self.assertEqual(first["keel_git_email"], "alex@example.com")
        self.assertTrue(first["keel_enable_git_signing"])
        self.assertFalse(first["keel_enable_kache"])
        self.assertTrue(first["keel_enable_agy"])
        self.assertEqual(first["keel_nix_cores"], 4)

        second = self.host("personal-2")
        self.assertEqual(second["keel_git_name"], "Alex")
        self.assertFalse(second["keel_enable_agy"])
        self.assertEqual(second["keel_nix_cores"], 8)
        self.assertFalse(second["keel_enable_kache"])

    def test_role_override_promotes_a_node_in_the_inventory(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-2:
                role: primary
            """))

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        first = self.host("personal-1")
        second = self.host("personal-2")
        self.assertEqual(first["keel_node_role"], "worker")
        self.assertEqual(second["keel_node_role"], "primary")
        for host in (first, second):
            self.assertEqual(host["keel_primary_node"], "personal-2")

    def test_a_fleet_without_a_primary_fails_before_ansible(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-1:
                role: worker
            """))

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "set role: primary on one node")
        self.assertEqual(self.calls("ansible-playbook"), [])
        self.assertFalse((self.scratch / "inventory.json").exists())

    def test_invalid_keel_yaml_fails_before_ansible(self):
        (self.scratch / "keel.yaml").write_text(
            "nodes:\n  ghost:\n    agy: false\n"
        )

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "ghost")
        self.assert_fails(result, "not in the tofu nodes output")
        self.assertEqual(self.calls("ansible-playbook"), [])
        self.assertFalse((self.scratch / "inventory.json").exists())

    def test_keel_yaml_wrong_type_fails_before_ansible(self):
        (self.scratch / "keel.yaml").write_text(
            "defaults:\n  nix_max_jobs: true\n"
        )

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "defaults.nix_max_jobs")
        self.assert_fails(result, "positive integer")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_unknown_node_fails_before_running_ansible(self):
        result = self.keel("configure", "personal-9")

        self.assert_fails(result, "no node named personal-9 in .")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_empty_nodes_output_fails(self):
        self.write_nodes({})

        result = self.keel("configure")

        self.assert_fails(result, "no nodes in the tofu output")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_kache_bucket_output_populates_every_host_in_inventory(self):
        self.write_kache_bucket({
            "name": "personal-kache-20261221",
            "arn": "arn:aws:s3:::personal-kache-20261221",
            "region": "us-east-2",
        })

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("tofu")["args"],
            ["-chdir=.", "output", "-json"],
        )
        for name in ("personal-1", "personal-2"):
            host = self.host(name)
            self.assertEqual(
                host["keel_kache_bucket"], "personal-kache-20261221"
            )
            self.assertEqual(host["keel_kache_region"], "us-east-2")

    def test_null_kache_bucket_output_falls_back_to_empty_strings(self):
        self.write_kache_bucket(None)

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("personal-1", "personal-2"):
            host = self.host(name)
            self.assertEqual(host["keel_kache_bucket"], "")
            self.assertEqual(host["keel_kache_region"], "")

    def test_malformed_kache_bucket_output_fails_before_ansible(self):
        cases = (
            ("non_object", "personal-kache"),
            ("missing_region", {"name": "personal-kache"}),
            ("missing_name", {"region": "us-east-2"}),
            ("empty_name", {"name": "", "region": "us-east-2"}),
            ("empty_region", {"name": "personal-kache", "region": ""}),
            ("non_string_region", {"name": "personal-kache", "region": 42}),
        )
        for label, bad_bucket in cases:
            with self.subTest(case=label):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                (self.scratch / "inventory.json").unlink(missing_ok=True)
                self.write_kache_bucket(bad_bucket)

                result = self.keel("configure", "--", "--check")

                self.assert_fails(result, "kache_bucket output")
                self.assertEqual(self.calls("ansible-playbook"), [])
                self.assertFalse((self.scratch / "inventory.json").exists())

    def test_missing_nodes_output_fails_before_ansible(self):
        self.write_tofu_outputs({})

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "couldn't read the nodes output")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_extra_positional_node_is_rejected(self):
        result = self.keel("configure", "personal-1", "personal-2")

        self.assert_fails(
            result, "unexpected argument for keel configure: personal-2"
        )
        self.assertEqual(self.calls("tofu"), [])

    def test_missing_admin_user_fails(self):
        nodes = dict(NODES)
        nodes["personal-1"] = {
            key: value for key, value in NODES["personal-1"].items()
            if key != "admin_user"
        }
        self.write_nodes(nodes)

        result = self.keel("configure", "personal-1")

        self.assert_fails(result, "node personal-1 in . has no admin_user")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_root_key_paths_with_spaces_are_shell_quoted(self):
        fleet = self.scratch / "my fleet"
        fleet.mkdir()
        (fleet / "terraform.tfvars").write_text('fleet_name = "personal"\n')
        first = self.write_key("my fleet/keys/root/first key.pub")
        second = self.write_key("my fleet/keys/root/second key.pub")
        self.write_key("my fleet/keys/agent/first key.pub")

        result = self.keel(
            "configure", "--fleet", str(fleet), "--", "--check"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        common = self.host("personal-1")["ansible_ssh_common_args"]
        self.assertIn(f"-i '{first}'", common)
        self.assertIn(f"-i '{second}'", common)
        self.assertEqual(
            shlex.split(common),
            [
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "IdentitiesOnly=yes",
                "-i", str(first),
                "-i", str(second),
            ],
        )

    def test_key_path_with_a_single_quote_is_quoted(self):
        fleet = self.scratch / "fleet"
        fleet.mkdir()
        (fleet / "terraform.tfvars").write_text('fleet_name = "personal"\n')
        key = self.write_key("fleet/keys/root/odd'key.pub")
        self.write_key("fleet/keys/agent/odd'key.pub")

        result = self.keel(
            "configure", "--fleet", str(fleet), "--", "--check"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        common = self.host("personal-1")["ansible_ssh_common_args"]
        self.assertEqual(
            shlex.split(common)[-1],
            str(key),
        )

    def test_ansible_playbook_gets_the_playbook_and_passthrough_args(self):
        result = self.keel(
            "configure", "--", "--check", "--diff", "--tags", "base"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.ansible_call()["args"]
        self.assertEqual(args[0], "-i")
        self.assertEqual(args[2], str(ROOT / "keel/ansible/site.yaml"))
        self.assertEqual(args[3:], ["--check", "--diff", "--tags", "base"])
        self.assertEqual(
            self.ansible_call()["ansible_config"],
            str(ROOT / "keel/ansible/ansible.cfg"),
        )

    def test_inventory_is_removed_after_success(self):
        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_inventory_removed()

    @unittest.skipUnless(
        REAL_ANSIBLE_INVENTORY,
        "ansible-inventory not available via KEEL_TOOLS or PATH",
    )
    def test_real_ansible_inventory_parses_the_generated_file(self):
        # Hand the exact -i path keel passes to the real ansible-inventory while
        # the temporary inventory still exists on disk.
        ansible_inventory = str(REAL_ANSIBLE_INVENTORY)
        wrapper = self.tools / "bin/ansible-playbook"
        wrapper.write_text(textwrap.dedent(f"""\
            #!{sys.executable}
            import os, sys
            inventory = sys.argv[sys.argv.index("-i") + 1]
            os.execv({ansible_inventory!r},
                     [{ansible_inventory!r}, "-i", inventory, "--list"])
        """))
        wrapper.chmod(0o755)

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        hostvars = json.loads(result.stdout)["_meta"]["hostvars"]
        self.assertEqual(set(hostvars), {"personal-1", "personal-2"})
        self.assertEqual(hostvars["personal-1"]["keel_fleet_name"], "personal")

    @unittest.skipUnless(
        REAL_ANSIBLE_PLAYBOOK,
        "ansible-playbook not available via KEEL_TOOLS or PATH",
    )
    def test_real_ansible_playbook_lists_hosts_from_generated_inventory(self):
        playbook_bin = self.tools / "bin/ansible-playbook"
        playbook_bin.unlink()
        playbook_bin.symlink_to(REAL_ANSIBLE_PLAYBOOK)

        # Listing hosts stops keel after the playbook, so it never tries to
        # join the tailnet from this test.
        result = self.keel("configure", "--", "--list-hosts")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # ansible-playbook indents each listed host by six spaces.
        listed_hosts = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.startswith("      ")
        ]
        # Each of the two plays lists the targets.
        self.assertEqual(
            sorted(listed_hosts),
            ["personal-1", "personal-1", "personal-2", "personal-2"],
        )
        self.assertNotIn("Unable to parse", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    @unittest.skipUnless(
        REAL_ANSIBLE_PLAYBOOK,
        "ansible-playbook not available via KEEL_TOOLS or PATH",
    )
    def test_real_ansible_playbook_targets_only_the_worker_beside_its_primary(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  hindsight: true\n")
        playbook_bin = self.tools / "bin/ansible-playbook"
        playbook_bin.unlink()
        playbook_bin.symlink_to(REAL_ANSIBLE_PLAYBOOK)

        result = self.keel("configure", "personal-2", "--", "--list-hosts")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        listed_hosts = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.startswith("      ")
        ]
        self.assertEqual(listed_hosts, ["personal-2", "personal-2"])


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class SecretIsolationTests(ConfigureTestCase):
    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({"100.64.0.10": "Running"})

    def test_ansible_and_ssh_never_see_encryption_or_bws_token(self):
        self.write_kache_bucket({
            "name": "personal-kache-20261221",
            "arn": "arn:aws:s3:::personal-kache-20261221",
            "region": "us-east-2",
        })

        result = self.keel("configure", "personal-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        tofu_call = self.only_call("tofu")
        self.assertEqual(tofu_call["args"], ["-chdir=.", "output", "-json"])
        self.assertTrue(tofu_call["has_encryption"])
        self.assertFalse(self.ansible_call()["has_encryption"])
        self.assertFalse(self.ansible_call()["has_bws_token"])
        python_calls = self.calls("python3")
        self.assertTrue(python_calls)
        for call in python_calls:
            self.assertFalse(call["has_encryption"])
            self.assertFalse(call["has_bws_token"])
        self.assertTrue(self.calls("ssh"))
        for call in self.calls("ssh"):
            self.assertFalse(call["has_encryption"])
            self.assertFalse(call["has_bws_token"])
        inventory_text = (self.scratch / "inventory.json").read_text()
        self.assertNotIn("fixture state passphrase", inventory_text)
        self.assertNotIn("fixture token", inventory_text)

    def test_debug_trace_does_not_leak_passphrase_or_token(self):
        result = self.keel("configure", "personal-1", env={"DEBUG": "1"})

        self.assertEqual(result.returncode, 0, result.stderr)
        combined = result.stdout + result.stderr
        self.assertNotIn("fixture state passphrase", combined)
        self.assertNotIn("fixture token", combined)

    def test_inventory_is_removed_when_the_playbook_fails(self):
        (self.scratch / "ansible-exit.txt").write_text("7\n")

        result = self.keel("configure", "personal-1")

        self.assertEqual(result.returncode, 7)
        self.assert_inventory_removed()

    def test_inventory_is_removed_when_post_playbook_ssh_fails(self):
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({"100.64.0.10": "SSH_FAILS"})

        result = self.keel("configure", "personal-1")

        self.assert_fails(result, "couldn't read Tailscale status from personal-1")
        self.assert_inventory_removed()


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class TailscaleJoinTests(ConfigureTestCase):
    def setUp(self):
        super().setUp()
        self.write_remote_states({"198.51.100.10": "NeedsLogin"})
        self.join_env = {
            "KEEL_TAILSCALE_JOIN_TIMEOUT": "0",
            "KEEL_TAILSCALE_JOIN_INTERVAL": "0",
        }

    def join_calls(self):
        return [
            call for call in self.calls("ssh")
            if "tailscale" in call["args"] and "up" in call["args"]
        ]

    def verify_calls(self):
        return [
            call for call in self.calls("ssh")
            if call["args"][-1:] == ["true"]
        ]

    def enable_tailscale_join(self, ips):
        (self.scratch / "join-updates-tailscale.txt").write_text("yes\n")
        (self.scratch / "join-ips.json").write_text(json.dumps(ips))

    def test_needs_login_without_a_terminal_fails_clearly(self):
        result = self.keel("configure", "personal-1", env=self.join_env)

        self.assert_fails(result, "needs Tailscale login")
        self.assert_fails(result, "terminal")
        self.assertEqual(self.join_calls(), [])

    def test_interactive_join_verifies_tailscale_ssh_and_prints_reminder(self):
        self.enable_tailscale_join({"personal-1": "100.64.0.10"})

        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
            input_bytes=ACCEPT_GIT_PROMPT_DEFAULTS,
        )

        self.assertEqual(returncode, 0, output)
        join = self.join_calls()
        self.assertEqual(len(join), 1, join)
        self.assertIn("-t", join[0]["args"])
        self.assertIn("root@198.51.100.10", join[0]["args"])
        self.assertEqual(
            join[0]["args"][-4:],
            ["tailscale", "up", "--hostname", "personal-1"],
        )
        verify = self.verify_calls()
        self.assertEqual(len(verify), 1, verify)
        self.assertIn("root@100.64.0.10", verify[0]["args"])
        self.assertIn("BatchMode=yes", verify[0]["args"])
        self.assertIn("ConnectTimeout=10", verify[0]["args"])
        self.assertIn("StrictHostKeyChecking=accept-new", verify[0]["args"])
        self.assertIn(
            "keel: verified SSH to personal-1 over Tailscale (100.64.0.10)",
            output,
        )
        self.assertIn("keel plan && keel apply", output)

    def test_join_times_out_when_the_node_never_appears(self):
        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
            input_bytes=ACCEPT_GIT_PROMPT_DEFAULTS,
        )

        self.assertNotEqual(returncode, 0)
        self.assertIn("timed out waiting for personal-1", output)
        self.assertIn("Tailscale", output)
        self.assertEqual(self.verify_calls(), [])

    def test_failed_join_reports_the_node(self):
        (self.scratch / "join-fails.txt").write_text("yes\n")

        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
            input_bytes=ACCEPT_GIT_PROMPT_DEFAULTS,
        )

        self.assertNotEqual(returncode, 0)
        self.assertIn("tailscale up failed for personal-1", output)
        self.assertEqual(self.verify_calls(), [])

    def test_already_running_over_tailscale_skips_join_verify_and_reminder(self):
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({"100.64.0.10": "Running"})

        result = self.keel("configure", "personal-1", env=self.join_env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("ansible-playbook")), 1)
        self.assertEqual(self.join_calls(), [])
        self.assertEqual(self.verify_calls(), [])
        self.assertNotIn("keel plan && keel apply", result.stdout)

    def test_fresh_node_runs_paseo_second_pass_after_tailscale_ssh_verify(self):
        self.enable_tailscale_join({"personal-1": "100.64.0.10"})

        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
            input_bytes=ACCEPT_GIT_PROMPT_DEFAULTS,
        )

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        first, second = playbooks
        self.assertEqual(second["args"][:3], first["args"][:3])
        self.assertEqual(
            second["args"][3:],
            ["--limit", "personal-1", "--tags", "paseo"],
        )
        self.assertEqual(second["ansible_config"], first["ansible_config"])
        self.assertFalse(second["has_encryption"])
        self.assertFalse(second["has_bws_token"])

        all_calls = self.all_calls()
        playbook_indices = [
            index for index, call in enumerate(all_calls)
            if call["command"] == "ansible-playbook"
        ]
        join_indices = [
            index for index, call in enumerate(all_calls)
            if call["command"] == "ssh"
            and "tailscale" in call["args"]
            and "up" in call["args"]
        ]
        verify_indices = [
            index for index, call in enumerate(all_calls)
            if call["command"] == "ssh" and call["args"][-1:] == ["true"]
        ]
        self.assertLess(playbook_indices[0], join_indices[0])
        self.assertLess(join_indices[0], verify_indices[0])
        self.assertLess(verify_indices[0], playbook_indices[1])

    def test_second_pass_limits_to_joining_nodes_with_paseo_enabled(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-2:
                paseo: false
            """))
        self.write_remote_states({
            "198.51.100.10": "NeedsLogin",
            "198.51.100.11": "NeedsLogin",
        })
        self.enable_tailscale_join({
            "personal-1": "100.64.0.10",
            "personal-2": "100.64.0.11",
        })

        returncode, output = self.run_pty("configure", env=self.join_env)

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["--limit", "personal-1", "--tags", "paseo"],
        )

    def test_second_pass_joins_multiple_newly_joined_nodes_in_limit(self):
        (self.scratch / "keel.yaml").write_text("defaults: {}\n")
        self.write_remote_states({
            "198.51.100.10": "NeedsLogin",
            "198.51.100.11": "NeedsLogin",
        })
        self.enable_tailscale_join({
            "personal-1": "100.64.0.10",
            "personal-2": "100.64.0.11",
        })

        returncode, output = self.run_pty("configure", env=self.join_env)

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["--limit", "personal-1,personal-2", "--tags", "paseo"],
        )

    def test_second_pass_skips_nodes_already_on_tailscale(self):
        (self.scratch / "keel.yaml").write_text("defaults: {}\n")
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({
            "100.64.0.10": "Running",
            "198.51.100.11": "NeedsLogin",
        })
        self.enable_tailscale_join({"personal-2": "100.64.0.11"})

        returncode, output = self.run_pty("configure", env=self.join_env)

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["--limit", "personal-2", "--tags", "paseo"],
        )

    def test_joining_node_with_paseo_disabled_skips_second_pass(self):
        (self.scratch / "keel.yaml").write_text(
            "defaults:\n  paseo: false\n"
        )
        self.enable_tailscale_join({"personal-1": "100.64.0.10"})

        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
        )

        self.assertEqual(returncode, 0, output)
        self.assertEqual(len(self.calls("ansible-playbook")), 1)
        self.assertIn("keel plan && keel apply", output)

    def test_second_pass_keeps_upgrade_var_and_drops_caller_tags_and_limit(self):
        (self.scratch / "keel.yaml").write_text("defaults: {}\n")
        self.enable_tailscale_join({"personal-1": "100.64.0.10"})

        returncode, output = self.run_pty(
            "configure", "--upgrade", "maple", "personal-1",
            "--", "--tags", "base", "--limit", "all",
            env=self.join_env,
        )

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[0]["args"][3:],
            ["-e", "keel_maple_upgrade=true", "--tags", "base", "--limit", "all"],
        )
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["-e", "keel_maple_upgrade=true", "--limit", "personal-1", "--tags", "paseo"],
        )

    def test_failed_second_pass_exits_nonzero_and_removes_inventory(self):
        (self.scratch / "keel.yaml").write_text("defaults: {}\n")
        self.enable_tailscale_join({"personal-1": "100.64.0.10"})
        (self.scratch / "ansible-exit.txt").write_text("0\n2\n")

        returncode, output = self.run_pty(
            "configure", "personal-1", env=self.join_env,
        )

        self.assertEqual(returncode, 2, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        inventory = Path(playbooks[1]["args"][playbooks[1]["args"].index("-i") + 1])
        self.assertFalse(inventory.exists())
        self.assertFalse(inventory.parent.exists())
        self.assertNotIn("keel plan && keel apply", output)


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class HindsightTests(ConfigureTestCase):
    LLM_KEY = "fixture-maple-llm-key"

    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
            self.peer("personal-2", ["100.64.0.11"]),
        ])
        self.write_remote_states({
            "100.64.0.10": "Running",
            "100.64.0.11": "Running",
        })
        (self.scratch / "keel.yaml").write_text("defaults:\n  hindsight: true\n")
        self.join_env = {
            "KEEL_TAILSCALE_JOIN_TIMEOUT": "0",
            "KEEL_TAILSCALE_JOIN_INTERVAL": "0",
        }

    def write_llm_keys(self, *values):
        (self.scratch / "bws-extra-secrets.json").write_text(json.dumps([
            {"key": "hindsight_llm_api_key", "value": value} for value in values
        ]))

    def assert_key_only_in_ansible_env(self):
        ansible = self.ansible_call()
        self.assertEqual(ansible["hindsight_llm_api_key"], self.LLM_KEY)
        self.assertNotIn(self.LLM_KEY, json.dumps(ansible["args"]))
        self.assertNotIn(self.LLM_KEY, (self.scratch / "inventory.json").read_text())
        for call in self.all_calls():
            if call["command"] != "ansible-playbook":
                self.assertIsNone(call["hindsight_llm_api_key"], call)
                self.assertNotIn(self.LLM_KEY, json.dumps(call["args"]))

    def test_primary_run_passes_the_llm_key_only_to_ansible(self):
        self.write_llm_keys(self.LLM_KEY)

        result = self.keel("configure")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_key_only_in_ansible_env()
        # One Bitwarden read, so one YubiKey touch.
        self.assertEqual(len(self.calls("bws")), 1)
        self.assertEqual(len(self.calls("age")), 1)
        self.assertNotIn(self.LLM_KEY, result.stdout + result.stderr)

    def test_debug_trace_does_not_leak_the_llm_key(self):
        self.write_llm_keys(self.LLM_KEY)

        result = self.keel("configure", "personal-1", env={"DEBUG": "1"})

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.LLM_KEY, result.stdout + result.stderr)
        self.assertEqual(self.ansible_call()["hindsight_llm_api_key"], self.LLM_KEY)

    def test_missing_or_duplicate_llm_key_fails_before_ansible(self):
        cases = [
            ((), "bws lists no secret named hindsight_llm_api_key"),
            ((self.LLM_KEY, "other"), "bws lists 2 secrets named hindsight_llm_api_key"),
            (("",), "hindsight_llm_api_key is empty in Bitwarden"),
        ]
        for values, message in cases:
            with self.subTest(message=message):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                self.write_llm_keys(*values)

                result = self.keel("configure", "personal-1")

                self.assert_fails(result, message)
                self.assertEqual(self.calls("ansible-playbook"), [])

    def test_hindsight_off_or_worker_only_runs_need_no_llm_key(self):
        for keel_yaml, args in (
            ("defaults: {}\n", ("configure",)),
            ("defaults:\n  hindsight: true\n", ("configure", "personal-2")),
        ):
            with self.subTest(keel_yaml=keel_yaml, args=args):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                (self.scratch / "keel.yaml").write_text(keel_yaml)

                result = self.keel(*args)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIsNone(self.ansible_call()["hindsight_llm_api_key"])

    def test_parse_only_primary_run_needs_no_llm_key(self):
        result = self.keel("configure", "--", "--syntax-check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.ansible_call()["hindsight_llm_api_key"])

    def test_single_worker_run_adds_the_primary_for_lookups_only(self):
        result = self.keel("configure", "personal-2", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        inventory = self.inventory()["all"]
        self.assertEqual(set(inventory["hosts"]), {"personal-1", "personal-2"})
        self.assertEqual(inventory["hosts"]["personal-1"]["ansible_host"], "100.64.0.10")
        self.assertEqual(inventory["hosts"]["personal-1"]["keel_node_role"], "primary")
        self.assertEqual(
            inventory["children"], {"keel_targets": {"hosts": {"personal-2": {}}}}
        )

    def test_single_worker_run_without_hindsight_leaves_the_primary_out(self):
        (self.scratch / "keel.yaml").write_text("defaults: {}\n")

        result = self.keel("configure", "personal-2", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(self.inventory()["all"]["hosts"]), {"personal-2"})

    def test_fresh_fleet_runs_one_combined_post_join_pass_with_the_key(self):
        self.write_llm_keys(self.LLM_KEY)
        self.write_local_tailscale([])
        self.write_remote_states({
            "198.51.100.10": "NeedsLogin",
            "198.51.100.11": "NeedsLogin",
        })
        (self.scratch / "join-updates-tailscale.txt").write_text("")
        (self.scratch / "join-ips.json").write_text(json.dumps({
            "personal-1": "100.64.0.10", "personal-2": "100.64.0.11",
        }))

        returncode, output = self.run_pty("configure", env=self.join_env)

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["--limit", "personal-1,personal-2", "--tags", "paseo,hindsight"],
        )
        self.assertEqual(playbooks[1]["hindsight_llm_api_key"], self.LLM_KEY)
        self.assertNotIn(self.LLM_KEY, output)

    def test_new_primary_reruns_hindsight_on_workers_already_joined(self):
        (self.scratch / "keel.yaml").write_text(
            "defaults:\n  hindsight: true\n  paseo: false\n"
        )
        self.write_llm_keys(self.LLM_KEY)
        self.write_local_tailscale([self.peer("personal-2", ["100.64.0.11"])])
        self.write_remote_states({
            "198.51.100.10": "NeedsLogin",
            "100.64.0.11": "Running",
        })
        (self.scratch / "join-updates-tailscale.txt").write_text("")
        (self.scratch / "join-ips.json").write_text(json.dumps({
            "personal-1": "100.64.0.10",
        }))

        returncode, output = self.run_pty("configure", env=self.join_env)

        self.assertEqual(returncode, 0, output)
        playbooks = self.calls("ansible-playbook")
        self.assertEqual(len(playbooks), 2, playbooks)
        self.assertEqual(
            playbooks[1]["args"][3:],
            ["--limit", "personal-1,personal-2", "--tags", "hindsight"],
        )


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class ModeTests(ConfigureTestCase):
    def test_check_flag_skips_post_playbook_steps(self):
        for flag in ("--check", "-C"):
            with self.subTest(flag=flag):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(
                    "configure", "--bootstrap", "--", flag, "--diff"
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                args = self.ansible_call()["args"]
                self.assertIn(flag, args)
                self.assertIn("--diff", args)
                self.assertEqual(self.calls("ssh"), [])
                self.assertNotIn("keel plan && keel apply", result.stdout)

    def test_bundled_check_and_diff_skips_post_playbook_steps(self):
        result = self.keel("configure", "--bootstrap", "--", "-CD")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-CD", self.ansible_call()["args"])
        self.assertEqual(self.calls("ssh"), [])
        self.assertNotIn("keel plan && keel apply", result.stdout)

    def test_parse_and_list_modes_skip_post_playbook_steps(self):
        for flag in ("--syntax-check", "--list-hosts", "--list-tasks",
                     "--list-tags"):
            with self.subTest(flag=flag):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel("configure", "--bootstrap", "--", flag)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(flag, self.ansible_call()["args"])
                self.assertEqual(self.calls("ssh"), [])
                self.assertNotIn("keel plan && keel apply", result.stdout)

    def test_value_taking_short_flag_bundle_does_not_count_as_check(self):
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({
            "198.51.100.10": "Running",
            "100.64.0.10": "Running",
        })

        result = self.keel(
            "configure", "personal-1", "--bootstrap", "--", "-eCOLOR=1"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-eCOLOR=1", self.ansible_call()["args"])
        self.assertTrue(self.calls("ssh"))
        self.assertIn("keel plan && keel apply", result.stdout)

    def test_invalid_poll_settings_fail_before_ansible(self):
        result = self.keel(
            "configure", "--bootstrap",
            env={"KEEL_TAILSCALE_JOIN_TIMEOUT": "soon"},
        )

        self.assert_fails(
            result, "KEEL_TAILSCALE_JOIN_TIMEOUT must be a non-negative integer"
        )
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_bootstrap_forces_public_ip_even_when_tailscale_is_online(self):
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({
            "198.51.100.10": "Running",
            "100.64.0.10": "Running",
        })

        result = self.keel("configure", "personal-1", "--bootstrap")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("ansible-playbook")), 1)
        self.assertEqual(
            self.host("personal-1")["ansible_host"], "198.51.100.10"
        )
        verify = [
            call for call in self.calls("ssh")
            if call["args"][-1:] == ["true"]
        ]
        self.assertEqual(len(verify), 1, verify)
        self.assertIn("root@100.64.0.10", verify[0]["args"])
        self.assertIn(
            "keel: verified SSH to personal-1 over Tailscale (100.64.0.10)",
            result.stdout,
        )
        self.assertIn("keel plan && keel apply", result.stdout)

    def test_pure_tailscale_rerun_uses_the_tailscale_ip(self):
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])
        self.write_remote_states({"100.64.0.10": "Running"})

        result = self.keel("configure", "personal-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.host("personal-1")["ansible_host"], "100.64.0.10"
        )
        self.assertNotIn("falling back", result.stderr)
        self.assertNotIn("keel plan && keel apply", result.stdout)

    def test_bootstrap_inventory_uses_public_ip_and_root_keys(self):
        self.write_remote_states({"198.51.100.10": "Running"})
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
        ])

        result = self.keel("configure", "personal-1", "--bootstrap")

        self.assertEqual(result.returncode, 0, result.stderr)
        common = self.host("personal-1")["ansible_ssh_common_args"]
        self.assertEqual(
            shlex.split(common),
            [
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/root/alex.pub",
            ],
        )


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class UpgradeTests(ConfigureTestCase):
    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
            self.peer("personal-2", ["100.64.0.11"]),
        ])

    def assert_upgrade_extra_var(self, *arguments):
        result = self.keel("configure", *arguments, "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.ansible_call()["args"]
        upgrade_at = args.index("-e")
        self.assertEqual(
            args[upgrade_at + 1:upgrade_at + 3],
            ["keel_maple_upgrade=true", "--check"],
        )
        self.assertEqual(args.count("-e"), 1)
        return result

    def test_upgrade_maple_passes_the_extra_var_for_the_whole_fleet(self):
        self.assert_upgrade_extra_var("--upgrade", "maple")
        self.assertEqual(
            set(self.inventory()["all"]["hosts"]),
            {"personal-1", "personal-2"},
        )

    def test_upgrade_maple_passes_the_extra_var_for_one_node(self):
        self.assert_upgrade_extra_var("--upgrade", "maple", "personal-1")
        self.assertEqual(
            set(self.inventory()["all"]["hosts"]), {"personal-1"},
        )

    def test_upgrade_maple_is_repeatable_without_duplicate_vars(self):
        self.assert_upgrade_extra_var(
            "--upgrade", "maple", "--upgrade", "maple"
        )

    def test_upgrade_rejects_any_component_but_maple(self):
        for component in ("paseo", "claude", ""):
            with self.subTest(component=component or "<empty>"):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel("configure", "--upgrade", component)

                if component:
                    self.assert_fails(
                        result, "keel configure --upgrade accepts only: maple"
                    )
                else:
                    self.assert_fails(result, "--upgrade needs a value")
                self.assertEqual(self.calls("ansible-playbook"), [])


class KeySyncTests(ConfigureTestCase):
    """The inventory carries the fleet's keys, and a bad fleet stops the run.

    Key validation needs a real ssh-keygen, the same binary `keel init` uses
    to check a key file.
    """

    ROOT_KEY_ALPHA = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGR8iRDiPApHwnPHbHcqwgDkumS1eQMC10k9B/c+nYBt"
        " fixture-b@example\n"
    )
    ROOT_KEY_ZULU = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKdFuX1NdiFrDgyRYo4fZ8So22+AEtGsHic/IZ3ucG62"
        " fixture-c@example\n"
    )
    AGENT_KEY_ZULU = (
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAaoWZiZzzSuWsVweTNDmj6R0od47xTU2cb1/VU3Y07K"
        " fixture-d@example\n"
    )

    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
            self.peer("personal-2", ["100.64.0.11"]),
        ])

    def test_key_lists_are_sorted_by_file_name_for_every_host(self):
        self.write_key("keys/root/alpha.pub", self.ROOT_KEY_ALPHA)
        self.write_key("keys/root/zulu.pub", self.ROOT_KEY_ZULU)
        self.write_key("keys/agent/zulu.pub", self.AGENT_KEY_ZULU)

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("personal-1", "personal-2"):
            host = self.host(name)
            self.assertEqual(
                host["keel_root_ssh_public_keys"],
                [FLEET_KEY.strip(),
                 self.ROOT_KEY_ALPHA.strip(),
                 self.ROOT_KEY_ZULU.strip()],
            )
            self.assertEqual(
                host["keel_agent_ssh_public_keys"],
                [FLEET_KEY.strip(), self.AGENT_KEY_ZULU.strip()],
            )

    def test_key_file_without_a_trailing_newline_stays_its_own_entry(self):
        # `pbpaste > aaron.pub` writes no trailing newline; the first key must
        # not merge with the next file's line in the inventory.
        (self.scratch / "keys/root/alex.pub").unlink()
        self.write_key("keys/root/aaron.pub", self.ROOT_KEY_ALPHA.rstrip("\n"))
        self.write_key("keys/root/zulu.pub", self.ROOT_KEY_ZULU)

        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("personal-1", "personal-2"):
            self.assertEqual(
                self.host(name)["keel_root_ssh_public_keys"],
                [self.ROOT_KEY_ALPHA.strip(), self.ROOT_KEY_ZULU.strip()],
            )

    def test_missing_keys_folder_fails_before_ansible(self):
        shutil.rmtree(self.scratch / "keys/root")

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "no keys/root directory")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_empty_root_keys_fails_before_ansible(self):
        (self.scratch / "keys/root/alex.pub").unlink()

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "keys/root")
        self.assert_fails(result, "holds no public keys")
        self.assertEqual(self.calls("ansible-playbook"), [])
        self.assertFalse((self.scratch / "inventory.json").exists())

    def test_empty_agent_keys_fails_before_ansible(self):
        (self.scratch / "keys/agent/alex.pub").unlink()

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "keys/agent")
        self.assert_fails(result, "holds no public keys")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_private_key_file_fails_before_ansible(self):
        (self.scratch / "keys/root/alex.pub").write_text(
            "-----BEGIN OPENSSH PRIVATE KEY-----\nMATERIAL\n-----END OPENSSH PRIVATE KEY-----\n"
        )

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "holds a private key")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_multi_line_key_file_fails_before_ansible(self):
        self.write_key(
            "keys/root/alex.pub", self.ROOT_KEY_ALPHA + self.ROOT_KEY_ZULU
        )

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "holds 2 key lines")
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_non_key_file_fails_before_ansible(self):
        self.write_key("keys/agent/alex.pub", "not a key\n")

        result = self.keel("configure", "--", "--check")

        self.assert_fails(result, "is not an OpenSSH public key")
        self.assertEqual(self.calls("ansible-playbook"), [])


@unittest.skipUnless(REAL_JQ, "keel configure needs a real jq")
class FleetConfigPromptTests(ConfigureTestCase):
    def setUp(self):
        super().setUp()
        self.write_local_tailscale([
            self.peer("personal-1", ["100.64.0.10"]),
            self.peer("personal-2", ["100.64.0.11"]),
        ])

    def test_without_a_terminal_writes_nothing_and_uses_defaults(self):
        result = self.keel("configure", "--", "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.scratch / "keel.yaml").exists())
        first = self.host("personal-1")
        self.assertEqual(first["keel_git_name"], "")
        self.assertEqual(first["keel_git_email"], "")
        self.assertFalse(first["keel_enable_git_signing"])

    def test_a_check_run_neither_prompts_nor_writes_keel_yaml(self):
        for flag in ("--check", "-C"):
            with self.subTest(flag=flag):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                returncode, output = self.run_pty("configure", "--", flag)

                self.assertEqual(returncode, 0, output)
                self.assertNotIn("Git name", output)
                self.assertFalse((self.scratch / "keel.yaml").exists())
                first = self.host("personal-1")
                self.assertEqual(first["keel_git_name"], "")
                self.assertEqual(first["keel_git_email"], "")
                self.assertFalse(first["keel_enable_git_signing"])

    def test_an_un_onboarded_fleet_dies_before_prompting_or_writing(self):
        not_a_fleet = self.scratch / "not-a-fleet"
        not_a_fleet.mkdir()

        returncode, output = self.run_pty(
            "configure", "--fleet", str(not_a_fleet),
        )

        self.assertNotEqual(returncode, 0)
        self.assertIn("fleet not-a-fleet needs onboarding", output)
        self.assertNotIn("Git name", output)
        self.assertFalse((not_a_fleet / "keel.yaml").exists())

    def test_a_missing_fleet_directory_dies_before_prompting(self):
        returncode, output = self.run_pty(
            "configure", "--fleet", str(self.scratch / "missing"),
        )

        self.assertNotEqual(returncode, 0)
        self.assertIn("no fleet directory at", output)
        self.assertNotIn("Git name", output)

    def test_malformed_kache_bucket_dies_before_prompting(self):
        self.write_kache_bucket({"name": "personal-kache"})

        returncode, output = self.run_pty("configure")

        self.assertNotEqual(returncode, 0)
        self.assertIn("kache_bucket output", output)
        self.assertNotIn("Git name", output)
        self.assertFalse((self.scratch / "keel.yaml").exists())
        self.assertEqual(self.calls("ansible-playbook"), [])

    def test_a_terminal_prompts_writes_keel_yaml_and_uses_it(self):
        returncode, output = self.run_pty(
            "configure",
            input_bytes=b"Alex\nalex@example.com\ny\n",
        )

        self.assertEqual(returncode, 0, output)
        self.assertIn("keel: wrote", output)
        written = (self.scratch / "keel.yaml").read_text()
        self.assertEqual(
            yaml.safe_load(written),
            {"defaults": {
                "git_name": "Alex",
                "git_email": "alex@example.com",
                "git_signing": True,
            }},
        )
        first = self.host("personal-1")
        self.assertEqual(first["keel_git_name"], "Alex")
        self.assertEqual(first["keel_git_email"], "alex@example.com")
        self.assertTrue(first["keel_enable_git_signing"])

    def test_an_existing_keel_yaml_is_neither_overwritten_nor_prompted_about(self):
        sentinel = "defaults:\n  git_name: Original\n"
        (self.scratch / "keel.yaml").write_text(sentinel)

        returncode, output = self.run_pty(
            "configure",
        )

        self.assertEqual(returncode, 0, output)
        self.assertNotIn("Git name", output)
        self.assertEqual((self.scratch / "keel.yaml").read_text(), sentinel)
        self.assertEqual(self.host("personal-1")["keel_git_name"], "Original")


if __name__ == "__main__":
    unittest.main()
