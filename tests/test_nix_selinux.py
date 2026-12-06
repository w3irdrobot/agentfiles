"""The nix role's SELinux tasks must run only where SELinux is enabled.

Drives the real role's SELinux tasks through the pinned ansible-playbook
with stub semodule/restorecon binaries on PATH. The role test container
cannot run enforcing SELinux, so this is the closest check to a real node:
the tasks select on keel_nix_selinux_enabled, the module installs only
when missing, and everything skips when SELinux is off. Enforcing behavior
itself is verified on a real Fedora node, not here.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"

SCENARIO = """\
- name: Drive the Nix SELinux tasks
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply the Nix SELinux tasks
      ansible.builtin.import_role:
        name: nix
        tasks_from: selinux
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


# semodule records every call and reports the nix module as installed only
# once an --install call has happened, so a second run exercises the
# already-installed path. restorecon prints nothing, which the role reads
# as "nothing to relabel".
SEMODULE_STUB = """\
#!/bin/sh
echo "semodule $*" >> "$SEMODULE_LOG"
case "$*" in
  --install*) touch "$SEMODULE_STATE" ;;
esac
if [ -f "$SEMODULE_STATE" ]; then
  echo "nix 400"
else
  echo "abrt 400"
fi
"""

RESTORECON_STUB = """\
#!/bin/sh
echo "restorecon $*" >> "$RESTORECON_LOG"
"""


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
class NixSelinuxSelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        stub_dir = self.tmpdir / "stub-bin"
        stub_dir.mkdir()
        for name, text in (("semodule", SEMODULE_STUB),
                           ("restorecon", RESTORECON_STUB)):
            stub = stub_dir / name
            stub.write_text(text, encoding="utf-8")
            stub.chmod(0o755)
        self.stub_dir = stub_dir
        self.policy = self.tmpdir / "nix.pp"
        self.semodule_log = self.tmpdir / "semodule.log"
        self.semodule_state = self.tmpdir / "semodule.state"
        self.restorecon_log = self.tmpdir / "restorecon.log"

    def run_selinux_tasks(self, selinux_enabled):
        scenario = self.tmpdir / "scenario.yml"
        scenario.write_text(SCENARIO, encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        env = os.environ.copy()
        env["PATH"] = f"{self.stub_dir}:{env.get('PATH', '')}"
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(cfg)
        env["SEMODULE_LOG"] = str(self.semodule_log)
        env["SEMODULE_STATE"] = str(self.semodule_state)
        env["RESTORECON_LOG"] = str(self.restorecon_log)
        extra_vars = {
            "keel_nix_selinux_enabled": selinux_enabled,
            "keel_nix_selinux_policy_path": str(self.policy),
        }
        return subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "-e", json.dumps(extra_vars), str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def semodule_calls(self):
        if not self.semodule_log.exists():
            return []
        return self.semodule_log.read_text(encoding="utf-8").splitlines()

    def test_selinux_tasks_run_when_enabled(self):
        result = self.run_selinux_tasks(True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.policy.exists(),
                       "the policy module file was not installed")
        calls = self.semodule_calls()
        self.assertIn(
            f"semodule --install {self.policy}", calls,
            f"the policy module was not installed; semodule calls: {calls}")
        # The relabel task only runs where /nix exists; this node has a
        # real Nix install, so the stub must have seen it.
        self.assertTrue(Path("/nix").exists(),
                        "this suite expects a node with /nix installed")
        self.assertTrue(self.restorecon_log.exists(),
                        "restorecon was never called")
        self.assertIn("restorecon -FR -v /nix",
                      self.restorecon_log.read_text(encoding="utf-8"))

    def test_selinux_tasks_skip_when_disabled(self):
        result = self.run_selinux_tasks(False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.policy.exists(),
                         "the policy module file was installed anyway")
        self.assertEqual(self.semodule_calls(), [])
        self.assertFalse(self.restorecon_log.exists(),
                         "restorecon was called anyway")

    def test_module_installs_only_once(self):
        first = self.run_selinux_tasks(True)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = self.run_selinux_tasks(True)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        installs = [call for call in self.semodule_calls()
                    if "--install" in call]
        self.assertEqual(
            installs, [f"semodule --install {self.policy}"],
            "the module must install once, not on every run")
        self.assertIn("changed=0", second.stdout,
                      "the second run must not change anything")


if __name__ == "__main__":
    unittest.main()
