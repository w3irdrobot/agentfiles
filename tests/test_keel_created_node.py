"""A created node's OpenTofu output: recorded, and live against real tofu.

The stand-in root mirrors the fleet root keel-create generates — encrypted
state, one resource per node, one resource per open bootstrap CIDR, and the
same `aws_nodes` output shape — without the AWS provider, so a real local
apply can drive keel's readers. The committed fixture under tests/fixtures
is `tofu output -json` recorded from one of those applies; the live test
keeps it honest.
"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "keel/lib"
FIXTURE = ROOT / "tests/fixtures/keel-tofu-output.json"
ROOT_TEMPLATE = ROOT / "keel/tofu/root-template/main.tf"

PASSPHRASE = "a test passphrase at least sixteen characters"

BOOTSTRAP_CIDR = "198.51.100.7/32"


def _load_keel_modules():
    """Load keel's flat-layout modules under their own names."""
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
    return loaded["create"], loaded["configure"]


create, configure = _load_keel_modules()


def _encryption_block(text):
    """The root template's encryption block, verbatim, so the stand-in root
    cannot drift from the roots keel-create generates."""
    start = text.index("encryption {")
    depth = 0
    for index, character in enumerate(text[start:], start):
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    raise AssertionError("the root template's encryption block never closes")


# The stand-in root: the same encryption, node resources, bootstrap-rule
# resources, and aws_nodes output shape as the generated fleet root, with
# terraform_data standing in for the AWS resources.
STAND_IN_ROOT = f"""\
terraform {{
  required_version = ">= 1.13"

{textwrap.indent(_encryption_block(ROOT_TEMPLATE.read_text(encoding="utf-8")), "  ")}
}}

variable "state_passphrase" {{
  sensitive = true
  type      = string
}}

variable "aws_nodes" {{
  type = map(object({{
    instance_type = string
  }}))
  default = {{}}
}}

variable "bootstrap_cidrs" {{
  type    = map(string)
  default = {{}}
}}

resource "terraform_data" "node" {{
  for_each = var.aws_nodes
  input    = each.value.instance_type
}}

resource "terraform_data" "bootstrap_rule" {{
  for_each = var.bootstrap_cidrs
  input    = each.value
}}

output "aws_nodes" {{
  value = {{ for name, node in terraform_data.node : name => {{
    address        = "203.0.113.10"
    admin_user     = "w3irdrobot"
    data_volume_id = "vol-${{substr(md5(name), 0, 17)}}"
    provider_id    = "i-${{name}}"
  }} }}
}}
"""

NODES = {"builder-1": {"instance_type": "c7i.4xlarge"},
         "builder-2": {"instance_type": "c7i.4xlarge"}}


def real_tofu():
    tools = Path(os.environ.get(
        "KEEL_TOOLS", Path.home() / ".local/state/keel/tools"))
    pinned = tools / "bin" / "tofu"
    if pinned.is_file():
        return str(pinned)
    return shutil.which("tofu")


TOFU = real_tofu()


class StandInRoot:
    """A stand-in fleet root applied with the real tofu."""

    def __init__(self, path):
        self.dir = path
        self.dir.mkdir(parents=True)
        (self.dir / "main.tf").write_text(STAND_IN_ROOT, encoding="utf-8")

    def run(self, arguments, *, passphrase=PASSPHRASE, check=True):
        env = os.environ.copy()
        if passphrase is None:
            env.pop("TF_VAR_state_passphrase", None)
        else:
            env["TF_VAR_state_passphrase"] = passphrase
        result = subprocess.run(
            [TOFU, *arguments], cwd=str(self.dir), env=env,
            capture_output=True, text=True, timeout=120, check=False)
        if check and result.returncode != 0:
            raise AssertionError(
                f"tofu {arguments} failed:\n{result.stdout}\n{result.stderr}")
        return result

    def apply(self, *, nodes=NODES, cidrs=None):
        arguments = ["apply", "-auto-approve", "-input=false"]
        if nodes is not None:
            arguments.append(f"-var=aws_nodes={json.dumps(nodes)}")
        if cidrs is not None:
            arguments.append(f"-var=bootstrap_cidrs={json.dumps(cidrs)}")
        return self.run(arguments)

    def state_list(self):
        listing = self.run(["state", "list"])
        return sorted(listing.stdout.split())

    def rule_inputs(self):
        state = json.loads(self.run(["show", "-json"]).stdout)
        resources = state["values"]["root_module"]["resources"]
        return {resource["address"]: resource["values"]["input"]
                for resource in resources
                if "bootstrap_rule" in resource["address"]}

    def raw_output(self):
        return self.run(["output", "-json"]).stdout


