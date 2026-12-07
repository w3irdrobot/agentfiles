"""keel-create: rendering, root generation, and the plan-then-confirm flow.

The flow tests run the real command with a real age key and stub bws and
tofu in a KEEL_TOOLS directory, so the unlock path is real and the tofu
calls are recorded.
"""

import importlib.util
import io
import ipaddress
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
CREATE_LIB = ROOT / "keel/lib/create.py"
CLI = ROOT / "keel/lib/cli.py"
KEEL_CREATE = ROOT / "keel/bin/keel-create"
KEEL_ONBOARD = ROOT / "keel/bin/keel-onboard"
EXAMPLE_FLEET = ROOT / "keel/examples/fleet"
TOOLS = Path(os.environ.get(
    "KEEL_TOOLS", Path.home() / ".local/state/keel/tools"))

sys.path.insert(0, str(ROOT / "keel/lib"))
spec = importlib.util.spec_from_file_location("keel_create", CREATE_LIB)
create = importlib.util.module_from_spec(spec)
spec.loader.exec_module(create)

# A machine token is 0.<access-token-id>.<secret>:<base64 key>.
TOKEN = ("0.11111111-2222-3333-4444-555555555555."
         + "a" * 26 + ":" + "b" * 43)
PASSPHRASE = "state-passphrase-value-that-must-not-leak"
GITHUB_TOKEN = "github-token-value-that-must-not-leak"
PROXMOX_TOKEN = "proxmox-token-test-canary"
PUBLIC_IP = "198.51.100.7"
BOOTSTRAP_CIDR = PUBLIC_IP + "/32"

ROOT_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKynvMoNdUKv+6iPMbMm7Bs8WxC3MoVk8P2XfUJyG5sr keel-example-root"
EXECUTION_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIASPNPn5kCKNgHZOJcnPITkSfaN5IyCPEPRpxNLbOXau keel-example-execution"

FLEET_YAML = f"""\
project_id: 00000000-0000-4000-8000-000000000001
secrets:
  - state-passphrase
  - github-token
ssh_keys:
  root: {ROOT_KEY}
  execution: {EXECUTION_KEY}
git:
  name: Alex Example
  email: alex@example.com
defaults:
  role: builder
"""

AWS_NODE = """\
name: builder-1
provider: aws
os: fedora
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex, maple]
kache:
  bucket: example-build-cache
  region: us-east-2
"""

ADOPT_NODE = """\
name: mac-mini
provider: adopt
role: builder
adopt:
  address: mac-mini.example.ts.net
  user: w3irdrobot
tools: [claude, paseo]
"""

PROXMOX_NODE = (EXAMPLE_FLEET / "nodes/proxmox-1.yaml").read_text()
PROXMOX_FLEET = (EXAMPLE_FLEET / "fleet.yaml").read_text()

# The tofu stub records every call and stands in for the plan file tofu
# would write, so the discard after apply or decline is observable. Its
# `output` answers from TOFU_OUTPUT (default: nothing created yet), in the
# wrapped form the real `tofu output -json` uses.
TOFU_STUB = """\
#!/usr/bin/env python3
import json, os, sys

arguments = [argument for argument in sys.argv[1:] if argument != "-no-color"]
record = {
    "argv": arguments,
    "cwd": os.getcwd(),
    "passphrase_ok": (os.environ.get("TF_VAR_state_passphrase")
                      == os.environ["EXPECTED_PASSPHRASE"]),
    "proxmox_token_ok": (os.environ.get("PROXMOX_VE_API_TOKEN")
                         == os.environ["EXPECTED_PROXMOX_TOKEN"]),
}
with open(os.environ["TOFU_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\\n")

if os.environ.get("TOFU_FAIL") == arguments[0]:
    print("tofu " + arguments[0] + " failed", file=sys.stderr)
    sys.exit(1)

if arguments[0] == "output":
    print(os.environ.get("TOFU_OUTPUT", "{}"))
elif arguments[0] == "plan":
    with open("keel.tfplan", "w", encoding="utf-8") as plan:
        plan.write("plan")
sys.exit(0)
"""

