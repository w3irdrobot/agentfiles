"""State and plan encryption, exercised with the real tofu.

A minimal root with only a terraform_data resource is applied by the pinned
tofu with the passphrase in the environment; the state and plan files must
not contain the resource's input, and a run with the wrong passphrase must
fail. The encryption block is taken verbatim from keel-create's root
template, so what is tested is what the fleet roots actually use.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
ROOT_TEMPLATE = ROOT / "keel/tofu/root-template/main.tf"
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


ENCRYPTION_BLOCK = _encryption_block(ROOT_TEMPLATE.read_text(encoding="utf-8"))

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


if __name__ == "__main__":
    unittest.main()
