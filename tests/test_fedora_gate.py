"""site.yml and verify.yml refuse to run off Fedora before any role is read.

Both playbooks gather facts and then assert the distribution before the
first role or role check runs, so a Debian or macOS host fails with one
clear message instead of a wall of package-name errors. The distribution is
faked with an extra-vars override of the one fact the gate reads.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "keel/ansible/site.yml"
VERIFY = ROOT / "keel/ansible/verify.yml"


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


ANSIBLE_PLAYBOOK = find_ansible_playbook()


@unittest.skipUnless(ANSIBLE_PLAYBOOK, "ansible-playbook not available")
class FedoraGateTest(unittest.TestCase):
    def run_playbook(self, playbook, distribution):
        # ansible_distribution is the flat fact the gate reads; overriding
        # the ansible_facts dict would hide every other gathered fact.
        return subprocess.run(
            [ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
             "-e", json.dumps({"ansible_distribution": distribution}),
             "-e", "ansible_become=false",
             str(playbook)],
            capture_output=True, text=True, check=False)

    def assert_refused_before_roles(self, playbook):
        result = self.run_playbook(playbook, "Darwin")
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, output)
        self.assertIn("keel supports Fedora only", output)
        self.assertIn("localhost", output)
        self.assertIn("Darwin", output)
        # The gate ran instead of any role or role check.
        self.assertNotIn("Apply the selected roles", output)
        self.assertNotIn("Verify each selected role", output)

    def test_site_playbook_stops_non_fedora_hosts_before_roles(self):
        self.assert_refused_before_roles(SITE)

    def test_verify_playbook_stops_non_fedora_hosts_before_roles(self):
        self.assert_refused_before_roles(VERIFY)

    def test_fedora_hosts_pass_the_gate(self):
        # With a Fedora distribution the gate lets the play through, so the
        # run stops at the next check (no roles selected) rather than at
        # the distribution assert.
        for playbook in (SITE, VERIFY):
            result = self.run_playbook(playbook, "Fedora")
            output = result.stdout + result.stderr
            self.assertNotIn("keel supports Fedora only", output)
            self.assertIn("no roles selected", output)


if __name__ == "__main__":
    unittest.main()
