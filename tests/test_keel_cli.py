"""keel's subcommands against stub tofu, curl, ssh, tailscale, jq, age,
age-plugin-yubikey, bws, and ansible-playbook, so no Nix or network is needed.

The ssh lookups need a real jq to read the nodes JSON, and the init tests
check key files with a real ssh-keygen; those tests skip when the tool is
missing from PATH.
"""

import json
import os
import platform
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

import yaml

from tests.pty_support import run_pty

ROOT = Path(__file__).resolve().parents[1]
KEEL = ROOT / "keel/bin/keel"
IP_URL = "https://ip.example.invalid"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return str(binary.resolve())
    return shutil.which(name)


REAL_JQ = real_tool("jq")
REAL_SSH_KEYGEN = shutil.which("ssh-keygen")

# Each stub appends its arguments, and the bootstrap CIDR it saw, to calls.jsonl.
# tofu answers "output -json nodes" from nodes.json; curl answers from ip.txt
# and fails like curl -f when it's missing.
RECORD_CALL = """\
import json, os, sys
from pathlib import Path
scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
call = {"command": Path(sys.argv[0]).name, "args": sys.argv[1:],
        "bootstrap_ssh_cidr": os.environ.get("TF_VAR_bootstrap_ssh_cidr"),
        "has_encryption": "TF_ENCRYPTION" in os.environ,
        "term": os.environ.get("TERM")}
with open(scratch / "calls.jsonl", "a") as log:
    log.write(json.dumps(call) + "\\n")
"""
STUBS = {
    "tofu": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["version"]:
            print("OpenTofu v0.0.0-stub")
        if sys.argv[2:] == ["output", "-json", "nodes"]:
            nodes = scratch / "nodes.json"
            if not nodes.exists():
                sys.exit("No outputs found")
            print(nodes.read_text())
        """),
    # The secrets tests exercise jq's actual validation and encryption config.
    "jq": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("jq-0.0-stub")
        else:
            sys.stdin.read()
            if sys.argv[1] == "-ec":
                print(json.dumps("fixture state passphrase"))
            elif sys.argv[1] == "-nc":
                print("{}")
        """),
    "age": RECORD_CALL + textwrap.dedent("""\
        import base64
        if sys.argv[1:] == ["--version"]:
            print("age-0.0-stub")
        elif sys.argv[1] == "--encrypt":
            output = Path(sys.argv[sys.argv.index("-o") + 1])
            recipient = sys.argv[sys.argv.index("-r") + 1]
            output.write_text(recipient + "\\n" + base64.b64encode(sys.stdin.buffer.read()).decode())
        elif sys.argv[1] == "--decrypt":
            print("fixture token")
        """),
    "age-plugin-yubikey": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("age-plugin-yubikey-0.0-stub")
        elif sys.argv[1:] == ["--identity"]:
            listing = scratch / "yubikeys.txt"
            if listing.exists():
                sys.stdout.write(listing.read_text())
        """),
    "bws": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("bws-0.0-stub")
        else:
            print(json.dumps([{"key": "tofu_state_passphrase",
                               "value": "fixture state passphrase"}]))
        """),
    "ansible-playbook": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("ansible-playbook 0.0.0-stub")
        """),
    "curl": RECORD_CALL + textwrap.dedent("""\
        response = scratch / "ip.txt"
        if not response.exists():
            sys.exit(22)
        sys.stdout.write(response.read_text())
        """),
    "ssh": RECORD_CALL,
    "tailscale": RECORD_CALL + textwrap.dedent("""\
        exit_code = scratch / "tailscale-exit.txt"
        if exit_code.exists():
            sys.exit(int(exit_code.read_text().strip()))
        status = scratch / "tailscale-status.json"
        if not status.exists():
            sys.exit(1)
        sys.stdout.write(status.read_text())
        """),
    "ssh-add": RECORD_CALL + textwrap.dedent("""\
        keys = scratch / "ssh-add.txt"
        if not keys.exists():
            sys.exit(1)
        sys.stdout.write(keys.read_text())
        """),
}

NODES = {
    "builder-1": {"public_ip": "198.51.100.10", "exec_user": "w3irdrobot"},
    "booting": {"public_ip": None, "exec_user": "w3irdrobot"},
    "no-user": {"public_ip": "198.51.100.11"},
}

COMMANDS = (
    "init", "onboard", "plan", "apply", "configure", "verify", "destroy",
    "output", "ssh", "view", "version",
)

# keel refuses to run when any keel-tools binary is missing.
PINNED_TOOLS = (
    "tofu",
    "jq",
    "age",
    "age-plugin-yubikey",
    "bws",
    "ansible-playbook",
    "python3",
)

TEMPLATE_FLEET = ROOT / "keel/templates/aws-fleet"
# The per-node fields keel ssh reads now and Ansible inventory will read later.
NODE_FIELDS = (
    "instance_id",
    "public_ip",
    "private_ip",
    "admin_user",
    "exec_user",
    "data_device_name",
    "data_volume_id",
)


class KeelTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name) / "personal"
        self.scratch.mkdir()
        self.tools = self.scratch / "tools"
        bin_dir = self.scratch / "bin"
        (self.tools / "bin").mkdir(parents=True)
        bin_dir.mkdir()
        for name in PINNED_TOOLS:
            self.write_pinned_tool(name)
        self.write_stub(bin_dir / "curl", "curl")
        self.write_stub(bin_dir / "ssh", "ssh")
        self.write_stub(bin_dir / "tailscale", "tailscale")
        self.write_stub(bin_dir / "ssh-add", "ssh-add")
        self.bin_dir = bin_dir
        self.keel_bin = KEEL
        # Most commands run in a directory that already holds a fleet. The
        # scaffolding tests remove this and start empty.
        (self.scratch / "main.tf").write_text("# existing fleet\n")
        self.environment = {
            "HOME": str(self.scratch),
            "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "KEEL_TOOLS": str(self.tools),
            "KEEL_IP_URL": IP_URL,
            "KEEL_TEST_SCRATCH": str(self.scratch),
        }
        self.state = self.scratch / ".local/state/keel"
        self.onboard_stub_fleet("personal")

    def onboard_stub_fleet(self, name):
        for file in (self.state / f"tokens/{name}.age",
                     self.state / f"identities/{name}.txt"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture")

    def write_stub(self, path, name):
        path.write_text(f"#!{sys.executable}\n" + STUBS[name])
        path.chmod(0o755)

    def write_pinned_tool(self, name):
        """Stub a pinned tool, except python3, which runs the test's own."""
        path = self.tools / f"bin/{name}"
        if name == "python3":
            path.symlink_to(sys.executable)
        else:
            self.write_stub(path, name)

    def use_real_jq(self):
        jq = self.tools / "bin/jq"
        jq.unlink()
        jq.symlink_to(REAL_JQ)

    def keel(self, *args):
        # Run from the scratch directory, standing in for a fleet directory.
        return subprocess.run([str(self.keel_bin), *args], env=self.environment,
                              cwd=self.scratch, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)

    def run_pty(self, *args, input_bytes=b"", cwd=None):
        return run_pty(
            [self.keel_bin, *args],
            cwd=self.scratch if cwd is None else cwd,
            env=self.environment,
            input_bytes=input_bytes,
        )

    def calls(self, command):
        log = self.scratch / "calls.jsonl"
        if not log.exists():
            return []
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        return [call for call in calls if call["command"] == command]

    def only_call(self, command):
        calls = self.calls(command)
        self.assertEqual(len(calls), 1, calls)
        return calls[0]

    def assert_fails(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)


