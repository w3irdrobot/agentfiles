"""End-to-end Ansible tests for the git role: conflicts, tokens, and verify."""

import getpass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "keel/lib"
REAL_ROLES = ROOT / "keel/ansible/roles"

GIT_NAME = "Alex Example"
GIT_EMAIL = "alex@example.com"
TOKEN_SENTINEL = "stub-github-token-7e6d5c4b3a2918071625344352617089"


def _load_keel_modules():
    """Load keel's flat-layout modules without colliding with capstan's fleet."""
    saved = {}
    loaded = {}
    try:
        for name in ("fleet", "fleet_secrets", "create", "configure",
                     "verify"):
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
    return loaded["configure"], loaded["verify"]


configure, verify = _load_keel_modules()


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
        "ansible-playbook not available; build keel-tools before running tests")

_HAS_GIT_TOOLS = bool(
    _ANSIBLE_PLAYBOOK and shutil.which("git") and shutil.which("ssh-keygen"))

# Stub gh executable: records invocations without writing the token to disk,
# mimics `gh auth setup-git`, and tracks login state via a marker file.
GH_STUB = """\
#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

state_dir = Path(os.environ["STUB_GH_STATE"])
log_path = state_dir / "calls.jsonl"
auth_marker = state_dir / "authenticated"

args = sys.argv[1:]
stdin_text = sys.stdin.read() if args[:2] == ["auth", "login"] else ""
entry = {"argv": args}
if args[:2] == ["auth", "login"]:
    # Record a digest instead of the token so the stub never writes it to disk.
    # strip(): ansible's stdin_add_newline appends a trailing newline.
    entry["stdin_sha256"] = hashlib.sha256(stdin_text.strip().encode()).hexdigest()
with log_path.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(entry) + "\\n")

if args[:1] == ["--version"]:
    print("gh version 2.87.3 (stub)")
    sys.exit(0)

if args[:2] == ["auth", "setup-git"]:
    host = "github.com"
    if "--hostname" in args:
        host = args[args.index("--hostname") + 1]
    key = f"credential.https://{host}.helper"
    subprocess.run(["git", "config", "--global", "--unset-all", key], check=False)
    subprocess.run(["git", "config", "--global", "--add", key, ""], check=True)
    subprocess.run(
        ["git", "config", "--global", "--add", key,
         f"!{Path(__file__).resolve()} auth git-credential"],
        check=True,
    )
    sys.exit(0)

if args[:2] == ["auth", "status"]:
    if auth_marker.exists():
        print("Logged in to github.com as stub-user")
        sys.exit(0)
    print("You are not logged into any GitHub hosts.", file=sys.stderr)
    sys.exit(1)

if args[:2] == ["auth", "login"]:
    if "--with-token" not in args or not stdin_text.strip():
        print("missing token on stdin", file=sys.stderr)
        sys.exit(1)
    auth_marker.write_text("ok\\n", encoding="utf-8")
    sys.exit(0)

print(f"unexpected stub gh invocation: {args}", file=sys.stderr)
sys.exit(2)
"""

# Local non-root tests cannot invoke real sudo; strip `-H -u <user> --` and
# run the wrapped command inside the isolated test HOME.
SUDO_STUB = """\
#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
if "--" in args:
    command = args[args.index("--") + 1:]
else:
    command = args
env = os.environ.copy()
env["HOME"] = os.environ["STUB_HOME"]
env["XDG_CONFIG_HOME"] = os.path.join(os.environ["STUB_HOME"], ".config")
os.execvpe(command[0], command, env)
"""


APPLY_GIT_PLAYBOOK = """\
---
- name: Apply git role tasks without package installation
  hosts: localhost
  connection: local
  gather_facts: true
  tasks:
    - name: Resolve execution user context
      ansible.builtin.include_role:
        name: git
        tasks_from: context.yml
    - name: Configure Git identity
      ansible.builtin.include_role:
        name: git
        tasks_from: identity.yml
    - name: Configure SSH signing
      ansible.builtin.include_role:
        name: git
        tasks_from: signing.yml
    - name: Configure gh
      ansible.builtin.include_role:
        name: git
        tasks_from: gh.yml
"""


