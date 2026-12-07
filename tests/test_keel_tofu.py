"""State and plan encryption, exercised with the real tofu.

A minimal root with only a terraform_data resource is applied by the pinned
tofu with the passphrase in the environment; the state and plan files must
not contain the resource's input, and a run with the wrong passphrase must
fail. The encryption block is taken verbatim from keel-create's root
template, so what is tested is what the fleet roots actually use.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
ROOT_TEMPLATE = ROOT / "keel/tofu/root-template"
ROOT_MAIN = ROOT_TEMPLATE / "main.tf"
AWS_NODE_MODULE = ROOT / "keel/tofu/modules/aws-node"
AWS_NODE_MAIN = AWS_NODE_MODULE / "main.tf"
AWS_NODE_VARIABLES = AWS_NODE_MODULE / "variables.tf"


def _variable_default(path, name):
    """The default expression of a string variable in a .tf file.

    Undoes the HCL escaping, which doubles backslashes inside a quoted
    string, so the value is the regex the provider will actually see.
    """
    text = path.read_text(encoding="utf-8")
    match = re.search(
        r'variable "' + re.escape(name) + r'"\s*\{.*?default\s*=\s*"([^"]*)"',
        text, re.DOTALL)
    if not match:
        raise AssertionError(f"variable {name!r} with a string default not found in {path}")
    return match.group(1).replace("\\\\", "\\").replace('\\"', '"')
TOOLS = Path(os.environ.get(
    "KEEL_TOOLS", Path.home() / ".local/state/keel/tools"))

# The canary is the terraform_data input string; it must never appear in
# the state or plan file. The passphrases are test values, not secrets, but
# they must be at least 16 characters for the pbkdf2 key provider.
CANARY = "keel-encryption-canary-2f6a1c"
PASSPHRASE = "a test passphrase at least sixteen characters"
WRONG_PASSPHRASE = "a different passphrase also sixteen chars"


def _encryption_block(text):
    """The template's encryption block, verbatim, so this test cannot drift
    from the root keel-create generates."""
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


ENCRYPTION_BLOCK = _encryption_block(ROOT_MAIN.read_text(encoding="utf-8"))

ROOT_TF = f"""\
terraform {{
  required_version = ">= 1.13"

{textwrap.indent(ENCRYPTION_BLOCK, "  ")}
}}

variable "state_passphrase" {{
  sensitive = true
  type      = string
}}