class HelpTests(KeelTestCase):
    def test_help_lists_every_command(self):
        for flag in ("help", "--help", "-h"):
            with self.subTest(flag=flag):
                result = self.keel(flag)

                self.assertEqual(result.returncode, 0, result.stderr)
                for command in COMMANDS:
                    self.assertIn(f"  {command} ", result.stdout)
                self.assertIn("--bootstrap-ssh", result.stdout)
                self.assertIn("--ssh-cidr", result.stdout)
                self.assertIn("--user", result.stdout)
                self.assertIn("--bootstrap]", result.stdout)
                self.assertIn("configure [--fleet <dir>] [--bootstrap] [--upgrade maple]", result.stdout)

    def test_help_examples_follow_the_one_command_flow(self):
        result = self.keel("--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        examples = result.stdout[result.stdout.index("Examples:"):]
        self.assertIn("  keel init\n", examples)
        self.assertLess(examples.index("keel init"), examples.index("keel plan"))
        self.assertLess(examples.index("keel plan"), examples.index("keel configure"))
        self.assertNotIn("keel onboard", examples)

    def test_help_works_without_the_tools(self):
        shutil.rmtree(self.tools)

        result = self.keel("--help")

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_command_prints_usage_for_help_without_the_tools(self):
        shutil.rmtree(self.tools)
        self.tools.mkdir()

        for command in COMMANDS:
            for flag in ("--help", "-h"):
                with self.subTest(command=command, flag=flag):
                    result = self.keel(command, flag)

                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("Usage: keel", result.stdout)

    def test_help_wins_over_arguments_the_command_would_reject(self):
        result = self.keel("destroy", "-auto-approve", "--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage: keel", result.stdout)
        self.assertEqual(self.calls("tofu"), [])

    def test_no_command_prints_usage_and_fails(self):
        result = self.keel()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Usage: keel", result.stderr)

    def test_an_unknown_command_fails(self):
        result = self.keel("provision")

        self.assert_fails(result, "unknown command: provision")
        self.assertEqual(self.calls("tofu"), [])


class ToolsTests(KeelTestCase):
    def test_missing_tools_print_the_nix_build_command(self):
        shutil.rmtree(self.tools)

        result = self.keel("init")

        self.assert_fails(result, f"tools missing at {self.tools}")
        self.assertIn(f"nix build {ROOT}#keel-tools --out-link {self.tools}", result.stderr)

    def test_a_missing_binary_alone_counts_as_missing_tools(self):
        for name in PINNED_TOOLS:
            with self.subTest(binary=name):
                (self.tools / f"bin/{name}").unlink()

                result = self.keel("version")

                self.assert_fails(result, "tools missing")
                self.assertIn(
                    f"nix build {ROOT}#keel-tools --out-link {self.tools}",
                    result.stderr,
                )
                self.write_pinned_tool(name)

    def test_version_prints_every_pinned_tools_version(self):
        result = self.keel("version")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "OpenTofu v0.0.0-stub",
            "jq-0.0-stub",
            "age-0.0-stub",
            "age-plugin-yubikey-0.0-stub",
            "bws-0.0-stub",
            "ansible-playbook 0.0.0-stub",
            f"Python {platform.python_version()}",
        ])


class TofuCommandTests(KeelTestCase):
    def test_commands_default_to_the_current_directory(self):
        for command in ("init", "plan", "destroy", "output"):
            with self.subTest(command=command):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(command)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.only_call("tofu")["args"][0], "-chdir=.")

    def test_init_and_output_pass_extra_arguments_to_tofu(self):
        for command in ("init", "output"):
            with self.subTest(command=command):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(command, "--", "-input=false")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.only_call("tofu")["args"],
                                 ["-chdir=.", command, "-input=false"])

    def test_init_with_tf_files_only_runs_tofu_init(self):
        result = self.keel("init")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"], ["-chdir=.", "init"])
        self.assertFalse((self.scratch / "terraform.tfvars").exists())
        self.assertFalse((self.scratch / "keys").exists())
        self.assertFalse((self.scratch / ".gitignore").exists())

    def test_init_scaffolding_flags_with_tf_files_are_usage_errors(self):
        for flag, value in (
            ("--name", "personal"),
            ("--region", "us-west-2"),
            ("--instance-type", "t3.small"),
            ("--key-name", "alex"),
            ("--root-key", "r.pub"),
            ("--agent-key", "a.pub"),
            ("--ref", "abc123"),
        ):
            with self.subTest(flag=flag):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel("init", flag, value)

                self.assert_fails(result, "scaffolding flags")
                self.assertEqual(self.calls("tofu"), [])

    def test_fleet_option_points_commands_at_another_directory(self):
        fleet = self.scratch / "fleets/personal"
        fleet.mkdir(parents=True)
        (fleet / "main.tf").write_text("# existing fleet\n")
        (fleet / "tfplan").write_text("saved plan")

        for command in ("init", "plan", "apply", "destroy", "output"):
            with self.subTest(command=command):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(command, "--fleet", str(fleet))

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.only_call("tofu")["args"][0], f"-chdir={fleet}")

    def test_plan_saves_tfplan(self):
        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=.", "plan", "-out=tfplan"])

    def test_plan_passes_extra_arguments_after_the_plan_path(self):
        result = self.keel("plan", "--", "-input=false")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=.", "plan", "-out=tfplan", "-input=false"])

    def test_apply_runs_the_saved_plan(self):
        (self.scratch / "tfplan").write_text("saved plan")

        result = self.keel("apply")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"], ["-chdir=.", "apply", "tfplan"])

    def test_apply_passes_extra_arguments_before_the_plan(self):
        (self.scratch / "tfplan").write_text("saved plan")

        result = self.keel("apply", "--", "-input=false")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=.", "apply", "-input=false", "tfplan"])

    def test_apply_without_a_saved_plan_fails_without_running_tofu(self):
        result = self.keel("apply")

        self.assert_fails(result, "run keel plan first")
        self.assertEqual(self.calls("tofu"), [])

    def test_help_after_the_separator_goes_to_tofu(self):
        result = self.keel("plan", "--", "--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Usage: keel", result.stdout)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=.", "plan", "-out=tfplan", "--help"])

    def test_fleet_needs_a_value(self):
        result = self.keel("plan", "--fleet")

        self.assert_fails(result, "--fleet needs a value")
        self.assertEqual(self.calls("tofu"), [])

    def test_a_positional_fleet_argument_is_rejected(self):
        result = self.keel("plan", "fleets/personal")

        self.assert_fails(result, "unexpected argument for keel plan: fleets/personal")
        self.assertEqual(self.calls("tofu"), [])

    def test_an_argument_outside_the_passthrough_is_rejected(self):
        result = self.keel("destroy", "-auto-approve")

        self.assert_fails(result, "unknown option for keel destroy: -auto-approve")
        self.assertEqual(self.calls("tofu"), [])

    def test_ssh_options_are_rejected_outside_plan(self):
        result = self.keel("init", "--bootstrap-ssh")

        self.assert_fails(result, "keel init doesn't take --bootstrap-ssh")
        self.assertEqual(self.calls("curl"), [])

    def test_user_is_only_for_ssh(self):
        for command in ("plan", "configure"):
            with self.subTest(command=command):
                result = self.keel(command, "--user", "root")

                self.assert_fails(result, f"keel {command} doesn't take --user")

    def test_bootstrap_is_rejected_outside_ssh_and_configure(self):
        for command in ("init", "onboard", "plan", "apply", "destroy", "output", "version"):
            with self.subTest(command=command):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(command, "--bootstrap")

                if command == "version":
                    expected = "keel version takes no arguments"
                else:
                    expected = f"keel {command} doesn't take --bootstrap"
                self.assert_fails(result, expected)
                self.assertEqual(self.calls("tofu"), [])
                self.assertEqual(self.calls("ssh"), [])
                self.assertEqual(self.calls("tailscale"), [])

    def test_upgrade_is_rejected_outside_configure(self):
        for command in ("init", "onboard", "plan", "apply", "destroy", "output", "verify"):
            with self.subTest(command=command):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(command, "--upgrade", "maple")

                self.assert_fails(result, f"keel {command} doesn't take --upgrade")
                self.assertEqual(self.calls("tofu"), [])
                self.assertEqual(self.calls("ssh"), [])


