"""Behavior tests for the keel Ansible `git` role.

Syntax-check and Ansible execution tests run against the real pinned
ansible-playbook when available via KEEL_TOOLS or PATH. Credential helper
resolution, SSH commit signing verification, and boundary checks run with
the local git and ssh-keygen binaries regardless.
"""

import getpass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLE_DIR = ANSIBLE_DIR / "roles" / "git"
CREDENTIALS_FILE = ROLE_DIR / "files" / "keel-credentials.gitconfig"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"
GH_CREDENTIAL_HELPER = "!/usr/bin/gh auth git-credential"
CREDENTIALS_INCLUDE = "~/.config/git/keel-credentials.gitconfig"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")


def clean_git_env(home_dir):
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL")
    }
    env["HOME"] = str(home_dir)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def run_git(args, home_dir, cwd=None, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=cwd or home_dir,
        env=clean_git_env(home_dir),
        capture_output=True,
        text=True,
        check=check,
    )


def git_config_get(home_dir, key):
    return run_git(["config", "--get", key], home_dir).stdout.strip()


def git_config_get_all(home_dir, key):
    return run_git(["config", "--get-all", key], home_dir).stdout.splitlines()


def file_mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def rewrite_value(value, home_dir):
    if isinstance(value, str):
        return value.replace("/home/{{ keel_exec_user }}", str(home_dir))
    if isinstance(value, list):
        return [rewrite_value(item, home_dir) for item in value]
    if isinstance(value, dict):
        return {key: rewrite_value(item, home_dir) for key, item in value.items()}
    return value


def adapt_tasks_for_local_home(tasks, home_dir, package_changed):
    adapted = []
    for raw_task in tasks:
        task = rewrite_value(raw_task, home_dir)
        task.pop("become", None)
        task.pop("become_user", None)

        if "block" in task:
            task["block"] = adapt_tasks_for_local_home(
                task["block"], home_dir, package_changed
            )
            adapted.append(task)
            continue

        if "ansible.builtin.dnf" in task:
            adapted.append(
                {
                    "name": task["name"],
                    "ansible.builtin.debug": {"msg": "dnf stub"},
                    "changed_when": package_changed,
                    "register": task["register"],
                }
            )
            continue

        copy_args = task.get("ansible.builtin.copy")
        if isinstance(copy_args, dict) and "src" in copy_args:
            copy_args["src"] = str(ROLE_DIR / "files" / copy_args["src"])

        adapted.append(task)
    return adapted


def parse_recap_counts(output):
    match = re.search(
        r"localhost\s+:\s+ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)",
        output,
    )
    if not match:
        raise AssertionError(f"missing PLAY RECAP in ansible output:\n{output}")
    return {
        "ok": int(match.group(1)),
        "changed": int(match.group(2)),
        "unreachable": int(match.group(3)),
        "failed": int(match.group(4)),
    }


class GitRoleBoundaryTest(unittest.TestCase):
    def test_role_never_invokes_gh_auth_login(self):
        for path in sorted(ROLE_DIR.rglob("*")):
            if path.is_file():
                self.assertNotIn("gh auth login", path.read_text(), msg=str(path))

    def test_defaults_define_expected_role_variables(self):
        defaults = yaml.safe_load((ROLE_DIR / "defaults" / "main.yaml").read_text())
        self.assertEqual(
            defaults,
            {
                "keel_git_name": "",
                "keel_git_email": "",
                "keel_enable_git_signing": False,
                "keel_git_signing_key_path": "/home/{{ keel_exec_user }}/.ssh/id_ed25519_signing",
            },
        )


