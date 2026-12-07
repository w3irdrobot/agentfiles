"""The base role's Tailscale login: bounded, loud, and cleaned up after.

Drives the real login tasks through the pinned ansible-playbook against
localhost, with a stub `tailscale` on PATH standing in for the real CLI's
two relevant behaviors: `status` exit codes and `up` printing a login link
and blocking until a human finishes the browser flow. The stub is what the
tasks contract with; tailscale's actual login behavior stays unverified
here (see the ticket's validation plan).
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"
LOGIN_URL = "https://login.tailscale.com/a/keel-test-link"

# A predictable /tmp log path the login must never read or write, and the
# decoy link the tests plant there.
FIXED_LOG_PATH = Path("/tmp/keel-tailscale-login.log")
PLANTED_LINK = "https://evil.example/planted-link\n"

SCENARIO = """\
- name: Drive the Tailscale login tasks
  hosts: localhost
  gather_facts: true
  tasks:
    - name: Apply the login tasks
      ansible.builtin.import_role:
        name: base
        tasks_from: tailscale_login
"""

# What the login tasks expect from `tailscale`: `status --peers=false`
# exits 0 once logged in, and `up` prints a login link and then blocks
# until the browser flow finishes (here: after STUB_LOGIN_SECONDS, or
# never in the "logged-out" mode).
STUB = """\
#!/usr/bin/env python3
import os, sys, time

mode = os.environ["STUB_MODE"]

if sys.argv[1] == "status":
    if mode == "logged-in":
        sys.exit(0)
    counter = os.environ["STUB_COUNTER"]
    calls = 0
    if os.path.exists(counter):
        calls = int(open(counter).read())
    open(counter, "w").write(str(calls + 1))
    if mode == "login-finishes" and calls >= 2:
        sys.exit(0)
    sys.exit(1)

if sys.argv[1] == "up":
    if mode == "dies":
        # The way a broken login looks: an error, no link, no blocking.
        print("tailscale: dial tcp: no route to host", flush=True)
        sys.exit(1)
    # The real CLI (Go) writes the link unbuffered; flush so the log has
    # it right away, the way `tailscale up` behaves.
    print("To authenticate, visit:\\n\\n\\t" + os.environ["STUB_URL"] + "\\n",
          flush=True)
    if mode == "login-finishes":
        time.sleep(3)
    else:
        time.sleep(300)
sys.exit(0)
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


@unittest.skipUnless(find_ansible_playbook(),
                     "ansible-playbook not available; build .#keel-tools")
class TailscaleLoginTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmpdir = Path(temporary.name)
        self.addCleanup(self.kill_leftover_login)

        self.stub = self.tmpdir / "bin" / "tailscale"
        self.stub.parent.mkdir()
        self.stub.write_text(STUB, encoding="utf-8")
        self.stub.chmod(0o755)

        self.scenario = self.tmpdir / "scenario.yml"
        self.scenario.write_text(SCENARIO, encoding="utf-8")
        self.cfg = self.tmpdir / "ansible.cfg"
        self.cfg.touch()
        self.staged_login_dirs = self.login_log_dirs()
        self.addCleanup(self.remove_staged_login_dirs)

    @staticmethod
    def login_log_dirs():
        return {path for path in Path("/tmp").glob("keel-tailscale-login-*")
                if path.is_dir()}

    def remove_staged_login_dirs(self):
        for path in self.login_log_dirs() - self.staged_login_dirs:
            shutil.rmtree(path, ignore_errors=True)

    def assert_no_staged_login_dirs(self):
        self.assertEqual(self.staged_login_dirs, self.login_log_dirs(),
                         "the always section must remove the login "
                         "log directory")

    def kill_leftover_login(self):
        subprocess.run(["pkill", "-f", str(self.stub)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False)

    def leftover_logins(self):
        result = subprocess.run(
            ["pgrep", "-af", str(self.stub)],
            capture_output=True, text=True, check=False)
        return result.stdout.strip()

    def run_login_tasks(self, mode, *, timeout, delay=2):
        env = os.environ.copy()
        env["PATH"] = f"{self.stub.parent}:{env.get('PATH', '')}"
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(self.cfg)
        env["STUB_MODE"] = mode
        env["STUB_URL"] = LOGIN_URL
        env["STUB_COUNTER"] = str(self.tmpdir / "status-calls")
        started = time.monotonic()
        result = subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "-e", f"keel_node_name=login-test",
             "-e", f"keel_tailscale_force_login=true",
             "-e", f"keel_tailscale_login_timeout={timeout}",
             "-e", f"keel_tailscale_login_delay={delay}",
             str(self.scenario)],
            capture_output=True, text=True, env=env, timeout=300,
            check=False)
        result.elapsed = time.monotonic() - started
        return result

    def test_the_wait_times_out_with_a_message_instead_of_hanging(self):
        result = self.run_login_tasks("logged-out", timeout=6)

        self.assertNotEqual(0, result.returncode, result.stdout)
        self.assertIn("did not finish within 6 seconds", result.stdout)
        self.assertIn("rerun keel-configure", result.stdout)
        self.assertIn(LOGIN_URL, result.stdout,
                      "the login link must be printed before the wait")
        self.assertLess(result.elapsed, 60,
                        "the wait must be bounded by the timeout")
        self.assertEqual("", self.leftover_logins(),
                         "the background login must be stopped")
        self.assert_no_staged_login_dirs()

    def test_the_wait_ends_when_the_login_finishes(self):
        result = self.run_login_tasks("login-finishes", timeout=60)

        self.assertEqual(0, result.returncode, result.stdout)
        self.assertIn(LOGIN_URL, result.stdout)
        self.assertEqual("", self.leftover_logins())
        self.assert_no_staged_login_dirs()

    def test_a_login_that_dies_immediately_fails_with_its_log(self):
        # `tailscale up` can die before printing a link; waiting out the
        # whole login timeout would hide its error for minutes.
        result = self.run_login_tasks("dies", timeout=300)

        self.assertNotEqual(0, result.returncode, result.stdout)
        combined = result.stdout + result.stderr
        self.assertIn("Tailscale login did not start", combined)
        self.assertIn("no route to host", combined,
                      "the captured log must name why the login died")
        self.assertNotIn("did not finish within", combined,
                         "a dead login must not wait out the login timeout")
        self.assertLess(result.elapsed, 60)
        self.assertEqual("", self.leftover_logins(),
                         "the always section must stop even a dead login")
        self.assert_no_staged_login_dirs()

    def test_a_logged_in_node_skips_the_login(self):
        result = self.run_login_tasks("logged-in", timeout=6)

        self.assertEqual(0, result.returncode, result.stdout)
        self.assertNotIn(LOGIN_URL, result.stdout)
        self.assertIn("changed=0", result.stdout)

    def test_a_planted_fixed_log_path_has_no_effect(self):
        # A fake link at a predictable /tmp path must not reach the output;
        # the role logs into a fresh, private directory instead.
        self.plant_fixed_login_log()

        result = self.run_login_tasks("login-finishes", timeout=60)

        self.assertEqual(0, result.returncode, result.stdout)
        self.assertIn(LOGIN_URL, result.stdout)
        self.assertNotIn("evil.example", result.stdout)
        planted = FIXED_LOG_PATH.read_text(encoding="utf-8")
        self.assertEqual(PLANTED_LINK, planted,
                         "the role must not touch the planted file")

    def plant_fixed_login_log(self):
        """Put a decoy link at the predictable /tmp path, restoring it after."""
        try:
            previous = (FIXED_LOG_PATH.read_bytes()
                        if FIXED_LOG_PATH.exists() else None)
            FIXED_LOG_PATH.write_text(PLANTED_LINK, encoding="utf-8")
        except OSError:
            self.skipTest("cannot plant the fixed log path")
        self.addCleanup(self.restore_fixed_login_log, previous)

    @staticmethod
    def restore_fixed_login_log(previous):
        if previous is None:
            FIXED_LOG_PATH.unlink(missing_ok=True)
        else:
            FIXED_LOG_PATH.write_bytes(previous)


if __name__ == "__main__":
    unittest.main()