@unittest.skipUnless(
    REAL_SSH_KEYGEN, "keel init checks key files with ssh-keygen; none on PATH"
)
class InitScaffoldTests(KeelTestCase):
    def setUp(self):
        super().setUp()
        (self.scratch / "main.tf").unlink()
        shutil.rmtree(self.state)
        self.generate_keypair("r", "root@example")
        self.generate_keypair("a", "agent@example")
        self.root_key = (self.scratch / "r.pub").read_text().strip()
        self.agent_key = (self.scratch / "a.pub").read_text().strip()
        self.checkout = self.scratch / "checkout"
        (self.checkout / "keel/bin").mkdir(parents=True)
        shutil.copy2(KEEL, self.checkout / "keel/bin/keel")
        shutil.copytree(ROOT / "keel/lib", self.checkout / "keel/lib")
        shutil.copytree(TEMPLATE_FLEET, self.checkout / "keel/templates/aws-fleet")
        self.git("init", "-q")
        self.commit_all("template")
        self.git("branch", "-M", "main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.ref = self.git("rev-parse", "HEAD").strip()
        self.keel_bin = self.checkout / "keel/bin/keel"

    def generate_keypair(self, name, comment):
        """Write a real keypair: <name> is the private half, <name>.pub the public."""
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment,
             "-f", str(self.scratch / name)],
            check=True, stdin=subprocess.DEVNULL,
            capture_output=True, text=True,
        )

    def git(self, *args):
        result = subprocess.run(
            ["git", *args], cwd=self.checkout, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def commit_all(self, message):
        self.git("add", ".")
        self.git(
            "-c", "user.name=Keel Tests",
            "-c", "user.email=keel@example.invalid",
            "commit", "-qm", message,
        )

    def init_args(self, *extra, include_ref=True):
        args = [
            "init",
            "--name", "personal",
            "--root-key", str(self.scratch / "r.pub"),
            "--agent-key", str(self.scratch / "a.pub"),
            "--key-name", "alex",
        ]
        if include_ref:
            args += ["--ref", self.ref]
        return (*args, *extra)

    def init_with_keys(self, root_key_file, agent_key_file, ref=None):
        return (
            "init", "--name", "personal", "--key-name", "alex",
            "--ref", self.ref if ref is None else ref,
            "--root-key", root_key_file, "--agent-key", agent_key_file,
        )

    def assert_no_scaffold(self):
        for name in (
            "main.tf", "variables.tf", "outputs.tf", "versions.tf",
            "terraform.tfvars", ".gitignore", "keys",
        ):
            self.assertFalse((self.scratch / name).exists(), name)

    def commit_unreferenced(self):
        versions = self.checkout / "keel/templates/aws-fleet/versions.tf"
        versions.write_text(versions.read_text() + "\n# unpushed\n")
        self.commit_all("unpushed")
        return self.git("rev-parse", "HEAD").strip()

    def write_yubikey_identity(self):
        (self.scratch / "yubikeys.txt").write_text(
            "#       Serial: 15000001, Slot: 1\n"
            "#         Name: keel\n"
            "#      Created: Sat, 12 Dec 2026 12:00:00 +0000\n"
            "#   PIN policy: Once   (A PIN is required once per session, if set)\n"
            "# Touch policy: Always (A physical touch is required for every decryption)\n"
            "#    Recipient: age1yubikey1qkeelone\n"
            "AGE-PLUGIN-YUBIKEY-1QKEELONE\n"
        )

    def make_existing_fleet(self):
        # An already-onboarded fleet: init runs no tofu-init prompts beyond
        # the Git ones, and onboarding is already done.
        (self.scratch / "main.tf").write_text("# existing fleet\n")
        self.onboard_stub_fleet("personal")

    def read_keel_yaml(self):
        return yaml.safe_load((self.scratch / "keel.yaml").read_text())

    def fleet_config_result(self):
        nodes = self.scratch / "nodes.json"
        nodes.write_text(json.dumps({
            "builder-1": {"public_ip": "198.51.100.10", "exec_user": "agent"},
        }))
        return subprocess.run(
            [sys.executable, str(ROOT / "keel/lib/fleet_config.py"),
             "--fleet", str(self.scratch), "--nodes-file", str(nodes)],
            capture_output=True, text=True,
        )

    def test_flags_only_writes_the_fleet_and_runs_tofu_init(self):
        result = self.keel(*self.init_args())

        self.assertEqual(result.returncode, 0, result.stderr)
        main = (self.scratch / "main.tf").read_text()
        self.assertIn(f"aws-network?ref={self.ref}", main)
        self.assertIn(f"aws-node?ref={self.ref}", main)
        self.assertIn(f"aws-kache-bucket?ref={self.ref}", main)
        self.assertNotIn("@KEEL_REF@", main)
        for name in ("variables.tf", "outputs.tf", "versions.tf"):
            self.assertEqual(
                (self.scratch / name).read_text(),
                (self.checkout / "keel/templates/aws-fleet" / name).read_text(),
            )
        self.assertEqual(
            (self.scratch / "terraform.tfvars").read_text(),
            'fleet_name    = "personal"\n'
            'aws_region    = "us-east-2"\n'
            'instance_type = "t3.medium"\n',
        )
        self.assertEqual(
            (self.scratch / "keys/root/alex.pub").read_text(),
            self.root_key + "\n",
        )
        self.assertEqual(
            (self.scratch / "keys/agent/alex.pub").read_text(),
            self.agent_key + "\n",
        )
        self.assertEqual(
            (self.scratch / ".gitignore").read_text(),
            ".terraform/\ntfplan\nterraform.tfstate.backup\n",
        )
        self.assertEqual(self.only_call("tofu")["args"], ["-chdir=.", "init"])
        self.assertFalse(self.only_call("tofu")["has_encryption"])
        self.assertEqual(
            result.stderr.rstrip().splitlines()[-1],
            "keel: run keel onboard before keel plan",
        )

    def test_scaffolding_loads_encryption_for_an_already_onboarded_fleet(self):
        self.onboard_stub_fleet("personal")

        result = self.keel(*self.init_args())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.only_call("tofu")["has_encryption"])
        self.assertNotIn("run keel onboard before keel plan", result.stderr)

    def test_region_and_instance_type_flags_reach_tfvars(self):
        result = self.keel(
            *self.init_args(
                "--region", "us-west-2", "--instance-type", "t3.small"
            )
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        tfvars = (self.scratch / "terraform.tfvars").read_text()
        self.assertIn('aws_region    = "us-west-2"', tfvars)
        self.assertIn('instance_type = "t3.small"', tfvars)

    def test_ref_defaults_to_the_checkout_head(self):
        result = self.keel(*self.init_args(include_ref=False))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"?ref={self.ref}", (self.scratch / "main.tf").read_text())

    def test_key_name_defaults_to_the_lowercased_login_name(self):
        self.environment["USER"] = "Alex"

        result = self.keel(
            "init", "--name", "personal",
            "--root-key", str(self.scratch / "r.pub"),
            "--agent-key", str(self.scratch / "a.pub"),
            "--ref", self.ref,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.scratch / "keys/root/alex.pub").is_file())
        self.assertTrue((self.scratch / "keys/agent/alex.pub").is_file())

    def test_fleet_option_creates_a_missing_directory(self):
        fleet = self.scratch / "new" / "fleet"

        result = self.keel(
            "init", "--fleet", str(fleet),
            "--root-key", str(self.scratch / "r.pub"),
            "--agent-key", str(self.scratch / "a.pub"),
            "--key-name", "alex", "--ref", self.ref,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((fleet / "main.tf").is_file())
        tfvars = (fleet / "terraform.tfvars").read_text()
        self.assertIn('fleet_name    = "fleet"', tfvars)
        self.assertEqual(
            self.only_call("tofu")["args"], [f"-chdir={fleet}", "init"]
        )

    def test_missing_root_key_without_a_terminal_names_the_flag(self):
        result = self.keel(
            "init", "--name", "personal",
            "--agent-key", str(self.scratch / "a.pub"),
            "--key-name", "alex", "--ref", self.ref,
        )

        self.assert_fails(result, "--root-key")
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_missing_agent_key_without_a_terminal_names_the_flag(self):
        result = self.keel(
            "init", "--name", "personal",
            "--root-key", str(self.scratch / "r.pub"),
            "--key-name", "alex", "--ref", self.ref,
        )

        self.assert_fails(result, "--agent-key")
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_a_private_key_file_is_refused_naming_the_flag(self):
        cases = (
            ("--root-key", "r", "a.pub"),
            ("--agent-key", "r.pub", "a"),
        )
        for flag, root_key, agent_key in cases:
            with self.subTest(flag=flag):
                result = self.keel(*self.init_with_keys(
                    str(self.scratch / root_key), str(self.scratch / agent_key)
                ))

                self.assert_fails(result, flag)
                self.assert_fails(result, "private key")
                self.assert_no_scaffold()
                self.assertEqual(self.calls("tofu"), [])

    def test_a_plain_text_key_file_is_refused_naming_the_flag(self):
        notes = self.scratch / "notes.txt"
        notes.write_text("not a key, just notes\n")

        result = self.keel(
            *self.init_with_keys(str(notes), str(self.scratch / "a.pub"))
        )

        self.assert_fails(result, "--root-key")
        self.assert_fails(result, "not an OpenSSH public key")
        self.assertIn("notes.txt", result.stderr)
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_a_file_with_two_public_keys_is_refused(self):
        two = self.scratch / "two.pub"
        two.write_text((self.scratch / "r.pub").read_text() * 2)

        result = self.keel(
            *self.init_with_keys(str(two), str(self.scratch / "a.pub"))
        )

        self.assert_fails(result, "--root-key")
        self.assert_fails(result, "one public key")
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_a_rejected_key_file_contents_never_reach_the_debug_trace(self):
        private = self.scratch / "r"
        notes = self.scratch / "notes.txt"
        notes.write_text("not a key, just notes\nsecond line\n")
        self.environment["DEBUG"] = "1"

        for key_file in (private, notes):
            with self.subTest(key_file=key_file.name):
                result = self.keel(
                    *self.init_with_keys(
                        str(key_file), str(self.scratch / "a.pub")
                    )
                )

                self.assert_fails(result, "--root-key")
                combined = result.stdout + result.stderr
                for line in key_file.read_text().splitlines():
                    self.assertNotIn(line, combined)
                self.assert_no_scaffold()

    def test_unpushed_ref_is_refused_before_writing(self):
        unpushed = self.commit_unreferenced()

        result = self.keel(
            "init", "--name", "personal",
            "--root-key", str(self.scratch / "r.pub"),
            "--agent-key", str(self.scratch / "a.pub"),
            "--key-name", "alex", "--ref", unpushed,
        )

        self.assert_fails(result, "push")
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_ref_head_pins_the_resolved_commit(self):
        result = self.keel(*self.init_with_keys(
            str(self.scratch / "r.pub"), str(self.scratch / "a.pub"), ref="HEAD"
        ))

        self.assertEqual(result.returncode, 0, result.stderr)
        main = (self.scratch / "main.tf").read_text()
        self.assertEqual(main.count(f"?ref={self.ref}"), 3)

    def test_ref_branch_pins_the_branch_tip_commit(self):
        result = self.keel(*self.init_with_keys(
            str(self.scratch / "r.pub"), str(self.scratch / "a.pub"), ref="main"
        ))

        self.assertEqual(result.returncode, 0, result.stderr)
        main = (self.scratch / "main.tf").read_text()
        self.assertEqual(main.count(f"?ref={self.ref}"), 3)

    def test_an_unresolvable_ref_fails_naming_the_flag(self):
        result = self.keel(*self.init_with_keys(
            str(self.scratch / "r.pub"), str(self.scratch / "a.pub"),
            ref="no-such-ref",
        ))

        self.assert_fails(result, "--ref")
        self.assert_fails(result, "no-such-ref")
        self.assert_no_scaffold()
        self.assertEqual(self.calls("tofu"), [])

    def test_existing_tfvars_is_refused_before_writing(self):
        tfvars = self.scratch / "terraform.tfvars"
        tfvars.write_text('fleet_name = "old"\n')

        result = self.keel(*self.init_args())

        self.assert_fails(result, "refusing to overwrite")
        self.assertEqual(tfvars.read_text(), 'fleet_name = "old"\n')
        for name in (
            "main.tf", "variables.tf", "outputs.tf", "versions.tf",
            ".gitignore", "keys",
        ):
            self.assertFalse((self.scratch / name).exists(), name)

    def test_existing_key_file_is_refused_before_writing(self):
        key = self.scratch / "keys/root/alex.pub"
        key.parent.mkdir(parents=True)
        key.write_text("old key\n")

        result = self.keel(*self.init_args())

        self.assert_fails(result, "refusing to overwrite")
        self.assertEqual(key.read_text(), "old key\n")
        self.assertFalse((self.scratch / "main.tf").exists())
        self.assertFalse((self.scratch / "keys/agent/alex.pub").exists())

    def test_existing_gitignore_gets_only_the_missing_lines(self):
        gitignore = self.scratch / ".gitignore"
        gitignore.write_text(".terraform/\ncustom\n")

        result = self.keel(*self.init_args())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            gitignore.read_text(), ".terraform/\ncustom\ntfplan\nterraform.tfstate.backup\n"
        )

    def test_existing_gitignore_without_a_trailing_newline_is_kept_intact(self):
        gitignore = self.scratch / ".gitignore"
        gitignore.write_text("tfplan")

        result = self.keel(*self.init_args())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(gitignore.read_text(), "tfplan\n.terraform/\nterraform.tfstate.backup\n")

    def test_bad_fleet_names_are_rejected(self):
        # The last two match aws-kache-bucket's rule: a longer name would
        # push "<name>-kache-" past AWS's 37-character bucket_prefix limit,
        # and a trailing hyphen would double up before the "-kache-" suffix.
        for name in ("Personal", "1abc", "a234567890123456789012345678901", "personal-"):
            with self.subTest(name=name):
                result = self.keel(
                    "init", "--name", name,
                    "--root-key", str(self.scratch / "r.pub"),
                    "--agent-key", str(self.scratch / "a.pub"),
                    "--key-name", "alex", "--ref", self.ref,
                )

                self.assert_fails(result, "invalid fleet name")
                self.assert_no_scaffold()

    def test_bad_key_names_are_rejected(self):
        for name in ("Alex", "bad_key"):
            with self.subTest(name=name):
                result = self.keel(
                    "init", "--name", "personal",
                    "--root-key", str(self.scratch / "r.pub"),
                    "--agent-key", str(self.scratch / "a.pub"),
                    "--key-name", name, "--ref", self.ref,
                )

                self.assert_fails(result, "invalid key name")
                self.assert_no_scaffold()

    def test_prompted_defaults_and_numbered_keys(self):
        (self.scratch / "ssh-add.txt").write_text(
            f"{self.agent_key}\n{self.root_key}\n"
        )
        fleet = self.scratch / "personal"
        fleet.mkdir()
        self.write_yubikey_identity()

        returncode, output = self.run_pty(
            "init", "--ref", self.ref,
            input_bytes=b"\n\n\n\n2\n1\nAlex Sears\nalex@example.com\ny\nfixture token\n",
            cwd=fleet,
        )

        self.assertEqual(returncode, 0, output)
        self.assertIn("Saved personal's Bitwarden token", output)
        self.assertTrue((self.state / "tokens/personal.age").exists())
        self.assertEqual(len(self.calls("ssh-add")), 1)
        key_name = subprocess.check_output(
            ["id", "-un"], text=True
        ).strip().lower()
        self.assertEqual(
            (fleet / f"keys/root/{key_name}.pub").read_text(),
            self.root_key + "\n",
        )
        self.assertEqual(
            (fleet / f"keys/agent/{key_name}.pub").read_text(),
            self.agent_key + "\n",
        )
        tfvars = (fleet / "terraform.tfvars").read_text()
        self.assertIn('fleet_name    = "personal"', tfvars)
        self.assertIn('aws_region    = "us-east-2"', tfvars)
        self.assertIn('instance_type = "t3.medium"', tfvars)

    def test_init_writes_keel_yaml_with_git_config_defaults(self):
        self.make_existing_fleet()
        (self.scratch / ".gitconfig").write_text(
            "[user]\n\tname = Alex Sears\n\temail = alex@example.com\n"
        )

        returncode, output = self.run_pty("init", input_bytes=b"\n\n\n")

        self.assertEqual(returncode, 0, output)
        self.assertIn("Git name [Alex Sears]:", output)
        self.assertIn("Git email [alex@example.com]:", output)
        self.assertIn("Generate a commit signing key on each node? [Y/n]:", output)
        self.assertEqual(self.read_keel_yaml(), {
            "defaults": {
                "git_name": "Alex Sears",
                "git_email": "alex@example.com",
                "git_signing": True,
            },
        })
        self.assertEqual(self.fleet_config_result().returncode, 0)

    def test_init_blank_git_answers_omit_name_and_email(self):
        self.make_existing_fleet()
        returncode, output = self.run_pty("init", input_bytes=b"\n\nn\n")

        self.assertEqual(returncode, 0, output)
        self.assertEqual(self.read_keel_yaml(), {"defaults": {"git_signing": False}})
        self.assertEqual(self.fleet_config_result().returncode, 0)

    def test_init_keel_yaml_round_trips_a_name_with_quotes_and_a_colon(self):
        self.make_existing_fleet()
        name = 'Ada "Ace": Lovelace'

        returncode, output = self.run_pty(
            "init", input_bytes=f'{name}\n\ny\n'.encode()
        )

        self.assertEqual(returncode, 0, output)
        self.assertEqual(self.read_keel_yaml()["defaults"]["git_name"], name)
        result = self.fleet_config_result()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_init_keeps_an_existing_keel_yaml_byte_for_byte(self):
        self.make_existing_fleet()
        sentinel = "defaults:\n  git_name: Original\n"
        (self.scratch / "keel.yaml").write_text(sentinel)

        returncode, output = self.run_pty("init", input_bytes=b"\n\n\n")

        self.assertEqual(returncode, 0, output)
        self.assertNotIn("Git name", output)
        self.assertEqual((self.scratch / "keel.yaml").read_text(), sentinel)

    def test_init_without_a_terminal_writes_no_keel_yaml(self):
        self.make_existing_fleet()
        result = self.keel("init")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.scratch / "keel.yaml").exists())

    def test_init_reprompts_on_an_unrecognized_signing_answer(self):
        self.make_existing_fleet()
        returncode, output = self.run_pty(
            "init", input_bytes=b"\n\nmaybe\nn\n"
        )

        self.assertEqual(returncode, 0, output)
        self.assertIn("answer yes or no", output)
        self.assertEqual(self.read_keel_yaml()["defaults"]["git_signing"], False)

    def test_init_scaffolded_fleet_gets_keel_yaml_before_onboarding(self):
        self.write_yubikey_identity()

        returncode, output = self.run_pty(
            "init", "--name", "personal",
            "--region", "us-east-2", "--instance-type", "t3.medium",
            "--root-key", str(self.scratch / "r.pub"),
            "--agent-key", str(self.scratch / "a.pub"),
            "--key-name", "alex", "--ref", self.ref,
            input_bytes=b"Alex Sears\nalex@example.com\ny\n1\nfixture token\n",
        )

        self.assertEqual(returncode, 0, output)
        self.assertEqual(self.read_keel_yaml(), {
            "defaults": {
                "git_name": "Alex Sears",
                "git_email": "alex@example.com",
                "git_signing": True,
            },
        })
        self.assertTrue((self.state / "tokens/personal.age").exists())