class GitRoleHarness(unittest.TestCase):
    """Run real roles/git tasks against an isolated HOME and stub gh."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.fake_home = self.tmpdir / "home"
        self.fake_home.mkdir()
        self.stub_bin = self.tmpdir / "bin"
        self.stub_bin.mkdir()
        self.gh_state = self.tmpdir / "gh-state"
        self.gh_state.mkdir()
        self.user = getpass.getuser()

        gh_path = self.stub_bin / "gh"
        gh_path.write_text(GH_STUB, encoding="utf-8")
        gh_path.chmod(0o755)

        sudo_path = self.stub_bin / "sudo"
        sudo_path.write_text(SUDO_STUB, encoding="utf-8")
        sudo_path.chmod(0o755)

    def git_env(self):
        env = os.environ.copy()
        env["HOME"] = str(self.fake_home)
        env["XDG_CONFIG_HOME"] = str(self.fake_home / ".config")
        env["PATH"] = f"{self.stub_bin}:{env.get('PATH', '')}"
        env["STUB_GH_STATE"] = str(self.gh_state)
        env["STUB_HOME"] = str(self.fake_home)
        return env

    def run_git(self, *args, check=True):
        return subprocess.run(
            ["git", *args],
            env=self.git_env(),
            capture_output=True,
            text=True,
            check=check,
        )

    def base_vars(self, **overrides):
        values = {
            "keel_node_name": "builder-1",
            "keel_execution_user": self.user,
            "keel_execution_user_home": str(self.fake_home),
            "keel_git_name": GIT_NAME,
            "keel_git_email": GIT_EMAIL,
            "keel_git_token_configured": False,
            # The verify playbook gates on the distribution; stand in for
            # a Fedora node, which is all keel supports.
            "ansible_distribution": "Fedora",
        }
        values.update(overrides)
        return values

    def apply_git_role(self, *, extra_vars=None, extra_env=None):
        scenario = self.tmpdir / "apply_git.yml"
        scenario.write_text(APPLY_GIT_PLAYBOOK, encoding="utf-8")
        vars_path = self.tmpdir / "git_vars.json"
        vars_path.write_text(
            json.dumps(self.base_vars(**(extra_vars or {}))),
            encoding="utf-8",
        )
        env = self.git_env()
        env.pop("KEEL_SECRET_GITHUB_TOKEN", None)
        env["ANSIBLE_ROLES_PATH"] = str(REAL_ROLES)
        env["ANSIBLE_CONFIG"] = str(configure.ANSIBLE_CFG)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [_ANSIBLE_PLAYBOOK, "-i", "localhost,", "-c", "local",
             "-e", f"@{vars_path}", str(scenario)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def gh_calls(self):
        log_path = self.gh_state / "calls.jsonl"
        if not log_path.exists():
            return []
        return [
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


@unittest.skipUnless(_HAS_GIT_TOOLS, "ansible-playbook, git, or ssh-keygen unavailable")
class GitRoleIdempotenceAndConflictTests(GitRoleHarness):
    def test_second_run_is_no_change_and_keeps_the_same_signing_key(self):
        first = self.apply_git_role()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

        priv_path = self.fake_home / ".ssh" / "id_ed25519_signing"
        pub_path = self.fake_home / ".ssh" / "id_ed25519_signing.pub"
        first_priv = priv_path.read_bytes()
        first_pub = pub_path.read_text(encoding="utf-8")

        second = self.apply_git_role()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("changed=0", second.stdout)
        self.assertEqual(priv_path.read_bytes(), first_priv)
        self.assertEqual(pub_path.read_text(encoding="utf-8"), first_pub)

    def test_refuses_different_existing_git_name_without_overwriting(self):
        self.run_git("config", "--global", "user.name", "Existing Person")
        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Existing Person", result.stdout + result.stderr)
        current = self.run_git("config", "--global", "--get", "user.name").stdout.strip()
        self.assertEqual(current, "Existing Person")

    def test_refuses_different_existing_git_email_without_overwriting(self):
        self.run_git("config", "--global", "user.email", "existing@example.com")
        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("existing@example.com", result.stdout + result.stderr)
        current = self.run_git("config", "--global", "--get", "user.email").stdout.strip()
        self.assertEqual(current, "existing@example.com")
        # Name must not have been written when email conflicted.
        name_check = self.run_git("config", "--global", "--get", "user.name",
                                  check=False)
        self.assertNotEqual(name_check.returncode, 0)

    def test_refuses_different_existing_signing_key_setting(self):
        other_key = str(self.fake_home / ".ssh" / "id_other.pub")
        self.run_git("config", "--global", "user.signingkey", other_key)
        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(other_key, result.stdout + result.stderr)
        current = self.run_git("config", "--global", "--get", "user.signingkey").stdout.strip()
        self.assertEqual(current, other_key)

    def test_refuses_different_existing_gpg_format(self):
        self.run_git("config", "--global", "gpg.format", "openpgp")
        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("openpgp", result.stdout + result.stderr)
        current = self.run_git("config", "--global", "--get", "gpg.format").stdout.strip()
        self.assertEqual(current, "openpgp")

    def test_refuses_partial_existing_signing_key_without_overwriting(self):
        ssh_dir = self.fake_home / ".ssh"
        ssh_dir.mkdir(mode=0o700)
        priv_path = ssh_dir / "id_ed25519_signing"
        priv_path.write_text("do-not-overwrite\n", encoding="utf-8")
        priv_path.chmod(0o600)

        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(priv_path), result.stdout + result.stderr)
        self.assertEqual(priv_path.read_text(encoding="utf-8"), "do-not-overwrite\n")

    def test_refuses_corrupted_existing_keypair_without_overwriting(self):
        ssh_dir = self.fake_home / ".ssh"
        ssh_dir.mkdir(mode=0o700)
        priv_path = ssh_dir / "id_ed25519_signing"
        pub_path = ssh_dir / "id_ed25519_signing.pub"
        priv_path.write_text("not-a-private-key\n", encoding="utf-8")
        priv_path.chmod(0o600)
        pub_path.write_text("ssh-ed25519 AAAA fake@node\n", encoding="utf-8")

        result = self.apply_git_role()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("keypair", result.stdout + result.stderr)
        self.assertEqual(priv_path.read_text(encoding="utf-8"), "not-a-private-key\n")
        self.assertEqual(pub_path.read_text(encoding="utf-8"), "ssh-ed25519 AAAA fake@node\n")


@unittest.skipUnless(_HAS_GIT_TOOLS, "ansible-playbook, git, or ssh-keygen unavailable")
class GitRoleTokenSecurityTests(GitRoleHarness):
    def test_stub_token_reaches_gh_on_stdin_only_and_never_leaks(self):
        result = self.apply_git_role(
            extra_vars={"keel_git_token_configured": True},
            extra_env={
                "KEEL_SECRET_GITHUB_TOKEN": TOKEN_SENTINEL,
                "ANSIBLE_VERBOSITY": "4",
            },
        )
        combined = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, combined)
        self.assertNotIn(TOKEN_SENTINEL, combined)

        login_calls = [
            call for call in self.gh_calls()
            if call["argv"][:2] == ["auth", "login"]
        ]
        self.assertEqual(len(login_calls), 1)
        expected_digest = hashlib.sha256(TOKEN_SENTINEL.encode()).hexdigest()
        self.assertEqual(login_calls[0]["stdin_sha256"], expected_digest)
        self.assertNotIn(TOKEN_SENTINEL, " ".join(login_calls[0]["argv"]))

        # No file anywhere in the scratch tree may contain the token.
        for path in self.tmpdir.rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(
                    TOKEN_SENTINEL, content,
                    f"token leaked into file {path}",
                )

        # Second run sees gh is already authenticated and makes zero changes.
        second = self.apply_git_role(
            extra_vars={"keel_git_token_configured": True},
            extra_env={"KEEL_SECRET_GITHUB_TOKEN": TOKEN_SENTINEL},
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("changed=0", second.stdout)
        self.assertNotIn(TOKEN_SENTINEL, second.stdout + second.stderr)
        after_login_calls = [
            call for call in self.gh_calls()
            if call["argv"][:2] == ["auth", "login"]
        ]
        self.assertEqual(len(after_login_calls), 1)

    def test_missing_configured_token_fails_clearly(self):
        result = self.apply_git_role(
            extra_vars={"keel_git_token_configured": True},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("github-token", result.stdout + result.stderr)


@unittest.skipUnless(_HAS_GIT_TOOLS, "ansible-playbook, git, or ssh-keygen unavailable")
class GitRoleVerifyIntegrationTests(GitRoleHarness):
    """Push real verify.yml + roles/git/tasks/verify.yml output through verify.py."""

    def run_real_git_verify(self, *, secrets):
        context = {
            "node": "builder-1",
            "host": "builder-1.example.ts.net",
            "user": "root",
            "execution_user": self.user,
        }
        manual_steps = verify.load_role_manual_steps(
            "git", context=context, secrets=secrets)
        manual_checks = [
            {"role": step.role, "step": step.name, "command": step.check}
            for step in manual_steps
            if step.check is not None
        ]
        vars_payload = self.base_vars(
            keel_git_token_configured="github-token" in secrets,
            keel_roles=["git"],
            keel_manual_checks=manual_checks,
        )
        vars_path = self.tmpdir / "verify_vars.json"
        vars_path.write_text(json.dumps(vars_payload), encoding="utf-8")

        inventory_path = self.tmpdir / "verify_inventory.json"
        inventory_path.write_text(json.dumps({
            "all": {
                "hosts": {
                    "builder-1": {
                        "ansible_connection": "local",
                        "ansible_become": False,
                    },
                },
            },
        }), encoding="utf-8")

        env = self.git_env()
        env.pop("ANSIBLE_VERBOSITY", None)
        env.pop("ANSIBLE_DEBUG", None)
        env["ANSIBLE_CONFIG"] = str(configure.ANSIBLE_CFG)
        env["ANSIBLE_ROLES_PATH"] = str(REAL_ROLES)
        env["ANSIBLE_STDOUT_CALLBACK"] = verify.JSON_CALLBACK

        result = subprocess.run(
            [_ANSIBLE_PLAYBOOK, str(verify.VERIFY_PLAYBOOK),
             "-i", str(inventory_path),
             "-e", f"@{vars_path}"],
            cwd=verify.VERIFY_PLAYBOOK.parent,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return verify.parse_ansible_output(
            result.stdout, "builder-1", ["git"], manual_steps)

    def test_without_token_secret_verify_lists_gh_login_and_prints_public_key(self):
        applied = self.apply_git_role()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        expected_pubkey = (
            self.fake_home / ".ssh" / "id_ed25519_signing.pub"
        ).read_text(encoding="utf-8").strip()

        report = self.run_real_git_verify(secrets=[])
        self.assertTrue(verify.report_passed(report))
        self.assertEqual(report.changed_tasks, 0)
        self.assertEqual(report.roles[0].status, "awaiting")
        self.assertEqual(report.roles[0].awaiting, ["github-signing-key", "gh-login"])

        rendered = verify.format_report(report)
        self.assertIn("git: awaiting github-signing-key, gh-login", rendered)
        self.assertIn("https://github.com/settings/ssh/new", rendered)
        self.assertIn(expected_pubkey, rendered)
        self.assertIn(f"ssh {self.user}@builder-1.example.ts.net gh auth login", rendered)

        # Once the user logs in manually, gh-login is marked done.
        (self.gh_state / "authenticated").write_text("ok\n", encoding="utf-8")
        after_login = self.run_real_git_verify(secrets=[])
        self.assertTrue(verify.report_passed(after_login))
        self.assertEqual(after_login.roles[0].awaiting, ["github-signing-key"])
        rendered_after = verify.format_report(after_login)
        self.assertIn("[x] git / gh-login:", rendered_after)
        self.assertIn(expected_pubkey, rendered_after)

    def test_with_token_secret_verify_checks_gh_auth_status_and_omits_login_step(self):
        applied = self.apply_git_role(
            extra_vars={"keel_git_token_configured": True},
            extra_env={"KEEL_SECRET_GITHUB_TOKEN": TOKEN_SENTINEL},
        )
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        expected_pubkey = (
            self.fake_home / ".ssh" / "id_ed25519_signing.pub"
        ).read_text(encoding="utf-8").strip()

        report = self.run_real_git_verify(secrets=["github-token"])
        self.assertTrue(verify.report_passed(report))
        self.assertEqual(report.changed_tasks, 0)
        self.assertEqual(report.roles[0].awaiting, ["github-signing-key"])
        rendered = verify.format_report(report)
        self.assertNotIn("gh-login", rendered)
        self.assertIn(expected_pubkey, rendered)

        # Breaking gh auth when github-token is configured fails the git role check.
        (self.gh_state / "authenticated").unlink()
        broken = self.run_real_git_verify(secrets=["github-token"])
        self.assertFalse(verify.report_passed(broken))
        self.assertEqual(broken.roles[0].status, "failed")
        self.assertIn("gh is not authenticated", broken.roles[0].failure)


if __name__ == "__main__":
    unittest.main()