BWS_STUB = """\
#!/usr/bin/env python3
import json, os, sys

token_ok = (os.environ.get("BWS_ACCESS_TOKEN")
            == os.environ["EXPECTED_TOKEN"])
with open(os.environ["BWS_ARGV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({
        "argv": sys.argv[1:],
        "token_ok": token_ok,
    }) + "\\n")

if not token_ok:
    print("invalid token", file=sys.stderr)
    sys.exit(1)

values = json.loads(os.environ["BWS_VALUES"])
print(json.dumps([
    {"key": key, "value": value} for key, value in values.items()
]))
"""


def tool(name):
    pinned = TOOLS / "bin" / name
    if pinned.is_file() and os.access(pinned, os.X_OK):
        return str(pinned)
    return shutil.which(name)


AGE = tool("age")
AGE_KEYGEN = tool("age-keygen")

if not (AGE and AGE_KEYGEN):
    message = "real age not available; build .#keel-tools or install age"
    if os.environ.get("CI"):
        raise RuntimeError(message)
    raise unittest.SkipTest(message)

# Use the linked commands when the pinned tools exist (as on a Keel node);
# otherwise run the CLI module directly with this Python.
if (TOOLS / "bin" / "python3").is_file():
    CREATE_COMMAND = [str(KEEL_CREATE)]
    ONBOARD_COMMAND = [str(KEEL_ONBOARD)]
else:
    CREATE_COMMAND = [sys.executable, str(CLI), "keel-create"]
    ONBOARD_COMMAND = [sys.executable, str(CLI), "keel-onboard"]


def write_executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