@unittest.skipUnless(TOFU, "real tofu not available; build .#keel-tools")
class StandInRootTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # keel reads a fleet's root from <fleet>/tofu, so the stand-in lives
        # there and root_outputs sees the layout it expects.
        self.fleet = Path(temporary.name)
        self.root = StandInRoot(self.fleet / "tofu")

    def test_bootstrap_on_renders_the_rule_for_one_cidr(self):
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})

        rule = ('terraform_data.bootstrap_rule["builder-1"]')
        self.assertIn(rule, self.root.state_list())
        self.assertEqual(self.root.rule_inputs(), {rule: BOOTSTRAP_CIDR})
        self.assertNotIn('terraform_data.bootstrap_rule["builder-2"]',
                         self.root.state_list())

    def test_root_outputs_reads_the_created_nodes(self):
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})

        outputs = create.root_outputs(self.fleet, PASSPHRASE)

        self.assertEqual(
            set(outputs["aws_nodes"]["builder-1"]),
            {"address", "admin_user", "data_volume_id", "provider_id"})
        self.assertEqual(outputs["aws_nodes"]["builder-1"]["address"],
                         "203.0.113.10")
        self.assertRegex(outputs["aws_nodes"]["builder-1"]["data_volume_id"],
                         "^vol-[0-9a-f]{17}$")
        self.assertIn("builder-2", outputs["aws_nodes"])

    def test_bootstrap_off_renders_no_rule_and_a_rerun_keeps_it_off(self):
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})
        self.root.apply(cidrs={})

        self.assertEqual(self.root.rule_inputs(), {})
        rerun = self.root.apply(cidrs={})
        self.assertIn("0 added, 0 changed, 0 destroyed", rerun.stdout)

    def test_closing_the_rule_keeps_the_node_in_output(self):
        # keel-create refuses to reopen a closed port for a node it can still
        # see in output, so closing must not drop the node from it.
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})
        self.root.apply(cidrs={})

        outputs = create.root_outputs(self.fleet, PASSPHRASE)
        self.assertIn("builder-1", outputs["aws_nodes"])

    def test_a_root_no_apply_touched_has_no_outputs(self):
        self.assertEqual(create.root_outputs(self.fleet, PASSPHRASE), {})

    def test_a_wrong_passphrase_is_refused_without_its_value(self):
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})
        wrong = "a wrong passphrase, also sixteen"

        with self.assertRaises(create.CreateError) as raised:
            create.root_outputs(self.fleet, wrong)
        message = str(raised.exception)
        self.assertIn("decryption failed", message)
        self.assertNotIn(wrong, message)

    def test_no_fleet_root_says_run_keel_create_first(self):
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(create.CreateError) as raised:
                create.root_outputs(empty, PASSPHRASE)
        self.assertIn("run keel-create first", str(raised.exception))

    def test_the_recorded_fixture_matches_a_fresh_apply(self):
        self.root.apply(cidrs={"builder-1": BOOTSTRAP_CIDR})

        recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(recorded, json.loads(self.root.raw_output()))


class RecordedOutputTest(unittest.TestCase):
    """The committed recording of `tofu output -json`, through keel's readers.

    Runs without tofu: the fixture is the real producer's output shape.
    """

    def test_created_node_connection_reads_the_recording(self):
        outputs = create._output_values(
            json.loads(FIXTURE.read_text(encoding="utf-8")))

        with mock.patch.object(configure.create, "root_outputs",
                               lambda _fleet_dir, _passphrase: outputs):
            with mock.patch.object(configure, "tailnet_address",
                                   lambda _node_name: None):
                host, user, device, volume_id = \
                    configure.created_node_connection(
                        "fleet", "builder-1", "aws",
                        {"state-passphrase": PASSPHRASE})

        self.assertEqual(host, "203.0.113.10")
        self.assertEqual(user, "w3irdrobot")
        # The recording is an AWS node: a volume ID to resolve on the node,
        # and no device path of its own.
        self.assertEqual(device, "")
        self.assertRegex(volume_id, "^vol-[0-9a-f]{17}$")

    def test_a_node_missing_from_the_recording_needs_keel_create(self):
        outputs = create._output_values(
            json.loads(FIXTURE.read_text(encoding="utf-8")))

        with mock.patch.object(configure.create, "root_outputs",
                               lambda _fleet_dir, _passphrase: outputs):
            with self.assertRaises(configure.ConfigureError) as raised:
                configure.created_node_connection(
                    "fleet", "builder-9", "aws",
                    {"state-passphrase": PASSPHRASE})
        self.assertIn("run keel-create first", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