class BootstrapSshTests(KeelTestCase):
    def test_unonboarded_plan_fails_before_looking_up_the_public_ip(self):
        shutil.rmtree(self.state)

        result = self.keel("plan", "--bootstrap-ssh")

        self.assert_fails(result, "run keel onboard")
        self.assertEqual(self.calls("curl"), [])
        self.assertEqual(self.calls("tofu"), [])

    def test_bootstrap_ssh_opens_port_22_to_this_machines_ip(self):
        (self.scratch / "ip.txt").write_text(" 203.0.113.7\r\n")

        result = self.keel("plan", "--bootstrap-ssh")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("curl")["args"], ["-fsS", IP_URL])
        self.assertEqual(self.only_call("tofu")["bootstrap_ssh_cidr"], "203.0.113.7/32")

    def test_apply_rejects_bootstrap_ssh(self):
        result = self.keel("apply", "--bootstrap-ssh")

        self.assert_fails(result, "pass it to keel plan")
        self.assertEqual(self.calls("tofu"), [])

    def test_apply_rejects_ssh_cidr(self):
        result = self.keel("apply", "--ssh-cidr", "192.0.2.0/24")

        self.assert_fails(result, "pass it to keel plan")
        self.assertEqual(self.calls("tofu"), [])

    def test_ssh_cidr_is_passed_through_as_given(self):
        result = self.keel("plan", "--ssh-cidr", "192.0.2.0/24")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["bootstrap_ssh_cidr"], "192.0.2.0/24")
        self.assertEqual(self.calls("curl"), [])

    def test_without_an_ssh_option_the_cidr_stays_unset(self):
        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.only_call("tofu")["bootstrap_ssh_cidr"])
        self.assertEqual(self.calls("curl"), [])

    def test_both_ssh_options_together_are_rejected(self):
        result = self.keel("plan", "--bootstrap-ssh", "--ssh-cidr", "192.0.2.0/24")

        self.assert_fails(result, "pass --bootstrap-ssh or --ssh-cidr, not both")
        self.assertEqual(self.calls("tofu"), [])

    def test_ssh_cidr_needs_a_value(self):
        for args in (["--ssh-cidr"], ["--ssh-cidr", ""]):
            with self.subTest(args=args):
                result = self.keel("plan", *args)

                self.assert_fails(result, "--ssh-cidr needs a value")
                self.assertEqual(self.calls("tofu"), [])

    def test_a_response_that_isnt_an_ipv4_address_stops_the_plan(self):
        for response in ("2001:db8::1\n", "203.0.113.256\n", "<html>blocked</html>", ""):
            with self.subTest(response=response):
                (self.scratch / "ip.txt").write_text(response)

                result = self.keel("plan", "--bootstrap-ssh")

                self.assert_fails(result, "not an IPv4 address")
                self.assertEqual(self.calls("tofu"), [])

    def test_a_failed_ip_lookup_stops_the_plan(self):
        result = self.keel("plan", "--bootstrap-ssh")

        self.assert_fails(result, f"couldn't look up this machine's public IP from {IP_URL}")
        self.assertEqual(self.calls("tofu"), [])