class FleetTestCase(unittest.TestCase):
    """A temp fleet directory with the standard fixture nodes."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fleet = Path(temporary.name) / "fleet"
        self.write_fleet()

    def write_fleet(self, fleet_yaml=FLEET_YAML, nodes=None):
        self.fleet.mkdir(parents=True, exist_ok=True)
        (self.fleet / "fleet.yaml").write_text(fleet_yaml)
        nodes_dir = self.fleet / "nodes"
        nodes_dir.mkdir(exist_ok=True)
        if nodes is None:
            nodes = {"builder-1.yaml": AWS_NODE, "mac-mini.yaml": ADOPT_NODE}
        for filename, text in nodes.items():
            (nodes_dir / filename).write_text(text)


class RenderingTests(FleetTestCase):
    def test_an_aws_node_renders_and_adopt_is_absent(self):
        values = create.render_fleet_input(self.fleet, {"builder-1": BOOTSTRAP_CIDR})

        self.assertEqual({
            "fleet_name": "fleet",
            "aws_region": "us-east-2",
            "ssh_root_key": ROOT_KEY,
            "ssh_execution_key": EXECUTION_KEY,
            "aws_nodes": {
                "builder-1": {
                    "instance_type": "c7i.4xlarge",
                    "root_gb": 40,
                    "data_gb": 500,
                    "kache_bucket": "example-build-cache",
                },
            },
            "bootstrap_cidrs": {"builder-1": BOOTSTRAP_CIDR},
        }, values)

    def test_the_example_fleet_renders(self):
        values = create.render_fleet_input(EXAMPLE_FLEET, {})

        self.assertEqual("us-east-2", values["aws_region"])
        self.assertEqual(["builder-1"], list(values["aws_nodes"]))
        self.assertEqual(
            "example-build-cache",
            values["aws_nodes"]["builder-1"]["kache_bucket"])
        self.assertEqual(["proxmox-1"], list(values["proxmox_nodes"]))
        self.assertEqual("https://pve.example.com:8006", values["proxmox_endpoint"])
        self.assertNotIn("mac-mini", values["bootstrap_cidrs"])

    def test_a_proxmox_only_fleet_renders_without_aws_input(self):
        (self.fleet / "nodes/builder-1.yaml").unlink()
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})

        values = create.render_fleet_input(self.fleet, {})

        self.assertEqual("https://pve.example.com:8006", values["proxmox_endpoint"])
        self.assertEqual({"proxmox-1": {
            "node": "pve",
            "storage": "local-lvm",
            "image_storage": "local",
            "bridge": "vmbr0",
            "cores": 8,
            "memory_mb": 32768,
            "root_gb": 40,
            "data_gb": 500,
        }}, values["proxmox_nodes"])
        self.assertTrue({"aws_nodes", "aws_region", "bootstrap_cidrs"}.isdisjoint(values))

    def test_an_explicit_proxmox_vm_id_is_rendered(self):
        node = PROXMOX_NODE.replace("  cores: 8", "  vm_id: 120\n  cores: 8")
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": node})

        values = create.render_fleet_input(self.fleet, {})

        self.assertEqual(120, values["proxmox_nodes"]["proxmox-1"]["vm_id"])

    def test_a_node_without_kache_omits_the_bucket(self):
        nodes = {"builder-1.yaml": AWS_NODE.replace(
            "kache:\n  bucket: example-build-cache\n  region: us-east-2\n", "")}
        self.write_fleet(nodes=nodes)

        values = create.render_fleet_input(self.fleet, {})

        self.assertNotIn("kache_bucket", values["aws_nodes"]["builder-1"])

    def test_aws_nodes_may_not_span_regions(self):
        other = AWS_NODE.replace("builder-1", "builder-2").replace(
            "us-east-2", "eu-west-1")
        self.write_fleet(nodes={
            "builder-1.yaml": AWS_NODE, "builder-2.yaml": other})

        with self.assertRaises(create.CreateError) as caught:
            create.render_fleet_input(self.fleet, {})

        message = str(caught.exception)
        self.assertIn("several regions", message)
        self.assertIn("eu-west-1", message)
        self.assertIn("us-east-2", message)


class RootTests(FleetTestCase):
    def setUp(self):
        super().setUp()
        checkout = mock.patch.dict(
            os.environ, {create.CHECKOUT_VARIABLE: str(ROOT)})
        checkout.start()
        self.addCleanup(checkout.stop)
        self.main = self.fleet / "tofu" / "main.tf"

    def test_the_root_is_generated_from_the_template(self):
        self.assertTrue(create.write_root(self.fleet))

        text = self.main.with_name("aws.tf").read_text(encoding="utf-8")
        self.assertIn(str(ROOT / "keel/tofu/modules/aws-network"), text)
        self.assertIn(str(ROOT / "keel/tofu/modules/aws-node"), text)
        self.assertNotIn("__KEEL_", text)
        self.assertIn("enforced = true", self.main.read_text())
        for name in ("variables.tf", ".gitignore"):
            self.assertTrue((self.fleet / "tofu" / name).is_file(), name)
        self.assertFalse(self.main.with_name("proxmox.tf").exists())

    def test_adding_proxmox_keeps_the_original_aws_module_sources(self):
        create.write_root(self.fleet)
        aws_file = self.main.with_name("aws.tf")
        original_aws = aws_file.read_bytes()
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})
        with mock.patch.dict(os.environ, {create.CHECKOUT_VARIABLE: "/new-checkout"}):
            self.assertTrue(create.write_root(self.fleet))

        self.assertEqual(original_aws, aws_file.read_bytes())
        self.assertIn("/new-checkout/keel/tofu/modules/proxmox-node",
                      self.main.with_name("proxmox.tf").read_text())

    def test_an_existing_root_is_left_alone(self):
        create.write_root(self.fleet)
        self.main.write_text("# edited by hand\n", encoding="utf-8")

        self.assertFalse(create.write_root(self.fleet))
        self.assertEqual(
            "# edited by hand\n", self.main.read_text(encoding="utf-8"))

    def test_sources_pin_the_origin_revision(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(create.CHECKOUT_VARIABLE, None)
            with mock.patch.object(create, "_git") as git:
                git.side_effect = [
                    "0123456789abcdef",  # rev-parse HEAD
                    "https://github.com/w3irdrobot/agentfiles.git",  # remote get-url
                ]
                with mock.patch.object(create, "_origin_contains",
                                       return_value=True):
                    sources = create.module_sources()

        self.assertEqual(
            "git::https://github.com/w3irdrobot/agentfiles.git"
            "//keel/tofu/modules/aws-network?ref=0123456789abcdef",
            sources["aws_network"])

    def test_an_unpushed_revision_is_refused(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop(create.CHECKOUT_VARIABLE, None)
            with mock.patch.object(create, "_git",
                                   return_value="0123456789abcdef"):
                with mock.patch.object(create, "_origin_contains",
                                       return_value=False):
                    with self.assertRaises(create.CreateError) as caught:
                        create.module_sources()

        message = str(caught.exception)
        self.assertIn("push", message)
        self.assertIn("origin", message)


@unittest.skipUnless(tool("tofu"), "real tofu not available; build .#keel-tools")
class RootValidationTests(FleetTestCase):
    def setUp(self):
        super().setUp()
        checkout = mock.patch.dict(os.environ, {create.CHECKOUT_VARIABLE: str(ROOT)})
        checkout.start()
        self.addCleanup(checkout.stop)

    def run_tofu(self, directory, arguments, *, input_text=None):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("AWS_", "PROXMOX_VE_"))}
        env["TF_VAR_state_passphrase"] = PASSPHRASE
        result = subprocess.run(
            [tool("tofu"), *arguments, "-no-color"], cwd=directory, env=env,
            input=input_text, capture_output=True, text=True, check=False, timeout=120)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout

    def validate_tofu(self, directory):
        self.run_tofu(directory, ["init", "-backend=false", "-input=false"])
        self.run_tofu(directory, ["validate"])

    def validate_generated_root(self, expected_nodes):
        create.write_root(self.fleet)
        create.write_input(self.fleet, {})
        root = self.fleet / create.TOFU_DIR
        self.validate_tofu(root)
        installed = (root / ".terraform.lock.hcl").read_text()
        self.assertEqual("aws" in expected_nodes, "/hashicorp/aws" in installed)
        self.assertEqual("proxmox" in expected_nodes, "/bpg/proxmox" in installed)

        # Validate checks the HCL. Console also loads the rendered tfvars.
        expressions = [f"{provider} = keys(var.{provider}_nodes)"
                       for provider in expected_nodes]
        expression = "jsonencode({" + ", ".join(expressions) + "})\n"
        rendered = self.run_tofu(root, ["console"], input_text=expression)
        self.assertEqual(expected_nodes, json.loads(json.loads(rendered)))

    def test_the_aws_only_root_validates(self):
        self.validate_generated_root({"aws": ["builder-1"]})

    def test_the_proxmox_only_root_validates_without_aws(self):
        (self.fleet / "nodes/builder-1.yaml").unlink()
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})

        self.validate_generated_root({"proxmox": ["proxmox-1"]})

    def test_the_mixed_root_validates(self):
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})

        self.validate_generated_root({"aws": ["builder-1"], "proxmox": ["proxmox-1"]})

    def test_the_proxmox_module_validates(self):
        module = self.fleet.parent / "proxmox-node"
        shutil.copytree(ROOT / create.MODULE_PATHS["proxmox_node"], module)

        self.validate_tofu(module)


class RemoteUrlTests(unittest.TestCase):

    def test_ssh_remote_urls_become_https(self):
        self.assertEqual(
            "https://github.com/w3irdrobot/agentfiles.git",
            create._https_url("git@github.com:w3irdrobot/agentfiles.git"))
        self.assertEqual(
            "https://github.com/w3irdrobot/agentfiles.git",
            create._https_url("https://github.com/w3irdrobot/agentfiles.git"))

    def test_an_unhandled_remote_scheme_is_refused(self):
        with self.assertRaises(create.CreateError):
            create._https_url("git@gitlab.example:owner/repo.git")


class OriginCheckTests(unittest.TestCase):
    """The origin check against a real scratch repository."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.repo.parent.mkdir(parents=True, exist_ok=True)
        self.repo.mkdir()
        (self.repo / "file").write_text("hello\n", encoding="utf-8")
        for arguments in (
            ["git", "init", "--bare", "--quiet", str(self.origin)],
            ["git", "-C", str(self.repo), "init", "--quiet"],
            ["git", "-C", str(self.repo), "config", "user.name", "Keel Test"],
            ["git", "-C", str(self.repo), "config", "user.email", "keel@example"],
            ["git", "-C", str(self.repo), "remote", "add", "origin", str(self.origin)],
            ["git", "-C", str(self.repo), "add", "-A"],
            ["git", "-C", str(self.repo), "commit", "--quiet", "-m", "one"],
            ["git", "-C", str(self.repo), "push", "--quiet", "origin", "HEAD"],
        ):
            subprocess.run(arguments, check=True, capture_output=True)
        self.pushed = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True).stdout.strip()
        subprocess.run(
            ["git", "-C", str(self.repo), "commit", "--quiet",
             "--allow-empty", "-m", "two"],
            check=True, capture_output=True)

    def test_a_pushed_revision_is_contained_in_origin(self):
        self.assertTrue(create._origin_contains(self.repo, self.pushed))

    def test_an_unpushed_revision_is_not_contained_in_origin(self):
        head = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True).stdout.strip()

        self.assertFalse(create._origin_contains(self.repo, head))


