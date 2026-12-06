"""Secrets must not reach Ansible's output.

Two checks: every task under keel/ansible that references a KEEL_SECRET_*
environment variable carries no_log, and a real ansible-playbook run shows a
no_log'd sentinel stays out of stdout and stderr.
"""

import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
ANSIBLE_TREE = REPO / "keel/ansible"
ROLES = ANSIBLE_TREE / "roles"
SENTINEL = "sentinel-value-0f8a1b2c3d4e5f60718293a4b5c6d7e8"
SECRET_LOOKUP = "{{ lookup('ansible.builtin.env', 'KEEL_SECRET_GITHUB_TOKEN') }}"


def leaks(node, protected=False):
    """Return the strings that reference a KEEL_SECRET_ outside no_log."""
    if isinstance(node, dict):
        protected = protected or node.get("no_log") is True
        found = []
        for value in node.values():
            found.extend(leaks(value, protected))
        return found
    if isinstance(node, list):
        found = []
        for item in node:
            found.extend(leaks(item, protected))
        return found
    if isinstance(node, str) and "KEEL_SECRET_" in node and not protected:
        return [node]
    return []


class SecretTaskScanTest(unittest.TestCase):
    def yaml_files(self):
        return sorted(ANSIBLE_TREE.rglob("*.yml")) + sorted(
            ANSIBLE_TREE.rglob("*.yaml"))

    def test_every_yaml_task_with_a_secret_is_no_log(self):
        offenders = []
        for path in self.yaml_files():
            try:
                documents = list(yaml.safe_load_all(path.read_text(
                    encoding="utf-8")))
            except yaml.YAMLError as error:
                self.fail(f"{path}: not parseable: {error}")
            for document in documents:
                for leak in leaks(document):
                    offenders.append(f"{path}: {leak!r}")
        self.assertEqual(offenders, [])

    def test_the_scanner_flags_an_unprotected_secret(self):
        document = [{
            "name": "leaky task",
            "ansible.builtin.debug": {
                "msg": SECRET_LOOKUP,
            },
        }]
        self.assertTrue(leaks(document))

    def test_the_scanner_accepts_no_log(self):
        document = [{
            "name": "quiet task",
            "no_log": True,
            "ansible.builtin.debug": {
                "msg": SECRET_LOOKUP,
            },
        }]
        self.assertEqual(leaks(document), [])

    def test_the_scanner_accepts_block_level_no_log(self):
        document = [{
            "name": "quiet block",
            "block": [{
                "name": "inner task",
                "ansible.builtin.debug": {
                    "msg": SECRET_LOOKUP,
                },
            }],
            "no_log": True,
        }]
        self.assertEqual(leaks(document), [])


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


PLAYBOOK = """\
- name: Consume the sentinel secret
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Read the sentinel into a fact
      ansible.builtin.set_fact:
        keel_sentinel: "{{ lookup('ansible.builtin.env', 'KEEL_SECRET_SENTINEL') }}"
      no_log: true

    - name: Report the length, not the value
      ansible.builtin.debug:
        msg: "sentinel length is {{ keel_sentinel | length }}"
"""


# Drives the runtime role's real credentials tasks with sentinel values.
# The write and the removal both carry the values, so both must be no_log:
# with ANSIBLE_DIFF_ALWAYS=1 the removal diff would otherwise quote the
# values it deletes.
CREDENTIALS_PLAYBOOK = """\
- name: Exercise the Kache credentials tasks with a sentinel
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply the runtime credentials tasks
      ansible.builtin.import_role:
        name: runtime
        tasks_from: credentials
"""


_ANSIBLE_PLAYBOOK = find_ansible_playbook()
if not _ANSIBLE_PLAYBOOK and os.environ.get("CI"):
    raise RuntimeError(
        "ansible-playbook not available; the Ansible job builds keel-tools, "
        "which include it")