class DestroyTests(KeelTestCase):
    def test_yes_adds_auto_approve(self):
        for flag in ("--yes", "-y"):
            with self.subTest(flag=flag):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel("destroy", flag)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.only_call("tofu")["args"],
                                 ["-chdir=.", "destroy", "-auto-approve"])

    def test_plain_destroy_leaves_the_prompt_in_place(self):
        result = self.keel("destroy")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"], ["-chdir=.", "destroy"])

    def test_yes_combines_with_passthrough_arguments(self):
        result = self.keel("destroy", "--yes", "--", "-lock=false")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=.", "destroy", "-auto-approve", "-lock=false"])


@unittest.skipUnless(REAL_JQ, "keel ssh reads the nodes output with jq; none on PATH")
class SshTests(KeelTestCase):
    def setUp(self):
        super().setUp()
        self.use_real_jq()
        (self.scratch / "nodes.json").write_text(json.dumps(NODES))

    def write_key(self, relative_path):
        path = self.scratch / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest test@example\n")
        return path

    def test_ssh_logs_in_as_the_execution_user(self):
        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        tofu = self.only_call("tofu")
        self.assertEqual(tofu["args"], ["-chdir=.", "output", "-json", "nodes"])
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_ssh_offers_agent_keys_in_sorted_order(self):
        self.write_key("keys/agent/b.pub")
        self.write_key("keys/agent/a.pub")

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/agent/a.pub",
                "-i", "./keys/agent/b.pub",
                "w3irdrobot@198.51.100.10",
            ],
        )

    def test_ssh_root_uses_root_keys_folder(self):
        self.write_key("keys/root/b.pub")
        self.write_key("keys/root/a.pub")
        self.write_key("keys/agent/alex.pub")

        result = self.keel("ssh", "builder-1", "--user", "root")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/root/a.pub",
                "-i", "./keys/root/b.pub",
                "root@198.51.100.10",
            ],
        )

    def test_ssh_non_root_user_override_uses_agent_keys_folder(self):
        self.write_key("keys/root/admin.pub")
        self.write_key("keys/agent/alex.pub")

        result = self.keel("ssh", "builder-1", "--user", "fedora")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/agent/alex.pub",
                "fedora@198.51.100.10",
            ],
        )

    def test_ssh_without_pub_keys_passes_no_identity_options(self):
        agent_dir = self.scratch / "keys/agent"
        agent_dir.mkdir(parents=True)
        (agent_dir / "README.md").write_text("not a key\n")
        self.write_key("keys/root/admin.pub")

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_ssh_ignores_non_pub_files_beside_pub_keys(self):
        self.write_key("keys/agent/alex.pub")
        (self.scratch / "keys/agent/README.md").write_text("notes\n")
        (self.scratch / "keys/agent/alex.pub.bak").write_text("backup\n")
        (self.scratch / "keys/agent/dir.pub").mkdir()

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/agent/alex.pub",
                "w3irdrobot@198.51.100.10",
            ],
        )

    def test_ssh_keys_work_with_fleet_option_and_spaces_in_paths(self):
        fleet = self.scratch / "my fleet"
        self.write_key("my fleet/keys/agent/second key.pub")
        self.write_key("my fleet/keys/agent/first key.pub")
        (fleet / "terraform.tfvars").write_text('fleet_name = "personal"\n')

        result = self.keel("ssh", "builder-1", "--fleet", f"{fleet}/")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", f"{fleet}/keys/agent/first key.pub",
                "-i", f"{fleet}/keys/agent/second key.pub",
                "w3irdrobot@198.51.100.10",
            ],
        )

    def test_ssh_passthrough_arguments_follow_destination_when_keys_are_present(self):
        self.write_key("keys/agent/alex.pub")

        result = self.keel("ssh", "builder-1", "--", "-A", "uptime")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/agent/alex.pub",
                "w3irdrobot@198.51.100.10",
                "-A",
                "uptime",
            ],
        )

    def test_fleet_option_points_ssh_at_another_directory(self):
        (self.scratch / "fleets/personal").mkdir(parents=True)

        result = self.keel("ssh", "builder-1", "--fleet", "fleets/personal")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("tofu")["args"],
                         ["-chdir=fleets/personal", "output", "-json", "nodes"])

    def test_user_overrides_the_execution_user(self):
        result = self.keel("ssh", "builder-1", "--user", "root")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["root@198.51.100.10"])

    def test_arguments_after_the_separator_go_to_ssh(self):
        result = self.keel("ssh", "builder-1", "--", "-A", "uptime")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10", "-A", "uptime"])

    def test_help_after_the_separator_goes_to_ssh(self):
        result = self.keel("ssh", "builder-1", "--", "-h")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10", "-h"])

    def test_ssh_rewrites_ghostty_term_in_environment_without_setenv_flag(self):
        self.environment["TERM"] = "xterm-ghostty"

        for with_keys in (False, True):
            with self.subTest(with_keys=with_keys):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                if with_keys:
                    self.write_key("keys/agent/alex.pub")
                    expected_args = [
                        "-o", "IdentitiesOnly=yes",
                        "-i", "./keys/agent/alex.pub",
                        "w3irdrobot@198.51.100.10",
                    ]
                else:
                    expected_args = ["w3irdrobot@198.51.100.10"]

                result = self.keel("ssh", "builder-1")

                self.assertEqual(result.returncode, 0, result.stderr)
                ssh_call = self.only_call("ssh")
                self.assertEqual(ssh_call["term"], "xterm-256color")
                self.assertEqual(ssh_call["args"], expected_args)
                self.assertEqual(self.only_call("tofu")["term"], "xterm-ghostty")

    def test_ssh_preserves_other_term_values_and_unset_term(self):
        for term in ("tmux-256color", "xterm-256color", "dumb", None):
            with self.subTest(term=term):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                if term is None:
                    self.environment.pop("TERM", None)
                else:
                    self.environment["TERM"] = term

                result = self.keel("ssh", "builder-1")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.only_call("ssh")["term"], term)

    def test_an_unknown_node_fails(self):
        result = self.keel("ssh", "builder-9")

        self.assert_fails(result, "no node named builder-9 in .")
        self.assertEqual(self.calls("ssh"), [])

    def test_a_node_without_a_public_ip_fails(self):
        result = self.keel("ssh", "booting")

        self.assert_fails(result, "node booting in . has no public_ip")
        self.assertEqual(self.calls("ssh"), [])

    def test_a_node_without_an_execution_user_needs_user(self):
        result = self.keel("ssh", "no-user")

        self.assert_fails(result, "has no exec_user; pass --user")
        self.assertEqual(self.calls("ssh"), [])

    def test_a_fleet_without_a_nodes_output_fails(self):
        (self.scratch / "nodes.json").unlink()

        result = self.keel("ssh", "builder-1")

        self.assert_fails(result, "couldn't read the nodes output from .")
        self.assertEqual(self.calls("ssh"), [])

    def test_the_node_is_required(self):
        result = self.keel("ssh")

        self.assert_fails(result, "keel ssh needs a node name")

    def test_a_second_node_is_rejected(self):
        result = self.keel("ssh", "builder-1", "builder-2")

        self.assert_fails(result, "unexpected argument for keel ssh: builder-2")
        self.assertEqual(self.calls("tofu"), [])