class BootstrapTests(FleetTestCase):
    def test_a_missing_file_reads_empty(self):
        self.assertEqual({}, create.read_bootstrap(self.fleet / "tofu"))

    def test_a_corrupt_file_is_named(self):
        tofu_dir = self.fleet / "tofu"
        tofu_dir.mkdir()
        (tofu_dir / "bootstrap.json").write_text("{")

        with self.assertRaises(create.CreateError) as caught:
            create.read_bootstrap(tofu_dir)

        self.assertIn("bootstrap.json", str(caught.exception))

    def test_non_string_entries_are_refused(self):
        tofu_dir = self.fleet / "tofu"
        tofu_dir.mkdir()
        (tofu_dir / "bootstrap.json").write_text('{"builder-1": 7}')

        with self.assertRaises(create.CreateError):
            create.read_bootstrap(tofu_dir)

    def test_the_cidr_covers_one_host(self):
        self.assertEqual(
            "198.51.100.7/32",
            create._bootstrap_cidr(ipaddress.ip_address("198.51.100.7")))


class PublicIpTests(unittest.TestCase):
    def test_the_override_is_parsed(self):
        with mock.patch.dict(os.environ, {create.PUBLIC_IP_VARIABLE: "203.0.113.9"}):
            self.assertEqual("203.0.113.9", str(create.public_ip()))

    def test_a_non_address_override_is_refused(self):
        with mock.patch.dict(os.environ, {create.PUBLIC_IP_VARIABLE: "not-an-ip"}):
            with self.assertRaises(create.CreateError) as caught:
                create.public_ip()

        self.assertIn("KEEL_PUBLIC_IP", str(caught.exception))

    def test_a_non_ipv4_override_is_refused(self):
        with mock.patch.dict(os.environ, {create.PUBLIC_IP_VARIABLE: "2001:db8::1"}):
            with self.assertRaises(create.CreateError) as caught:
                create.public_ip()

        message = str(caught.exception)
        self.assertIn("IPv4", message)
        self.assertIn("bootstrap rule", message)

    def test_a_non_ipv4_lookup_response_is_refused(self):
        response = io.BytesIO(b"2001:db8::1\n")

        with mock.patch.dict(os.environ):
            os.environ.pop(create.PUBLIC_IP_VARIABLE, None)
            with mock.patch.object(create.urllib.request, "urlopen",
                                   return_value=response):
                with self.assertRaises(create.CreateError) as caught:
                    create.public_ip()

        self.assertIn("IPv4", str(caught.exception))

    def test_the_lookup_parses_the_response(self):
        response = io.BytesIO(b"203.0.113.9\n")

        with mock.patch.dict(os.environ):
            os.environ.pop(create.PUBLIC_IP_VARIABLE, None)
            with mock.patch.object(create.urllib.request, "urlopen",
                                   return_value=response):
                self.assertEqual("203.0.113.9", str(create.public_ip()))


