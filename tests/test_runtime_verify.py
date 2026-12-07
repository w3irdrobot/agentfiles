"""Runtime role verification checks: credentials profile keys and container storage.

A credentials file with the cache profile header but no keys in it is
broken, not done. That check is gated on a node with a bucket, which the
container test does not configure, so it runs the task's real awk program
(read straight from the role) against fixture files instead.

The container storage checks run through the pinned ansible-playbook
against the role's own verify_containers.yml tasks, once per layout: a plain
directory (no data volume) and a symlink into /srv/agent-data.
"""

import getpass
import grp
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"
VERIFY_TASKS = REPO / "keel/ansible/roles/runtime/tasks/verify.yml"
CHECK_TASK = "Check the cache profile carries both credential keys"

CONTAINER_VERIFY_PLAYBOOK = """\
- name: Verify runtime container storage layout
  hosts: localhost
  gather_facts: true
  tasks:
    - name: Run the runtime container storage checks
      ansible.builtin.import_role:
        name: runtime
        tasks_from: verify_containers
"""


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


_ANSIBLE_PLAYBOOK = find_ansible_playbook()
if not _ANSIBLE_PLAYBOOK and os.environ.get("CI"):
    raise RuntimeError(
        "ansible-playbook not available; the Ansible job builds keel-tools, "
        "which include it")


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


@unittest.skipUnless(_ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class ContainerStorageVerifyTest(unittest.TestCase):
    def setUp(self):
        self.user = getpass.getuser()
        try:
            self.group_gid = grp.getgrnam(self.user).gr_gid
        except KeyError:
            self.skipTest(f"no group named {self.user!r} on this host")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.home = self.tmpdir / "home"
        self.share_dir = self.home / ".local" / "share"
        self.share_dir.mkdir(parents=True)
        self.containers = self.share_dir / "containers"

    def own_as_user(self, path):
        """Give a temp path the user's own group, which the role checks by name."""
        if os.getgid() != self.group_gid:
            os.lchown(path, -1, self.group_gid)

    def run_verify(self):
        playbook = self.tmpdir / "verify_containers.yml"
        playbook.write_text(CONTAINER_VERIFY_PLAYBOOK, encoding="utf-8")
        cfg = self.tmpdir / "ansible.cfg"
        cfg.write_text(
            "[defaults]\ninterpreter_python = auto_silent\n"
            "no_target_syslog = True\n",
            encoding="utf-8")
        env = os.environ.copy()
        env["ANSIBLE_CONFIG"] = str(cfg)
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        extra_vars = json.dumps({
            "keel_execution_user": self.user,
            "keel_execution_user_home": str(self.home),
        })
        return subprocess.run(
            [_ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
             "-e", extra_vars, str(playbook)],
            capture_output=True, text=True, env=env, check=False)

    def assert_verify_passes(self):
        result = self.run_verify()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("changed=0", result.stdout)

    def assert_verify_fails(self):
        result = self.run_verify()
        self.assertNotEqual(result.returncode, 0,
                            result.stdout + result.stderr)

    def test_symlink_to_user_owned_directory_passes(self):
        mount = self.tmpdir / "srv" / "agent-data" / "containers"
        mount.mkdir(parents=True)
        self.own_as_user(mount)
        self.containers.symlink_to(mount)
        self.own_as_user(self.containers)

        self.assert_verify_passes()

    def test_plain_user_owned_directory_passes(self):
        self.containers.mkdir()
        self.own_as_user(self.containers)

        self.assert_verify_passes()

    def test_dangling_symlink_fails(self):
        self.containers.symlink_to(self.tmpdir / "missing")
        self.own_as_user(self.containers)

        self.assert_verify_fails()

    def test_symlink_to_regular_file_fails(self):
        target = self.tmpdir / "not-a-directory"
        target.write_text("file\n", encoding="utf-8")
        self.own_as_user(target)
        self.containers.symlink_to(target)
        self.own_as_user(self.containers)

        self.assert_verify_fails()

    def test_symlink_to_root_owned_directory_fails(self):
        if os.geteuid() == 0:
            self.skipTest("cannot test non-user ownership as root")
        self.containers.symlink_to(Path("/etc"))
        self.own_as_user(self.containers)

        self.assert_verify_fails()

    def test_missing_container_storage_fails(self):
        self.assert_verify_fails()


if __name__ == "__main__":
    unittest.main()