# keel view's tunnel: records its call, then listens on the -L forward's local
# end like ssh would until keel stops it. Fails like ssh does when
# tunnel-fails exists.
VIEW_SSH = RECORD_CALL + textwrap.dedent("""\
    import socket
    (scratch / "tunnel.pid").write_text(str(os.getpid()))
    if (scratch / "tunnel-fails").exists():
        sys.exit(255)
    local_host, local_port, _, _ = sys.argv[sys.argv.index("-L") + 1].split(":")
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((local_host, int(local_port)))
    server.listen()
    while True:
        server.accept()[0].close()
    """)

# Connects through the tunnel it was pointed at, then exits, or keeps the
# window "open" while viewer-stays-open exists.
VNCVIEWER = RECORD_CALL + textwrap.dedent("""\
    import socket, time
    host, port = sys.argv[1].split("::")
    socket.create_connection((host, int(port)), timeout=5).close()
    (scratch / "viewer-connected").touch()
    if (scratch / "viewer-stays-open").exists():
        time.sleep(60)
    """)

GUI_KEEL_YAML = "nodes:\n  personal-1:\n    gui: true\n"


@unittest.skipUnless(REAL_JQ, "keel view reads the nodes output with jq; none on PATH")
class ViewTests(KeelTestCase):
    def setUp(self):
        super().setUp()
        self.use_real_jq()
        (self.scratch / "nodes.json").write_text(json.dumps(
            {"personal-1": NODES["builder-1"], "personal-2": NODES["builder-1"]}
        ))
        (self.scratch / "keel.yaml").write_text(GUI_KEEL_YAML)
        for name, stub in (("ssh", VIEW_SSH), ("vncviewer", VNCVIEWER)):
            path = self.bin_dir / name
            path.write_text(f"#!{sys.executable}\n" + stub)
            path.chmod(0o755)
        self.addCleanup(self.kill_leftover_tunnel)

    def view(self, *args):
        # A tunnel keel leaves behind keeps the output pipes open, so a leak
        # shows up as a timeout instead of a hung test run.
        return subprocess.run([str(self.keel_bin), "view", *args], env=self.environment,
                              cwd=self.scratch, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

    def tunnel_pid(self):
        return int((self.scratch / "tunnel.pid").read_text())

    def tunnel_is_running(self):
        try:
            os.kill(self.tunnel_pid(), 0)
        except ProcessLookupError:
            return False
        return True

    def kill_leftover_tunnel(self):
        if (self.scratch / "tunnel.pid").exists() and self.tunnel_is_running():
            os.kill(self.tunnel_pid(), signal.SIGKILL)

    def forwarded_port(self):
        ssh_args = self.only_call("ssh")["args"]
        forward = ssh_args[ssh_args.index("-L") + 1]
        local_host, local_port, remote_host, remote_port = forward.split(":")
        self.assertEqual((local_host, remote_host, remote_port), ("127.0.0.1", "127.0.0.1", "5901"))
        return local_port

    def test_view_tunnels_to_vnc_and_opens_the_viewer_through_it(self):
        key = self.scratch / "keys/agent/alex.pub"
        key.parent.mkdir(parents=True)
        key.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest test@example\n")

        result = self.view("personal-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        ssh_args = self.only_call("ssh")["args"]
        self.assertEqual(ssh_args[:3], ["-N", "-o", "ExitOnForwardFailure=yes"])
        self.assertEqual(ssh_args[3:7], ["-o", "IdentitiesOnly=yes", "-i", "./keys/agent/alex.pub"])
        self.assertEqual(ssh_args[-1], "w3irdrobot@198.51.100.10")
        port = self.forwarded_port()
        self.assertEqual(self.only_call("vncviewer")["args"], [f"127.0.0.1::{port}"])
        self.assertTrue((self.scratch / "viewer-connected").exists())

    def test_view_closes_the_tunnel_when_the_viewer_exits(self):
        result = self.view("personal-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.tunnel_is_running())

    def test_view_closes_the_tunnel_on_ctrl_c(self):
        (self.scratch / "viewer-stays-open").touch()
        keel = subprocess.Popen(
            [str(self.keel_bin), "view", "personal-1"],
            env=self.environment, cwd=self.scratch, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        self.addCleanup(keel.kill)
        deadline = time.monotonic() + 20
        while not (self.scratch / "viewer-connected").exists():
            self.assertLess(time.monotonic(), deadline, "the viewer never connected")
            time.sleep(0.1)

        # A terminal's Ctrl-C reaches keel's whole process group.
        os.killpg(keel.pid, signal.SIGINT)
        returncode = keel.wait(timeout=20)
        keel.stdout.close()
        keel.stderr.close()

        self.assertEqual(returncode, 130)
        self.assertFalse(self.tunnel_is_running())

    def test_view_resolves_roles_with_the_fleet_name_not_the_directory(self):
        # terraform.tfvars names the fleet "viewfleet"; the scratch directory
        # is named "personal". Without --fleet-name, fleet_config.py would
        # look for personal-1 and view would exit before opening the tunnel.
        (self.scratch / "terraform.tfvars").write_text(
            'fleet_name = "viewfleet"\n'
        )
        (self.scratch / "nodes.json").write_text(json.dumps(
            {"viewfleet-1": NODES["builder-1"], "viewfleet-2": NODES["builder-1"]}
        ))
        (self.scratch / "keel.yaml").write_text(
            "nodes:\n  viewfleet-1:\n    gui: true\n"
        )
        self.onboard_stub_fleet("viewfleet")

        result = self.view("viewfleet-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.scratch / "viewer-connected").exists())

    def test_view_stops_without_a_viewer_when_the_tunnel_fails(self):
        (self.scratch / "tunnel-fails").touch()

        result = self.view("personal-1")

        self.assert_fails(result, "the SSH tunnel to personal-1 exited")
        self.assertEqual(self.calls("vncviewer"), [])

    def test_view_refuses_a_node_without_gui(self):
        result = self.view("personal-2")

        self.assert_fails(result, "node personal-2 has no desktop; set gui: true")
        self.assertEqual(self.calls("ssh"), [])

    def write_uname_stub(self, system_name):
        uname = self.bin_dir / "uname"
        uname.write_text(f"#!/bin/sh\necho {system_name}\n")
        uname.chmod(0o755)

    def test_view_refuses_without_vncviewer_on_linux_with_rebuild_command(self):
        self.write_uname_stub("Linux")
        (self.bin_dir / "vncviewer").unlink()

        result = self.view("personal-1")

        self.assert_fails(result, f"vncviewer missing at {self.tools}; rebuild keel-tools with:")
        self.assertIn(
            f"nix build {ROOT}#keel-tools --out-link {self.tools}",
            result.stderr,
        )
        self.assertEqual(self.calls("tofu"), [])
        self.assertEqual(self.calls("ssh"), [])

    def test_view_refuses_without_vncviewer_outside_linux(self):
        self.write_uname_stub("Darwin")
        (self.bin_dir / "vncviewer").unlink()

        result = self.view("personal-1")

        self.assert_fails(
            result,
            "vncviewer not found; keel-tools carries TigerVNC's viewer on Linux only",
        )
        self.assertEqual(self.calls("tofu"), [])
        self.assertEqual(self.calls("ssh"), [])

    def test_view_needs_a_node(self):
        result = self.view()

        self.assert_fails(result, "keel view needs a node name")


@unittest.skipUnless(REAL_JQ, "keel ssh reads Tailscale status with jq; none on PATH")
class TailscaleResolutionTests(KeelTestCase):
    def setUp(self):
        super().setUp()
        self.use_real_jq()
        (self.scratch / "nodes.json").write_text(json.dumps(NODES))

    def peer(self, hostname, ips, online=True):
        return {
            "HostName": hostname,
            "TailscaleIPs": ips,
            "Online": online,
        }

    def write_tailscale_status(self, peers=None, backend_state="Running"):
        status = {
            "BackendState": backend_state,
            "Peer": peers if peers is not None else {},
        }
        (self.scratch / "tailscale-status.json").write_text(json.dumps(status))

    def path_without_tailscale(self):
        """Build a PATH directory with the tools keel ssh needs, minus tailscale."""
        isolated_bin = self.scratch / "no-tailscale-bin"
        isolated_bin.mkdir()
        for stub in self.bin_dir.iterdir():
            if stub.name != "tailscale":
                (isolated_bin / stub.name).symlink_to(stub)
        system_tools = (
            "bash", "env", "dirname", "basename", "readlink",
            "mkdir", "chmod", "cmp", "mktemp", "mv", "rm",
        )
        for name in system_tools:
            target = shutil.which(name, path=f"/usr/bin{os.pathsep}/bin")
            self.assertIsNotNone(target, f"missing system tool {name}")
            (isolated_bin / name).symlink_to(target)
        self.assertIsNone(shutil.which("tailscale", path=str(isolated_bin)))
        return str(isolated_bin)

    def test_online_peer_prefers_ipv4_and_matches_hostname_case_insensitively(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer(
                "BUILDER-1", ["fd7a:115c:a1e0::1", "100.64.0.10", "100.64.0.11"]
            ),
        })

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("falling back", result.stderr)
        self.assertEqual(self.only_call("tailscale")["args"], ["status", "--json"])
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@100.64.0.10"])

    def test_online_peer_connects_even_when_public_ip_is_absent(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("booting", ["100.64.0.20"]),
        })

        result = self.keel("ssh", "booting")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@100.64.0.20"])

    def test_ipv6_only_online_peer_uses_first_tailscale_ip(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer(
                "builder-1", ["fd7a:115c:a1e0::42", "fd7a:115c:a1e0::43"]
            ),
        })

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@fd7a:115c:a1e0::42"])

    def test_offline_matching_peer_falls_back_to_public_ip(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("builder-1", ["100.64.0.10"], online=False),
        })

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("falling back to public_ip", result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_stale_offline_peer_does_not_conflict_with_online_peer(self):
        self.write_tailscale_status({
            "nodekey:old": self.peer("builder-1", ["100.64.0.9"], online=False),
            "nodekey:new": self.peer("builder-1", ["100.64.0.10"], online=True),
        })

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@100.64.0.10"])

    def test_missing_tailscale_binary_falls_back_to_public_ip(self):
        self.environment["PATH"] = self.path_without_tailscale()

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("falling back to public_ip", result.stderr)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_nonzero_tailscale_exit_falls_back_to_public_ip(self):
        (self.scratch / "tailscale-exit.txt").write_text("1\n")

        result = self.keel("ssh", "builder-1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("falling back to public_ip", result.stderr)
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_non_running_backend_state_falls_back_to_public_ip(self):
        for state in ("Stopped", "NeedsLogin", "NoState"):
            with self.subTest(backend_state=state):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                self.write_tailscale_status(
                    {"nodekey:1": self.peer("builder-1", ["100.64.0.10"])},
                    backend_state=state,
                )

                result = self.keel("ssh", "builder-1")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("falling back to public_ip", result.stderr)
                self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_duplicate_online_peers_fail_without_running_ssh(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("builder-1", ["100.64.0.10"]),
            "nodekey:2": self.peer("BUILDER-1", ["100.64.0.11"]),
        })

        result = self.keel("ssh", "builder-1")

        self.assert_fails(result, "2 online Tailscale peers match builder-1")
        self.assertEqual(self.calls("ssh"), [])

    def test_bootstrap_forces_public_ip_and_skips_tailscale_lookup(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("builder-1", ["100.64.0.10"]),
        })

        result = self.keel("ssh", "builder-1", "--bootstrap")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("falling back", result.stderr)
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.only_call("ssh")["args"], ["w3irdrobot@198.51.100.10"])

    def test_bootstrap_fails_when_public_ip_is_missing_even_with_online_peer(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("booting", ["100.64.0.20"]),
        })

        result = self.keel("ssh", "booting", "--bootstrap")

        self.assert_fails(result, "node booting in . has no public_ip")
        self.assertEqual(self.calls("tailscale"), [])
        self.assertEqual(self.calls("ssh"), [])

    def test_node_without_tailscale_peer_or_public_ip_fails(self):
        self.write_tailscale_status({})

        result = self.keel("ssh", "booting")

        self.assert_fails(result, "node booting in . has no public_ip")
        self.assertEqual(self.calls("ssh"), [])

    def test_tailscale_and_bootstrap_preserve_keys_user_and_passthrough(self):
        key = self.scratch / "keys/root/alex.pub"
        key.parent.mkdir(parents=True)
        key.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest test@example\n")
        self.write_tailscale_status({
            "nodekey:1": self.peer("builder-1", ["100.64.0.10"]),
        })

        tailscale_result = self.keel("ssh", "builder-1", "--user", "root", "--", "-A", "uptime")
        self.assertEqual(tailscale_result.returncode, 0, tailscale_result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/root/alex.pub",
                "root@100.64.0.10",
                "-A", "uptime",
            ],
        )

        (self.scratch / "calls.jsonl").unlink()
        bootstrap_result = self.keel(
            "ssh", "builder-1", "--user", "root", "--bootstrap", "--", "-A", "uptime"
        )
        self.assertEqual(bootstrap_result.returncode, 0, bootstrap_result.stderr)
        self.assertEqual(
            self.only_call("ssh")["args"],
            [
                "-o", "IdentitiesOnly=yes",
                "-i", "./keys/root/alex.pub",
                "root@198.51.100.10",
                "-A", "uptime",
            ],
        )

    def test_resolve_node_address_reports_tailscale_and_bootstrap_modes(self):
        self.write_tailscale_status({
            "nodekey:1": self.peer("builder-1", ["100.64.0.10"]),
        })
        nodes_json = json.dumps(NODES)
        script = textwrap.dedent("""\
            set -euo pipefail
            JQ="$1"
            helper="$2"
            nodes="$3"
            node="$4"
            bootstrap="$5"
            fleet="."
            die() { printf 'keel: %s\\n' "$1" >&2; exit 1; }
            source "$helper"
            resolve_node_address "$nodes" "$node" "$bootstrap"
            printf '%s %s\\n' "$resolved_node_address" "$resolved_node_mode"
        """)

        def run_resolver(node_name, force_bootstrap):
            return subprocess.run(
                [
                    "bash", "-c", script, "_",
                    str(self.tools / "bin/jq"),
                    str(ROOT / "keel/lib/tailscale.sh"),
                    nodes_json,
                    node_name,
                    force_bootstrap,
                ],
                env=self.environment,
                capture_output=True,
                text=True,
            )

        online = run_resolver("builder-1", "false")
        self.assertEqual(online.returncode, 0, online.stderr)
        self.assertEqual(online.stdout.strip(), "100.64.0.10 tailscale")

        forced = run_resolver("builder-1", "true")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(forced.stdout.strip(), "198.51.100.10 bootstrap")

        self.write_tailscale_status({})
        fallback = run_resolver("builder-1", "false")
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertEqual(fallback.stdout.strip(), "198.51.100.10 bootstrap")