class CreateTestCase(FleetTestCase):
    """A temp home, onboarded for the fleet, with stub bws and tofu."""

    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.home = root / "home"
        self.home.mkdir()

        self.key = root / "age-key.txt"
        generated = subprocess.run(
            [AGE_KEYGEN, "-o", str(self.key)],
            capture_output=True, text=True)
        self.assertEqual(0, generated.returncode, generated.stderr)

        self.tools_bin = root / "tools" / "bin"
        self.tools_bin.mkdir(parents=True)
        for name, real in (("age", AGE), ("age-keygen", AGE_KEYGEN)):
            os.symlink(real, self.tools_bin / name)
        pinned_python = TOOLS / "bin" / "python3"
        if pinned_python.is_file():
            os.symlink(pinned_python, self.tools_bin / "python3")
        write_executable(self.tools_bin / "bws", BWS_STUB)
        write_executable(self.tools_bin / "tofu", TOFU_STUB)
        self.tofu_log = root / "tofu-calls.jsonl"

        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "KEEL_TOOLS": str(root / "tools"),
            "KEEL_AGE_IDENTITY": str(self.key),
            "KEEL_MODULE_CHECKOUT": str(ROOT),
            "KEEL_PUBLIC_IP": PUBLIC_IP,
            "BWS_ARGV_LOG": str(root / "bws-argv.jsonl"),
            "BWS_VALUES": json.dumps({
                "state-passphrase": PASSPHRASE,
                "github-token": GITHUB_TOKEN,
            }),
            "EXPECTED_TOKEN": TOKEN,
            "EXPECTED_PASSPHRASE": PASSPHRASE,
            "EXPECTED_PROXMOX_TOKEN": PROXMOX_TOKEN,
            "TOFU_LOG": str(self.tofu_log),
            "TOFU_FAIL": "",
        }
        self.onboard()

    def onboard(self):
        result = subprocess.run(
            [*ONBOARD_COMMAND, str(self.fleet)],
            input=TOKEN + "\n",
            capture_output=True, text=True,
            env=self.env, cwd=ROOT, timeout=120, start_new_session=True)
        self.assertEqual(0, result.returncode, result.stderr)

    def run_create(self, node="builder-1", answer="y\n", env=None,
                   extra=()):
        environment = self.env.copy()
        if env:
            environment.update(env)
        return subprocess.run(
            [*CREATE_COMMAND, str(self.fleet), node, *extra],
            input=answer,
            capture_output=True, text=True,
            env=environment, cwd=ROOT, timeout=120, start_new_session=True)

    def run_create_ok(self, **kwargs):
        result = self.run_create(**kwargs)
        self.assertEqual(0, result.returncode, result.stderr)
        return result

    def tofu_calls(self):
        if not self.tofu_log.exists():
            return []
        return [json.loads(line)
                for line in self.tofu_log.read_text().splitlines()]

    def fleet_files(self):
        return {
            path.relative_to(self.fleet): path.read_bytes()
            for path in self.fleet.rglob("*") if path.is_file()
        }