resource "terraform_data" "canary" {{
  input = "{CANARY}"
}}
"""


def tool(name):
    pinned = TOOLS / "bin" / name
    if pinned.is_file() and os.access(pinned, os.X_OK):
        return str(pinned)
    return shutil.which(name)


TOFU = tool("tofu")


@unittest.skipUnless(TOFU, "real tofu not available; build .#keel-tools")
class EncryptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "main.tf").write_text(ROOT_TF)

    def run_tofu(self, arguments, passphrase=PASSPHRASE):
        env = os.environ.copy()
        if passphrase is not None:
            env["TF_VAR_state_passphrase"] = passphrase
        else:
            env.pop("TF_VAR_state_passphrase", None)
        return subprocess.run(
            [TOFU, *arguments],
            cwd=str(self.root), env=env,
            capture_output=True, text=True, timeout=120, check=False)

    def apply_once(self):
        init = self.run_tofu(["init", "-input=false"])
        self.assertEqual(0, init.returncode, init.stderr)
        applied = self.run_tofu(["apply", "-auto-approve", "-input=false"])
        self.assertEqual(0, applied.returncode, applied.stderr)

    def test_an_applied_state_is_encrypted(self):
        self.apply_once()

        state = (self.root / "terraform.tfstate").read_bytes()
        self.assertNotIn(CANARY.encode(), state)
        self.assertNotIn(PASSPHRASE.encode(), state)

    def test_a_saved_plan_is_encrypted(self):
        self.apply_once()

        planned = self.run_tofu(["plan", "-input=false", "-out=plan.tfplan"])
        self.assertEqual(0, planned.returncode, planned.stderr)
        plan = (self.root / "plan.tfplan").read_bytes()
        self.assertNotIn(CANARY.encode(), plan)
        self.assertNotIn(PASSPHRASE.encode(), plan)

    def test_a_wrong_passphrase_cannot_read_the_state(self):
        self.apply_once()

        planned = self.run_tofu(
            ["plan", "-input=false"], passphrase=WRONG_PASSPHRASE)

        self.assertNotEqual(0, planned.returncode)
        output = planned.stdout + planned.stderr
        self.assertNotIn(CANARY, output)
        self.assertNotIn(PASSPHRASE, output)
        self.assertNotIn(WRONG_PASSPHRASE, output)

    def test_the_right_passphrase_still_reads_the_state(self):
        self.apply_once()

        planned = self.run_tofu(["plan", "-input=false"])

        self.assertEqual(0, planned.returncode, planned.stderr)

    def test_tofu_refuses_to_run_without_the_passphrase(self):
        # The variable has no default, so a bare tofu run cannot read or
        # write this root's state; the passphrase must come from the
        # environment, which is how keel-create passes it.
        initialized = self.run_tofu(["init", "-input=false"], passphrase=None)

        self.assertNotEqual(0, initialized.returncode)
        self.assertIn("state_passphrase", initialized.stderr)

    def test_the_template_enforces_state_and_plan_encryption(self):
        # The block under test comes verbatim from the root template, so a
        # silent weakening of it would otherwise pass the apply tests.
        self.assertEqual(2, ENCRYPTION_BLOCK.count("enforced = true"))
        self.assertIn("key_provider \"pbkdf2\"", ENCRYPTION_BLOCK)
        self.assertIn("method \"aes_gcm\"", ENCRYPTION_BLOCK)


@unittest.skipUnless(TOFU, "real tofu not available; build .#keel-tools")
class AwsNodeModuleTest(unittest.TestCase):
    """The AWS root, rendered the way keel-create renders it.

    Copies the root template, points the module sources at this checkout,
    and asks the real tofu to validate it; the aws provider is fetched from
    the registry, so this needs network access.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("main.tf", "variables.tf", "aws.tf"):
            text = (ROOT_TEMPLATE / name).read_text(encoding="utf-8")
            text = text.replace(
                "__KEEL_AWS_NETWORK_SOURCE__",
                str(ROOT / "keel/tofu/modules/aws-network"))
            text = text.replace(
                "__KEEL_AWS_NODE_SOURCE__",
                str(ROOT / "keel/tofu/modules/aws-node"))
            (self.root / name).write_text(text, encoding="utf-8")

    def run_tofu(self, arguments):
        env = os.environ.copy()
        env["TF_VAR_state_passphrase"] = PASSPHRASE
        return subprocess.run(
            [TOFU, *arguments],
            cwd=str(self.root), env=env,
            capture_output=True, text=True, timeout=600, check=False)

    def test_the_aws_root_validates(self):
        init = self.run_tofu(["init", "-backend=false", "-input=false"])
        self.assertEqual(0, init.returncode, init.stdout + init.stderr)
        validate = self.run_tofu(["validate", "-no-color"])
        self.assertEqual(0, validate.returncode,
                         validate.stdout + validate.stderr)

    def test_the_aws_instance_ignores_ami_drift(self):
        # The rendered root only instantiates the module, so the lifecycle
        # block is asserted on the module source the root points at.
        source = AWS_NODE_MAIN.read_text(encoding="utf-8")
        instance = source.split('resource "aws_instance" "node" {', 1)[1]
        self.assertRegex(
            instance,
            r"lifecycle\s*\{\s*ignore_changes\s*=\s*\[\s*ami\s*\]",
            "aws_instance.node must ignore ami changes so a newer Fedora "
            "image never forces a replacement")

    def test_the_ami_name_regex_admits_only_ga_images(self):
        # The default is asserted, not a copy, so the test cannot drift
        # from what the module ships. Python's re stands in for RE2, which
        # agrees on this pattern (no backreferences or lookarounds).
        regex = _variable_default(AWS_NODE_VARIABLES, "ami_name_regex")
        pattern = re.compile(regex)
        ga = [
            "Fedora-Cloud-Base-AmazonEC2.x86_64-43-1.6",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-40-1.14",
            # Published AMIs append the hypervisor, region, and volume type.
            "Fedora-Cloud-Base-AmazonEC2.x86_64-40-20240622.0",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-40-20240622.0-hvm-us-east-2-gp3-0",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-41-20250115.0-hvm-eu-central-1-gp3-0",
        ]
        not_ga = [
            # Rawhide keeps the prefix but carries a word, not a build.
            "Fedora-Cloud-Base-AmazonEC2.x86_64-Rawhide-20251119.0",
            # Branched/prerelease shapes.
            "Fedora-Cloud-Base-AmazonEC2.x86_64-45-Prerelease-1.3",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-45_Beta-1.3",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-43-Beta-1.2",
            # A prerelease must not slip in behind the AMI suffix either.
            "Fedora-Cloud-Base-AmazonEC2.x86_64-Rawhide-20251119.0-hvm-us-east-2-gp3-0",
            "Fedora-Cloud-Base-AmazonEC2.x86_64-45_Beta-1.3-hvm-us-east-2-gp3-0",
            # Another architecture or image family must not sneak in.
            "Fedora-Cloud-Base-aarch64.x86_64-43-1.6",
            "Fedora-Cloud-Base-AmazonEC2.aarch64-43-1.6",
            "Fedora-Workstation-AmazonEC2.x86_64-43-1.6",
        ]
        for name in ga:
            with self.subTest(accepts=name):
                self.assertIsNotNone(pattern.fullmatch(name),
                                     f"{name!r} is a GA image name")
        for name in not_ga:
            with self.subTest(rejects=name):
                self.assertIsNone(pattern.fullmatch(name),
                                  f"{name!r} is not a GA image name")

    def test_the_ami_lookup_applies_the_regex_after_a_coarse_filter(self):
        source = AWS_NODE_MAIN.read_text(encoding="utf-8")
        lookup = source.split('data "aws_ami" "fedora" {', 1)[1].split("\n}\n", 1)[0]
        self.assertIn("name_regex", lookup)
        self.assertIn('values = ["Fedora-Cloud-Base-AmazonEC2.x86_64-*"]',
                      lookup)


if __name__ == "__main__":
    unittest.main()