@unittest.skipUnless(_ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class SecretRuntimeOutputTest(unittest.TestCase):
    def run_playbook(self, extra_env=None):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "sentinel.yml"
            cfg = Path(tmp) / "ansible.cfg"
            cfg.write_text("[defaults]\nno_target_syslog = True\n",
                           encoding="utf-8")
            playbook.write_text(PLAYBOOK, encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "KEEL_SECRET_SENTINEL": SENTINEL,
                "ANSIBLE_CONFIG": str(cfg),
            })
            if extra_env:
                env.update(extra_env)
            return subprocess.run(
                [_ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
                 str(playbook)],
                capture_output=True, text=True, env=env, check=False)

    def test_sentinel_does_not_reach_output(self):
        result = self.run_playbook()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn(f"sentinel length is {len(SENTINEL)}", result.stdout)
        self.assertNotIn(SENTINEL, output)

    def test_sentinel_does_not_reach_output_at_full_verbosity(self):
        result = self.run_playbook({"ANSIBLE_VERBOSITY": "4"})
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn(SENTINEL, output)


@unittest.skipUnless(_ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class KacheCredentialsOutputTest(unittest.TestCase):
    """The credentials write and removal must keep the values out of view.

    Runs the runtime role's real credentials tasks against a scratch home
    with sentinel values, with diffs forced on. The file on disk must carry
    the sentinels (the write must be real), while no sentinel may appear in
    the output of the write, the idempotent re-run, or the removal.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.home = self.tmpdir / "home"
        self.home.mkdir()
        self.credentials = self.home / ".aws" / "credentials"

    def run_credentials_tasks(self, bucket):
        playbook = self.tmpdir / "credentials.yml"
        playbook.write_text(CREDENTIALS_PLAYBOOK, encoding="utf-8")
        cfg = self.tmpdir / "ansible.cfg"
        cfg.write_text("[defaults]\nno_target_syslog = True\n",
                       encoding="utf-8")
        env = os.environ.copy()
        env.update({
            "KEEL_SECRET_KACHE_S3_ACCESS_KEY": SENTINEL,
            "KEEL_SECRET_KACHE_S3_SECRET_KEY": SENTINEL,
            "ANSIBLE_CONFIG": str(cfg),
            "ANSIBLE_ROLES_PATH": str(ROLES),
            "ANSIBLE_DIFF_ALWAYS": "1",
        })
        extra_vars = json.dumps({
            "keel_execution_user": getpass.getuser(),
            "keel_execution_user_home": str(self.home),
            "keel_kache_bucket": bucket,
            "keel_provider": "adopt",
        })
        return subprocess.run(
            [_ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
             "-e", extra_vars, str(playbook)],
            capture_output=True, text=True, env=env, check=False)

    def test_credentials_never_leak_through_write_or_removal(self):
        # Write the profile with the sentinel values.
        write = self.run_credentials_tasks("example-build-cache")
        output = write.stdout + write.stderr
        self.assertEqual(write.returncode, 0, output)
        self.assertNotIn(SENTINEL, output)
        self.assertTrue(self.credentials.exists(),
                        "the credentials write did not happen")
        contents = self.credentials.read_text(encoding="utf-8")
        self.assertIn(SENTINEL, contents)
        self.assertEqual(self.credentials.stat().st_mode & 0o777, 0o600,
                         "the credentials file must be mode 0600")

        # A second run with the same values changes nothing.
        again = self.run_credentials_tasks("example-build-cache")
        output = again.stdout + again.stderr
        self.assertEqual(again.returncode, 0, output)
        self.assertNotIn(SENTINEL, output)
        self.assertIn("changed=0", again.stdout)

        # Dropping the bucket removes the profile; the removal diff would
        # quote the deleted values if the task were not no_log.
        remove = self.run_credentials_tasks("")
        output = remove.stdout + remove.stderr
        self.assertEqual(remove.returncode, 0, output)
        self.assertNotIn(SENTINEL, output)
        self.assertNotIn("[keel]",
                          self.credentials.read_text(encoding="utf-8"))

        # A second removal run changes nothing.
        removed_again = self.run_credentials_tasks("")
        output = removed_again.stdout + removed_again.stderr
        self.assertEqual(removed_again.returncode, 0, output)
        self.assertNotIn(SENTINEL, output)
        self.assertIn("changed=0", removed_again.stdout)


if __name__ == "__main__":
    unittest.main()