class FlowTests(CreateTestCase):
    def test_create_plans_and_applies_on_confirmation(self):
        result = self.run_create_ok()

        self.assertIn("Apply this plan?", result.stdout)
        calls = self.tofu_calls()
        self.assertEqual(
            [["output", "-json"],
             ["init", "-input=false"],
             ["plan", "-input=false", "-out=keel.tfplan"],
             ["apply", "keel.tfplan"]],
            [call["argv"] for call in calls])
        tofu_dir = self.fleet / "tofu"
        self.assertEqual(str(tofu_dir), calls[0]["cwd"])
        for call in calls:
            self.assertTrue(call["passphrase_ok"], call["argv"])

        input_values = json.loads(
            (tofu_dir / "nodes.auto.tfvars.json").read_text(encoding="utf-8"))
        self.assertEqual(BOOTSTRAP_CIDR,
                         input_values["bootstrap_cidrs"]["builder-1"])
        bootstrap = json.loads(
            (tofu_dir / "bootstrap.json").read_text(encoding="utf-8"))
        self.assertEqual({"builder-1": BOOTSTRAP_CIDR}, bootstrap)
        self.assertFalse((tofu_dir / "keel.tfplan").exists())

    def test_the_passphrase_stays_out_of_argv_files_and_output(self):
        result = self.run_create_ok()

        combined = result.stdout + result.stderr
        self.assertNotIn(PASSPHRASE, combined)
        self.assertNotIn(GITHUB_TOKEN, combined)
        for call in self.tofu_calls():
            for argument in call["argv"]:
                self.assertNotIn(PASSPHRASE, argument)
        for path, content in self.fleet_files().items():
            self.assertNotIn(PASSPHRASE.encode(), content, path)

    def test_declining_applies_nothing(self):
        result = self.run_create_ok(answer="n\n")

        self.assertEqual(
            [["output", "-json"],
             ["init", "-input=false"],
             ["plan", "-input=false", "-out=keel.tfplan"]],
            [call["argv"] for call in self.tofu_calls()])
        self.assertIn("nothing applied", result.stdout)
        self.assertFalse((self.fleet / "tofu" / "keel.tfplan").exists())

    def test_a_failing_plan_never_reaches_the_confirmation(self):
        result = self.run_create(answer="", env={"TOFU_FAIL": "plan"})

        self.assertNotEqual(0, result.returncode)
        self.assertIn("tofu plan failed", result.stderr)
        self.assertEqual(["output", "init", "plan"],
                         [call["argv"][0] for call in self.tofu_calls()])

    def test_a_fleet_that_does_not_validate_is_refused(self):
        (self.fleet / "nodes" / "builder-1.yaml").write_text(
            AWS_NODE + "surprise: true\n")

        result = self.run_create()

        self.assertEqual(1, result.returncode)
        self.assertIn("surprise", result.stderr)
        self.assertEqual([], self.tofu_calls())

    def test_an_unknown_node_is_refused(self):
        result = self.run_create(node="no-such-node")

        self.assertNotEqual(0, result.returncode)
        self.assertIn("no node file for 'no-such-node'", result.stderr)
        self.assertEqual([], self.tofu_calls())

    def test_an_adopted_node_is_never_created(self):
        result = self.run_create(node="mac-mini")

        self.assertNotEqual(0, result.returncode)
        self.assertIn("adopted machines are never created", result.stderr)
        self.assertEqual([], self.tofu_calls())
        self.assertFalse((self.fleet / "tofu").exists())

    def test_proxmox_only_create_passes_the_token_in_the_environment(self):
        (self.fleet / "nodes/builder-1.yaml").unlink()
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})
        values = {
            "state-passphrase": PASSPHRASE,
            "proxmox-api-token": PROXMOX_TOKEN,
            "github-token": GITHUB_TOKEN,
            "kache-s3-access-key": "cache-access-test-canary",
            "kache-s3-secret-key": "cache-secret-test-canary",
        }
        # An invalid IP forces failure if the Proxmox path attempts AWS bootstrap.
        result = self.run_create_ok(node="proxmox-1", env={
            "BWS_VALUES": json.dumps(values), "KEEL_PUBLIC_IP": "not-an-ip",
        })

        calls = self.tofu_calls()
        self.assertEqual(["output", "init", "plan", "apply"],
                         [call["argv"][0] for call in calls])
        for call in calls:
            # `tofu output` only reads state; it runs without the token.
            if call["argv"][0] == "output":
                continue
            self.assertTrue(call["proxmox_token_ok"])
            for argument in call["argv"]:
                self.assertNotIn(PROXMOX_TOKEN, argument)
        for path, content in self.fleet_files().items():
            self.assertNotIn(PROXMOX_TOKEN.encode(), content, path)
        self.assertNotIn(PROXMOX_TOKEN, result.stdout + result.stderr)
        self.assertFalse((self.fleet / "tofu/bootstrap.json").exists())

    def test_a_fleet_without_the_state_passphrase_secret_is_refused(self):
        self.write_fleet(fleet_yaml=FLEET_YAML.replace(
            "  - state-passphrase\n", ""), nodes={"builder-1.yaml": AWS_NODE})
        self.env["BWS_VALUES"] = json.dumps({"github-token": GITHUB_TOKEN})

        result = self.run_create()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("'state-passphrase'", result.stderr)
        self.assertEqual([], self.tofu_calls())

    def test_a_non_ipv4_address_stops_before_bootstrap_state(self):
        result = self.run_create(env={"KEEL_PUBLIC_IP": "2001:db8::1"})

        self.assertNotEqual(0, result.returncode)
        self.assertIn("IPv4", result.stderr)
        self.assertFalse((self.fleet / "tofu" / "bootstrap.json").exists())
        self.assertEqual([], self.tofu_calls())

    def test_a_fleet_that_is_not_onboarded_stops_before_tofu(self):
        (self.home / ".config/keel/tokens/fleet.age").unlink()

        result = self.run_create()

        self.assertNotEqual(0, result.returncode)
        self.assertIn(
            "this machine isn't onboarded for fleet; run keel-onboard",
            result.stderr)
        self.assertEqual([], self.tofu_calls())