class FleetTemplateTests(unittest.TestCase):
    """The fleet template's nodes output must stay in the shape keel ssh reads."""

    def nodes_block(self):
        outputs = (TEMPLATE_FLEET / "outputs.tf").read_text()
        start = 'output "nodes" {\n'
        self.assertIn(start, outputs)
        return outputs.split(start, 1)[1].split("\n}\n", 1)[0]

    def exported_node_fields(self):
        # tofu fmt aligns the "=" signs, so match each field wherever padded.
        pattern = r"(?m)^\s+(\w+)\s+= module\.node_1\.\1$"
        return set(re.findall(pattern, self.nodes_block()))

    def test_nodes_export_carries_every_field_per_node(self):
        nodes = self.nodes_block()

        self.assertIn('"${var.fleet_name}-1" = {', nodes)
        self.assertEqual(self.exported_node_fields(), set(NODE_FIELDS))

    def test_keel_ssh_reads_only_exported_fields(self):
        script = KEEL.read_text()
        read_fields = set(re.findall(r'node_field "\$nodes" (\w+)', script))

        self.assertTrue(read_fields, "keel ssh stopped reading named node fields")
        self.assertLessEqual(read_fields, self.exported_node_fields())

    def test_module_sources_use_the_ref_placeholder(self):
        main = (TEMPLATE_FLEET / "main.tf").read_text()

        self.assertIn(
            "//keel/tofu/modules/aws-network?ref=@KEEL_REF@", main
        )
        self.assertIn("//keel/tofu/modules/aws-node?ref=@KEEL_REF@", main)
        self.assertIn(
            "//keel/tofu/modules/aws-kache-bucket?ref=@KEEL_REF@", main
        )
        self.assertEqual(main.count("?ref=@KEEL_REF@"), 3)

    def test_node_1_gets_the_bucket_and_a_plan_time_profile_switch(self):
        main = (TEMPLATE_FLEET / "main.tf").read_text()

        self.assertRegex(
            main, r"(?m)^\s*kache_bucket_arn\s+= module\.kache_bucket\.bucket_arn$"
        )
        # The bucket ARN is unknown on a fresh fleet's first plan, so the
        # profile count needs a value known at plan time.
        self.assertRegex(main, r"(?m)^\s*enable_kache_profile\s+= true$")

    def test_kache_bucket_output_exports_coordinates(self):
        outputs = (TEMPLATE_FLEET / "outputs.tf").read_text()
        start = 'output "kache_bucket" {\n'
        self.assertIn(start, outputs)
        block = outputs.split(start, 1)[1].split("\n}\n", 1)[0]

        exported = dict(
            re.findall(r"(?m)^\s+(\w+)\s+= module\.kache_bucket\.(\w+)$", block)
        )
        self.assertEqual(
            exported,
            {"name": "bucket_name", "arn": "bucket_arn", "region": "bucket_region"},
        )


if __name__ == "__main__":
    unittest.main()
