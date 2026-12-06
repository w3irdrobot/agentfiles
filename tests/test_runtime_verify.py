"""The runtime verify checks must fail on a broken credentials file.

A credentials file with the cache profile header but no keys in it is
broken, not done. The check lives in the role's verify tasks, gated on a
node with a bucket, which the container test does not configure -- so this
test runs the task's real awk program (read straight from the role) against
fixture files.
"""

from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
VERIFY_TASKS = REPO / "keel/ansible/roles/runtime/tasks/verify.yml"
CHECK_TASK = "Check the cache profile carries both credential keys"


def find_task(node, name):
    if isinstance(node, list):
        for item in node:
            found = find_task(item, name)
            if found is not None:
                return found
        return None
    if isinstance(node, dict):
        if node.get("name") == name:
            return node
        for value in node.values():
            found = find_task(value, name)
            if found is not None:
                return found
    return None


def awk_argv():
    document = yaml.safe_load(VERIFY_TASKS.read_text(encoding="utf-8"))
    task = find_task(document, CHECK_TASK)
    if task is None:
        raise AssertionError(f"no {CHECK_TASK!r} task in {VERIFY_TASKS}")
    argv = task["ansible.builtin.command"]["argv"]
    defaults_path = REPO / "keel/ansible/roles/runtime/defaults/main.yml"
    defaults = yaml.safe_load(defaults_path.read_text(encoding="utf-8"))
    profile = defaults["keel_kache_aws_profile"]
    program = argv[1].replace("{{ keel_kache_aws_profile }}", profile)
    return [argv[0], program]


GOOD_FILE = """\
# BEGIN keel kache credentials
[keel]
aws_access_key_id = AKIAEXAMPLE
aws_secret_access_key = secret-example
# END keel kache credentials
"""

HEADER_ONLY_FILE = """\
# BEGIN keel kache credentials
[keel]
# END keel kache credentials
"""

BLANK_VALUES_FILE = """\
# BEGIN keel kache credentials
[keel]
aws_access_key_id =
aws_secret_access_key =
# END keel kache credentials
"""

KEYS_IN_ANOTHER_PROFILE = """\
[other]
aws_access_key_id = AKIAEXAMPLE
aws_secret_access_key = secret-example
[keel]
"""


class CredentialsProfileKeysTest(unittest.TestCase):
    def run_check(self, contents):
        with tempfile.TemporaryDirectory() as tmp:
            credentials = Path(tmp) / "credentials"
            credentials.write_text(contents, encoding="utf-8")
            argv = awk_argv() + [str(credentials)]
            result = subprocess.run(argv, capture_output=True, text=True,
                                     check=False)
            self.assertEqual(result.stdout, "",
                             "the check must not print the credential values")
            return result.returncode

    def test_a_complete_profile_passes(self):
        self.assertEqual(self.run_check(GOOD_FILE), 0)

    def test_a_header_only_profile_fails(self):
        self.assertNotEqual(self.run_check(HEADER_ONLY_FILE), 0)

    def test_blank_credential_values_fail(self):
        self.assertNotEqual(self.run_check(BLANK_VALUES_FILE), 0)

    def test_keys_in_another_profile_do_not_count(self):
        self.assertNotEqual(self.run_check(KEYS_IN_ANOTHER_PROFILE), 0)


if __name__ == "__main__":
    unittest.main()