# What `tofu output -json` prints once builder-1 exists in state: the
# recorded OpenTofu output fixture — the node keel-configure has already
# closed the bootstrap rule for — wrapped the way the stub answers `output`.
RECORDED_OUTPUT = json.loads(
    (ROOT / "tests/fixtures/keel-tofu-output.json").read_text(
        encoding="utf-8"))
CREATED_OUTPUT = json.dumps({
    "aws_nodes": {"value": {
        "builder-1": RECORDED_OUTPUT["aws_nodes"]["value"]["builder-1"]}},
})


class ReopenTests(CreateTestCase):
    def bootstrap_file(self):
        return json.loads(
            (self.fleet / "tofu/bootstrap.json").read_text(encoding="utf-8"))

    def rendered_cidrs(self):
        values = json.loads(
            (self.fleet / "tofu/nodes.auto.tfvars.json").read_text(
                encoding="utf-8"))
        return values.get("bootstrap_cidrs")

    def test_a_later_create_does_not_reopen_a_closed_port(self):
        # A second aws node keeps its own entry; builder-1, already created
        # and closed, must not get one back.
        self.write_fleet(nodes={
            "builder-1.yaml": AWS_NODE,
            "builder-2.yaml": AWS_NODE.replace("builder-1", "builder-2"),
            "mac-mini.yaml": ADOPT_NODE,
        })
        (self.fleet / "tofu").mkdir(exist_ok=True)
        create.write_bootstrap(self.fleet / "tofu",
                               {"builder-2": "198.51.100.9/32"})

        self.run_create_ok(env={"TOFU_OUTPUT": CREATED_OUTPUT})

        self.assertEqual(self.bootstrap_file(), {"builder-2": "198.51.100.9/32"})
        self.assertEqual(self.rendered_cidrs(), {"builder-2": "198.51.100.9/32"})

    def test_a_declined_apply_does_not_poison_the_bootstrap_state(self):
        self.write_fleet(nodes={
            "builder-1.yaml": AWS_NODE,
            "builder-2.yaml": AWS_NODE.replace("builder-1", "builder-2"),
            "mac-mini.yaml": ADOPT_NODE,
        })
        declined = self.run_create_ok(node="builder-1", answer="n\n")

        self.assertIn("nothing applied", declined.stdout)
        # bootstrap.json is the record of what AWS has; a declined apply
        # changed nothing there, and the generated input goes back to
        # saying no rule exists.
        self.assertFalse((self.fleet / "tofu/bootstrap.json").exists())
        self.assertEqual(self.rendered_cidrs(), {})

        # So a later create for another node cannot reopen builder-1's port.
        self.run_create_ok(node="builder-2")
        self.assertEqual(self.bootstrap_file(),
                         {"builder-2": BOOTSTRAP_CIDR})
        self.assertEqual(self.rendered_cidrs(), {"builder-2": BOOTSTRAP_CIDR})

    def test_a_failed_apply_restores_the_generated_input(self):
        failed = self.run_create(env={"TOFU_FAIL": "apply"})

        self.assertNotEqual(0, failed.returncode)
        self.assertFalse((self.fleet / "tofu/bootstrap.json").exists())
        self.assertEqual(self.rendered_cidrs(), {})

    def test_reopen_ssh_opens_the_port_again(self):
        self.run_create_ok(env={"TOFU_OUTPUT": CREATED_OUTPUT},
                           extra=("--reopen-ssh",))

        self.assertEqual(self.bootstrap_file(), {"builder-1": BOOTSTRAP_CIDR})
        self.assertEqual(self.rendered_cidrs(), {"builder-1": BOOTSTRAP_CIDR})

    def test_reopen_ssh_is_refused_for_proxmox_nodes(self):
        (self.fleet / "nodes/builder-1.yaml").unlink()
        self.write_fleet(PROXMOX_FLEET, nodes={"proxmox-1.yaml": PROXMOX_NODE})

        result = self.run_create(node="proxmox-1", extra=("--reopen-ssh",))

        self.assertNotEqual(0, result.returncode)
        self.assertIn("only aws nodes have one", result.stderr)
        self.assertEqual([], self.tofu_calls())


if __name__ == "__main__":
    unittest.main()