class GitCredentialAndSigningTest(unittest.TestCase):
    def test_credential_include_resolves_github_and_gist_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            git_config_dir = home / ".config" / "git"
            git_config_dir.mkdir(parents=True)
            shutil.copyfile(
                CREDENTIALS_FILE, git_config_dir / "keel-credentials.gitconfig"
            )

            # Seed unrelated user config to prove the include does not clobber it.
            local_include = home / ".gitconfig.local"
            local_include.write_text("[alias]\n\tst = status\n")
            run_git(["config", "--global", "core.editor", "vim"], home)
            run_git(["config", "--global", "--add", "include.path", "~/.gitconfig.local"], home)
            run_git(["config", "--global", "--add", "include.path", CREDENTIALS_INCLUDE], home)

            github_helpers = git_config_get_all(
                home, "credential.https://github.com.helper"
            )
            gist_helpers = git_config_get_all(
                home, "credential.https://gist.github.com.helper"
            )

            self.assertEqual(github_helpers, ["", GH_CREDENTIAL_HELPER])
            self.assertEqual(gist_helpers, ["", GH_CREDENTIAL_HELPER])
            self.assertEqual(git_config_get(home, "core.editor"), "vim")
            self.assertEqual(git_config_get(home, "alias.st"), "status")

    def test_ssh_signing_and_allowed_signers_verify_commit_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir(mode=0o700)
            git_config_dir = home / ".config" / "git"
            git_config_dir.mkdir(parents=True)

            key_path = ssh_dir / "id_ed25519_signing"
            subprocess.run(
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-C",
                    "keel-personal-1",
                    "-f",
                    str(key_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            pubkey = Path(f"{key_path}.pub").read_text().strip()
            allowed_signers = git_config_dir / "allowed_signers"
            allowed_signers.write_text(f'alex@example.com namespaces="git" {pubkey}\n')

            run_git(["config", "--global", "user.name", "Alex"], home)
            run_git(["config", "--global", "user.email", "alex@example.com"], home)
            run_git(["config", "--global", "gpg.format", "ssh"], home)
            run_git(["config", "--global", "user.signingkey", f"{key_path}.pub"], home)
            run_git(["config", "--global", "commit.gpgsign", "true"], home)
            run_git(
                ["config", "--global", "gpg.ssh.allowedSignersFile", str(allowed_signers)],
                home,
            )

            repo = home / "repo"
            repo.mkdir()
            run_git(["init", "-b", "main"], home, cwd=repo)
            (repo / "README.md").write_text("hello\n")
            run_git(["add", "README.md"], home, cwd=repo)
            run_git(["commit", "-S", "-m", "signed commit"], home, cwd=repo)

            verify = run_git(["verify-commit", "HEAD"], home, cwd=repo)
            self.assertIn('Good "git" signature for alex@example.com', verify.stderr)


@unittest.skipUnless(
    REAL_ANSIBLE_PLAYBOOK,
    "ansible-playbook not available via KEEL_TOOLS or PATH",
)
class GitRoleSyntaxCheckTest(unittest.TestCase):
    def test_git_role_passes_syntax_check(self):
        play = [
            {
                "name": "Syntax check git role",
                "hosts": "all",
                "become": True,
                "roles": ["git"],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "git-syntax.yaml"
            playbook.write_text(yaml.safe_dump(play))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [
                    str(REAL_ANSIBLE_PLAYBOOK),
                    "-i",
                    str(FIXTURE_INVENTORY),
                    "--syntax-check",
                    str(playbook),
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


@unittest.skipUnless(
    REAL_ANSIBLE_PLAYBOOK,
    "ansible-playbook not available via KEEL_TOOLS or PATH",
)
class GitRoleExecutionTest(unittest.TestCase):
    """Run the role's real tasks locally with only `dnf` stubbed out."""

    def run_role(
        self,
        home_dir,
        *,
        package_changed,
        check_mode=False,
        git_name="",
        git_email="",
        git_signing=False,
        extra_path=None,
    ):
        defaults = yaml.safe_load((ROLE_DIR / "defaults" / "main.yaml").read_text())
        tasks = yaml.safe_load((ROLE_DIR / "tasks" / "main.yaml").read_text())
        role_vars = rewrite_value(defaults, home_dir)
        role_vars.update(
            {
                "keel_exec_user": getpass.getuser(),
                "keel_node_name": "personal-1",
                "keel_git_name": git_name,
                "keel_git_email": git_email,
                "keel_enable_git_signing": git_signing,
            }
        )
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": role_vars,
                "tasks": adapt_tasks_for_local_home(tasks, home_dir, package_changed),
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "git-role.yaml"
            playbook.write_text(yaml.safe_dump(play))
            command = [
                str(REAL_ANSIBLE_PLAYBOOK),
                "-i",
                "localhost,",
                "-c",
                "local",
            ]
            if check_mode:
                command.extend(["--check", "--diff"])
            command.append(str(playbook))
            env = clean_git_env(home_dir)
            env["ANSIBLE_CONFIG"] = str(ANSIBLE_DIR / "ansible.cfg")
            if extra_path is not None:
                env["PATH"] = f"{extra_path}{os.pathsep}{env['PATH']}"
            result = subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        counts = parse_recap_counts(result.stdout)
        self.assertEqual(counts["failed"], 0, msg=result.stdout + result.stderr)
        return counts

    def test_fresh_node_check_mode_succeeds_without_modifying_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            # Fail loudly if any task tries to invoke git or ssh-keygen during
            # a fresh-node check run where the package is not yet installed.
            stub_bin = Path(tmp) / "bin"
            stub_bin.mkdir()
            for binary in ("git", "ssh-keygen"):
                stub = stub_bin / binary
                stub.write_text(f"#!/bin/sh\necho 'unexpected {binary} call' >&2\nexit 99\n")
                stub.chmod(0o755)

            self.run_role(
                home,
                package_changed=True,
                check_mode=True,
                git_name="Alex",
                git_email="alex@example.com",
                git_signing=True,
                extra_path=stub_bin,
            )
            self.assertFalse((home / ".gitconfig").exists())
            self.assertFalse((home / ".ssh" / "id_ed25519_signing").exists())
            self.assertFalse((home / ".config" / "git" / "allowed_signers").exists())

    def test_full_run_configures_identity_helpers_signing_and_verifies_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            run_git(["config", "--global", "core.editor", "nano"], home)

            self.run_role(
                home,
                package_changed=True,
                git_name="Alex",
                git_email="alex@example.com",
                git_signing=True,
            )

            ssh_dir = home / ".ssh"
            key_path = ssh_dir / "id_ed25519_signing"
            pub_path = ssh_dir / "id_ed25519_signing.pub"
            git_config_dir = home / ".config" / "git"
            credentials_path = git_config_dir / "keel-credentials.gitconfig"
            allowed_signers_path = git_config_dir / "allowed_signers"

            self.assertEqual(file_mode(ssh_dir), 0o700)
            self.assertEqual(file_mode(key_path), 0o600)
            self.assertEqual(file_mode(pub_path), 0o644)
            self.assertEqual(file_mode(git_config_dir), 0o755)
            self.assertEqual(file_mode(credentials_path), 0o644)
            self.assertEqual(file_mode(allowed_signers_path), 0o644)

            pubkey = pub_path.read_text().strip()
            self.assertTrue(pubkey.startswith("ssh-ed25519 "))
            self.assertTrue(pubkey.endswith(" keel-personal-1"))
            self.assertEqual(
                allowed_signers_path.read_text(),
                f'alex@example.com namespaces="git" {pubkey}\n',
            )

            self.assertEqual(git_config_get(home, "core.editor"), "nano")
            self.assertEqual(git_config_get(home, "user.name"), "Alex")
            self.assertEqual(git_config_get(home, "user.email"), "alex@example.com")
            self.assertEqual(
                git_config_get_all(home, "credential.https://github.com.helper"),
                ["", GH_CREDENTIAL_HELPER],
            )
            self.assertEqual(
                git_config_get_all(home, "credential.https://gist.github.com.helper"),
                ["", GH_CREDENTIAL_HELPER],
            )
            self.assertEqual(git_config_get(home, "gpg.format"), "ssh")
            self.assertEqual(git_config_get(home, "user.signingkey"), str(pub_path))
            self.assertEqual(git_config_get(home, "commit.gpgsign"), "true")
            self.assertEqual(
                git_config_get(home, "gpg.ssh.allowedSignersFile"),
                str(allowed_signers_path),
            )

            repo = home / "repo"
            repo.mkdir()
            run_git(["init", "-b", "main"], home, cwd=repo)
            (repo / "file.txt").write_text("signed\n")
            run_git(["add", "file.txt"], home, cwd=repo)
            run_git(["commit", "-S", "-m", "verify signing"], home, cwd=repo)
            verify = run_git(["verify-commit", "HEAD"], home, cwd=repo)
            self.assertIn('Good "git" signature for alex@example.com', verify.stderr)

    def test_rerun_and_configured_check_mode_report_zero_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.run_role(
                home,
                package_changed=True,
                git_name="Alex",
                git_email="alex@example.com",
                git_signing=True,
            )

            key_path = home / ".ssh" / "id_ed25519_signing"
            pub_path = home / ".ssh" / "id_ed25519_signing.pub"
            original_key = key_path.read_bytes()
            original_pub = pub_path.read_bytes()

            rerun = self.run_role(
                home,
                package_changed=False,
                git_name="Alex",
                git_email="alex@example.com",
                git_signing=True,
            )
            self.assertEqual(rerun["changed"], 0)

            configured_check = self.run_role(
                home,
                package_changed=False,
                check_mode=True,
                git_name="Alex",
                git_email="alex@example.com",
                git_signing=True,
            )
            self.assertEqual(configured_check["changed"], 0)
            self.assertEqual(key_path.read_bytes(), original_key)
            self.assertEqual(pub_path.read_bytes(), original_pub)

    def test_existing_signing_key_is_preserved_and_permissions_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir()
            ssh_dir.chmod(0o755)
            key_path = ssh_dir / "id_ed25519_signing"
            pub_path = ssh_dir / "id_ed25519_signing.pub"
            subprocess.run(
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-C",
                    "preexisting-key",
                    "-f",
                    str(key_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            key_path.chmod(0o644)
            pub_path.chmod(0o600)
            original_key = key_path.read_bytes()
            original_pub = pub_path.read_text().strip()

            self.run_role(
                home,
                package_changed=False,
                git_email="alex@example.com",
                git_signing=True,
            )

            self.assertEqual(key_path.read_bytes(), original_key)
            self.assertEqual(file_mode(ssh_dir), 0o700)
            self.assertEqual(file_mode(key_path), 0o600)
            self.assertEqual(file_mode(pub_path), 0o644)
            self.assertEqual(
                (home / ".config" / "git" / "allowed_signers").read_text(),
                f'alex@example.com namespaces="git" {original_pub}\n',
            )

    def test_defaults_only_configure_credential_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.run_role(home, package_changed=True)

            self.assertFalse((home / ".ssh" / "id_ed25519_signing").exists())
            self.assertFalse((home / ".config" / "git" / "allowed_signers").exists())
            for setting in ("user.name", "user.email", "gpg.format", "commit.gpgsign"):
                result = run_git(["config", "--get", setting], home, check=False)
                self.assertNotEqual(result.returncode, 0, msg=setting)
            self.assertEqual(
                git_config_get_all(home, "credential.https://github.com.helper"),
                ["", GH_CREDENTIAL_HELPER],
            )

            rerun = self.run_role(home, package_changed=False)
            self.assertEqual(rerun["changed"], 0)

    def test_signing_enabled_without_email_skips_allowed_signers(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.run_role(home, package_changed=True, git_signing=True)

            self.assertTrue((home / ".ssh" / "id_ed25519_signing").is_file())
            self.assertTrue((home / ".ssh" / "id_ed25519_signing.pub").is_file())
            self.assertFalse((home / ".config" / "git" / "allowed_signers").exists())
            self.assertEqual(git_config_get(home, "commit.gpgsign"), "true")

            rerun = self.run_role(home, package_changed=False, git_signing=True)
            self.assertEqual(rerun["changed"], 0)


if __name__ == "__main__":
    unittest.main()
