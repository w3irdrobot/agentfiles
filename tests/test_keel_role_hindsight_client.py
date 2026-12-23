"""Tests for the hindsight_client Ansible role, its committed npm pin,
keel-hindsight-install, and keel-hindsight-config."""

import getpass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
    BUILD_LINK,
    FIXTURE_INVENTORY,
    REAL_ANSIBLE_PLAYBOOK,
    ROLES_DIR,
    ROOT,
    find_task,
    load_role_yaml,
    needs_ansible,
    role_play,
    run_playbook,
    sha256,
    ssh_exec_lines,
)

ROLE_DIR = ROLES_DIR / "hindsight_client"
HINDSIGHT_INSTALL = ROLE_DIR / "files/keel-hindsight-install"
HINDSIGHT_CONFIG = ROLE_DIR / "files/keel-hindsight-config"
PIN_DIR = ROLE_DIR / "files/hindsight"
LAUNCHER_TEMPLATE = ROLE_DIR / "templates/hindsight-launcher.j2"

HINDSIGHT_PACKAGE = "@vectorize-io/hindsight-coding-agents"
PINNED_VERSION = "0.10.1"
OTHER_VERSION = "0.9.0"
NEW_VERSION = "0.10.2"
LOCKFILE_SHA256 = sha256((PIN_DIR / "package-lock.json").read_bytes())
MARKER = ".keel-installed"
PRIMARY_IP = "100.70.1.10"
HINDSIGHT_PORT = 8888
API_URL = f"http://{PRIMARY_IP}:{HINDSIGHT_PORT}"
TOKEN_SENTINEL = "sentinel-hindsight-api-token-do-not-print"
ENTRYPOINT_REL = "node_modules/@vectorize-io/hindsight-coding-agents/dist/installer.js"

# Stubs for keel-hindsight-install unit tests. Each appends what it was asked
# to do to $STUB_LOG and fails when $STUB_FAIL names its step.
STUB_INSTALL_NPM = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    echo "npm $*" >>"$STUB_LOG"
    case "$1" in
      ci)
        [[ "${STUB_FAIL:-}" != ci ]] || exit 1
        if [[ "${STUB_FAIL:-}" != missing-entry ]]; then
          mkdir -p node_modules/@vectorize-io/hindsight-coding-agents/dist
          echo 'console.log("stub");' >node_modules/@vectorize-io/hindsight-coding-agents/dist/installer.js
        fi
        ;;
      audit)
        [[ "${STUB_FAIL:-}" != audit ]] || exit 1
        ;;
      *) exit 2 ;;
    esac
    """)

STUB_INSTALL_NODE = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    case "$1" in
      --check)
        echo "node --check $2: $(ls -A "$(dirname "$2")/../../../.." | tr '\\n' ' ')" >>"$STUB_LOG"
        [[ "${STUB_FAIL:-}" != syntax ]] || exit 1
        ;;
      -e)
        echo "node -e sqlite-check" >>"$STUB_LOG"
        [[ "${STUB_FAIL:-}" != sqlite ]] || exit 1
        ;;
      *) exit 2 ;;
    esac
    """)

# Stubs for Ansible role playbook tests.
STUB_NIX = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$2" == *#keel-node ]] || exit 2
    store="$STUB_NIX_STORE/keel-node-1"
    # Hosts in one play build at the same time; like a real store path, the
    # first finished build wins and the others reuse it.
    if [[ ! -d "$store" ]]; then
      staged="$(mktemp -d "$STUB_NIX_STORE/.keel-node.XXXXXX")"
      mkdir "$staged/bin"
      cp "$STUB_NODE_BIN/node" "$STUB_NODE_BIN/npm" "$staged/bin/"
      mv -T "$staged" "$store" 2>/dev/null || rm -rf -- "$staged"
    fi
    ln -sfn "$store" "$4"
    """)

STUB_ROLE_NPM = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    echo "npm $*" >>"$STUB_CALL_LOG"
    if [[ "$1" == ci ]]; then
      mkdir -p node_modules/@vectorize-io/hindsight-coding-agents/dist
      cp "$STUB_NODE_BIN/installer.js" node_modules/@vectorize-io/hindsight-coding-agents/dist/installer.js
    fi
    """)

STUB_ROLE_NODE = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    case "${1:-}" in
      --check|-e) exit 0 ;;
      *) exec bash "$@" ;;
    esac
    """)

FAKE_INSTALLER = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    printf 'install PATH=%s ARGS=%s\\n' "$PATH" "$*" >>"$STUB_CALL_LOG"
    # Simulate upstream installer creating coding-agent.json without apiToken
    # and with wide permissions, so keel-hindsight-config must tighten and merge.
    mkdir -p "$HOME/.hindsight"
    if [[ ! -f "$HOME/.hindsight/coding-agent.json" ]]; then
      printf '{"serverMode":"self-hosted","optInOnly":true}\\n' >"$HOME/.hindsight/coding-agent.json"
      chmod 0644 "$HOME/.hindsight/coding-agent.json"
    fi
    """)

STUB_TAILSCALE = textwrap.dedent("""\
    #!/bin/bash
    [[ "$*" == "ip -4" ]] || exit 2
    echo "tailscale $*" >>"$STUB_CALL_LOG"
    cat "$STUB_PRIMARY_HOME/tailscale-ip" 2>/dev/null
    """)


def write_exec(path, text):
    path.write_text(text)
    path.chmod(0o755)


def lockfile_sha256(pin_dir):
    return hashlib.sha256((pin_dir / "package-lock.json").read_bytes()).hexdigest()


def write_pin(directory, version):
    """A copy of the committed pin bumped to version with a distinct lockfile hash."""
    directory.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        text = (PIN_DIR / name).read_text()
        (directory / name).write_text(text.replace(PINNED_VERSION, version))
    return directory


def with_helpers_copied_to(tasks, destinations):
    """Point root-owned helper copy tasks at scratch destinations."""
    rewritten = []
    for task in tasks:
        destination = destinations.get(task.get("name"))
        if destination:
            source = HINDSIGHT_CONFIG.parent / task["ansible.builtin.copy"]["src"]
            copy = {"src": str(source), "dest": str(destination), "mode": "0755"}
            task = dict(task, **{"ansible.builtin.copy": copy})
        if "block" in task:
            task = dict(task, block=with_helpers_copied_to(task["block"], destinations))
        rewritten.append(task)
    return rewritten


def run_inventory_playbook(play, inventory, extra_vars, check_mode=False,
                           env_overrides=None, tags=None):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        if isinstance(play, Path):
            playbook = play
        else:
            playbook = tmp_path / "play.yaml"
            playbook.write_text(yaml.safe_dump(play))
        inv_file = tmp_path / "inventory.json"
        inv_file.write_text(json.dumps(inventory))
        vars_file = tmp_path / "vars.json"
        vars_file.write_text(json.dumps(extra_vars))
        command = [
            str(REAL_ANSIBLE_PLAYBOOK),
            "-i", str(inv_file),
            "-e", f"@{vars_file}",
        ]
        if check_mode:
            command.append("--check")
        if tags:
            command.extend(["--tags", tags])
        command.append(str(playbook))
        env = dict(
            os.environ,
            ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"),
            ANSIBLE_STDOUT_CALLBACK="json",
        )
        env.update(env_overrides or {})
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)


def host_task_results(result, host):
    report = json.loads(result.stdout)
    results = []
    for play in report["plays"]:
        for task in play["tasks"]:
            if host in task["hosts"]:
                results.append((task["task"]["name"], task["hosts"][host]))
    return results


def host_changed_tasks(result, host):
    return [name for name, outcome in host_task_results(result, host)
            if outcome.get("changed")]


class HindsightPinTest(unittest.TestCase):
    """The committed package.json and package-lock.json the role installs."""

    def setUp(self):
        self.package = json.loads((PIN_DIR / "package.json").read_text())
        self.lockfile = json.loads((PIN_DIR / "package-lock.json").read_text())

    def pinned_version(self):
        return self.package["dependencies"][HINDSIGHT_PACKAGE]

    def test_pins_exact_version_0_10_1(self):
        self.assertEqual(self.pinned_version(), PINNED_VERSION)

    def test_lockfile_is_v3_and_matches_the_pin(self):
        root = self.lockfile["packages"][""]
        installed = self.lockfile["packages"][f"node_modules/{HINDSIGHT_PACKAGE}"]
        self.assertEqual(self.lockfile["lockfileVersion"], 3)
        self.assertEqual(root["dependencies"], {HINDSIGHT_PACKAGE: self.pinned_version()})
        self.assertEqual(installed["version"], self.pinned_version())
        self.assertIn("integrity", installed)

    def test_lockfile_has_zero_install_script_packages(self):
        with_scripts = {
            path.rpartition("node_modules/")[2]
            for path, package in self.lockfile["packages"].items()
            if package.get("hasInstallScript")
        }
        self.assertEqual(with_scripts, set())


class HindsightInstallTest(unittest.TestCase):
    """keel-hindsight-install with npm and node stubbed on PATH."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        self.home.mkdir()
        self.node_bin = scratch / "node/bin"
        self.node_bin.mkdir(parents=True)
        write_exec(self.node_bin / "npm", STUB_INSTALL_NPM)
        write_exec(self.node_bin / "node", STUB_INSTALL_NODE)
        self.log = scratch / "stub.log"
        self.hindsight_root = self.home / ".local/share/hindsight"
        self.versions = self.hindsight_root / "versions"
        self.staging = self.hindsight_root / "staging"
        self.version_dir = self.versions / PINNED_VERSION

    def install(self, fail_step=None):
        command = [
            str(HINDSIGHT_INSTALL),
            "--pin-dir", str(PIN_DIR),
            "--versions-dir", str(self.versions),
            "--node-bin", str(self.node_bin),
            "--version", PINNED_VERSION,
            "--lockfile-sha256", LOCKFILE_SHA256,
        ]
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "STUB_LOG": str(self.log)}
        if fail_step:
            env["STUB_FAIL"] = fail_step
        return subprocess.run(command, env=env, capture_output=True, text=True)

    def install_ok(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")

    def stub_calls(self):
        return self.log.read_text().splitlines()

    def add_installed_version(self, version, marker="old-lockfile-hash\n"):
        directory = self.versions / version
        (directory / "node_modules").mkdir(parents=True, exist_ok=True)
        (directory / MARKER).write_text(marker)
        return directory

    def test_success_installs_version_writes_npmrc_and_marker(self):
        self.install_ok()

        self.assertTrue((self.version_dir / ENTRYPOINT_REL).is_file())
        self.assertEqual((self.version_dir / ".npmrc").read_text(), "ignore-scripts=true\n")
        self.assertEqual((self.version_dir / MARKER).read_text(), f"{LOCKFILE_SHA256}\n")
        self.assertEqual(
            (self.version_dir / "package-lock.json").read_bytes(),
            (PIN_DIR / "package-lock.json").read_bytes(),
        )
        self.assertFalse(self.staging.exists())

    def test_runs_ci_audit_syntax_and_sqlite_checks_before_marker(self):
        self.install_ok()

        calls = self.stub_calls()
        self.assertEqual(calls[0], "npm ci --ignore-scripts")
        self.assertEqual(calls[1], "npm audit signatures")
        self.assertTrue(calls[2].startswith(f"node --check {self.staging}/{PINNED_VERSION}."))
        self.assertNotIn(MARKER, calls[2])
        self.assertEqual(calls[3], "node -e sqlite-check")

    def test_each_failing_step_leaves_versions_untouched(self):
        for step in ("ci", "audit", "missing-entry", "syntax", "sqlite"):
            with self.subTest(step):
                other = self.add_installed_version(OTHER_VERSION)

                result = self.install(fail_step=step)

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.version_dir.exists())
                self.assertFalse(self.staging.exists())
                self.assertEqual((other / MARKER).read_text(), "old-lockfile-hash\n")
                self.assertTrue((other / "node_modules").is_dir())

    def test_failure_keeps_existing_install_of_same_version(self):
        self.add_installed_version(PINNED_VERSION)

        result = self.install(fail_step="audit")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.version_dir / MARKER).read_text(), "old-lockfile-hash\n")

    def test_removes_stale_staging_from_interrupted_run(self):
        stale = self.staging / f"{PINNED_VERSION}.abc123"
        stale.mkdir(parents=True)
        (stale / "half-installed").touch()

        self.install_ok()

        self.assertFalse(self.staging.exists())

    def test_atomically_replaces_existing_install_of_same_version(self):
        old = self.add_installed_version(PINNED_VERSION)
        (old / "from-old-install").touch()

        self.install_ok()

        self.assertFalse((self.version_dir / "from-old-install").exists())
        self.assertEqual((self.version_dir / MARKER).read_text(), f"{LOCKFILE_SHA256}\n")
        self.assertNotIn(MARKER, self.stub_calls()[2])

    def test_leaves_other_versions_alone(self):
        other = self.add_installed_version(OTHER_VERSION)

        self.install_ok()

        self.assertEqual((other / MARKER).read_text(), "old-lockfile-hash\n")

    def test_missing_argument_is_usage_error(self):
        result = subprocess.run(
            [str(HINDSIGHT_INSTALL), "--pin-dir", str(PIN_DIR)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: keel-hindsight-install", result.stderr)


@unittest.skipUnless(
    os.environ.get("KEEL_HINDSIGHT_NPM_E2E") == "1",
    "set KEEL_HINDSIGHT_NPM_E2E=1 to install Hindsight coding agents from the npm registry",
)
@needs_ansible
class RealHindsightInstallTest(unittest.TestCase):
    """The committed pin installed for real with keel-node's Node and npm,
    then invoked through a launcher rendered from the role's template."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        self.home.mkdir()
        self.node_link = scratch / "node"
        self.versions = scratch / "hindsight/versions"
        self.launcher = scratch / "hindsight-coding-agents"

    def build_node(self):
        nix = shutil.which("nix")
        self.assertIsNotNone(nix, "nix is needed to build keel-node")
        subprocess.run(
            [nix, "build", f"{ROOT}#keel-node", "--out-link", str(self.node_link)],
            check=True,
        )

    def render_launcher(self):
        play = [{
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": [{
                "ansible.builtin.template": {
                    "src": str(LAUNCHER_TEMPLATE),
                    "dest": str(self.launcher),
                    "mode": "0755",
                },
            }],
        }]
        extra = {
            "keel_node_out_link": str(self.node_link),
            "keel_hindsight_versions_dir": str(self.versions),
            "keel_hindsight_version": PINNED_VERSION,
        }
        result = run_playbook(play, extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_installs_the_pin_and_runs_it_through_the_launcher(self):
        self.build_node()

        result = subprocess.run(
            [
                str(HINDSIGHT_INSTALL),
                "--pin-dir", str(PIN_DIR),
                "--versions-dir", str(self.versions),
                "--node-bin", str(self.node_link / "bin"),
                "--version", PINNED_VERSION,
                "--lockfile-sha256", LOCKFILE_SHA256,
            ],
            env=dict(os.environ, HOME=str(self.home)),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertEqual(
            (self.versions / PINNED_VERSION / MARKER).read_text(),
            f"{LOCKFILE_SHA256}\n",
        )

        self.render_launcher()
        # The CLI prints its version banner and usage on --help (exiting 1 on
        # abort), confirming the launcher executes dist/installer.js under keel-node.
        cli = subprocess.run(
            [str(self.launcher), "--help"],
            env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)},
            capture_output=True, text=True,
        )
        output = cli.stdout + cli.stderr
        self.assertIn(f"v{PINNED_VERSION}", output)
        self.assertIn("usage: hindsight-coding-agents", output)


class HindsightConfigTest(unittest.TestCase):
    """keel-hindsight-config against fixture configs and stdin-passed secrets."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.config = self.scratch / ".hindsight/coding-agent.json"

    def run_helper(self, set_args=(), token=None, check=False):
        command = [sys.executable, "-I", str(HINDSIGHT_CONFIG), str(self.config)]
        for assignment in set_args:
            command += ["--set", assignment]
        if token is not None:
            command += ["--set-stdin", "apiToken"]
        if check:
            command.append("--check")
        return subprocess.run(command, env={"PATH": "/usr/bin:/bin"}, input=token or "",
                              capture_output=True, text=True)

    def standard_args(self):
        return (
            'serverMode="self-hosted"',
            f"apiUrl={json.dumps(API_URL)}",
            "autoUpdate=false",
        )

    def read_config(self):
        return json.loads(self.config.read_text())

    def test_creates_parent_dir_0700_and_config_0600_with_stdin_token(self):
        set_args = self.standard_args()
        result = self.run_helper(
            set_args, TOKEN_SENTINEL,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)
        self.assertEqual(self.config.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.read_config(), {
            "serverMode": "self-hosted",
            "apiUrl": API_URL,
            "autoUpdate": False,
            "apiToken": TOKEN_SENTINEL,
        })

    def test_merges_and_preserves_unmanaged_keys(self):
        self.config.parent.mkdir(mode=0o700)
        self.config.write_text(json.dumps({
            "optInOnly": True,
            "banks": {"default": "personal"},
            "harnesses": {"codex": {"enabled": True}},
            "apiUrl": "http://127.0.0.1:8888",
        }))
        set_args = self.standard_args()

        result = self.run_helper(
            set_args, TOKEN_SENTINEL,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertEqual(self.read_config(), {
            "optInOnly": True,
            "banks": {"default": "personal"},
            "harnesses": {"codex": {"enabled": True}},
            "serverMode": "self-hosted",
            "apiUrl": API_URL,
            "autoUpdate": False,
            "apiToken": TOKEN_SENTINEL,
        })

    def test_second_run_is_unchanged_and_does_not_rewrite(self):
        set_args = self.standard_args()
        self.assertEqual(self.run_helper(set_args, TOKEN_SENTINEL).stdout, "CHANGED\n")
        before = self.config.stat()

        second = self.run_helper(set_args, TOKEN_SENTINEL)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "UNCHANGED\n")
        self.assertNotIn(TOKEN_SENTINEL, second.stdout + second.stderr)
        after = self.config.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_tightens_wide_mode_even_when_values_match(self):
        set_args = self.standard_args()
        self.run_helper(set_args, TOKEN_SENTINEL)
        self.config.chmod(0o644)

        result = self.run_helper(set_args, TOKEN_SENTINEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_check_reports_change_without_creating_dir_or_file(self):
        set_args = self.standard_args()
        result = self.run_helper(
            set_args, TOKEN_SENTINEL, check=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.config.parent.exists())

    def test_check_reports_unchanged_when_already_matching(self):
        set_args = self.standard_args()
        self.run_helper(set_args, TOKEN_SENTINEL)

        result = self.run_helper(set_args, TOKEN_SENTINEL, check=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")

    def test_empty_stdin_token_fails_without_writing(self):
        for token in ("", "\n"):
            with self.subTest(token=token):
                result = self.run_helper(token=token)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("stdin for apiToken is empty", result.stderr)
                self.assertFalse(self.config.exists())

    def test_refuses_invalid_existing_config_without_touching_it(self):
        self.config.parent.mkdir(mode=0o700)
        for text in ("[]", "{not json", '{"nested": "scalar"}'):
            with self.subTest(text=text):
                self.config.write_text(text)
                self.config.chmod(0o644)

                result = self.run_helper(
                    set_args=('nested.key="v"',),
                    token=TOKEN_SENTINEL,
                )

                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)
                self.assertEqual(self.config.read_text(), text)
                self.assertEqual(self.config.stat().st_mode & 0o777, 0o644)

    def test_refuses_invalid_json_assignment_without_echoing_value(self):
        result = self.run_helper(set_args=(f"apiToken={TOKEN_SENTINEL}",))
        self.assertEqual(result.returncode, 2)
        self.assertIn("value for apiToken is not valid JSON", result.stderr)
        self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)
        self.assertFalse(self.config.exists())

    def test_requires_at_least_one_assignment(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 2)
        self.assertIn("at least one --set or --set-stdin", result.stderr)


@needs_ansible
class HindsightClientSecretArgvTest(unittest.TestCase):
    """Ansible renders environment: into the SSH command line, which any
    local user can read with ps (D-116)."""

    def test_api_token_stays_out_of_ssh_command_lines(self):
        tasks = [find_task(load_role_yaml("hindsight_client", "tasks/main.yaml"),
                           "Merge Keel's keys into ~/.hindsight/coding-agent.json")]
        variables = {
            **load_role_yaml("hindsight_client", "defaults/main.yaml"),
            **load_role_yaml("hindsight_client", "vars/main.yaml"),
            "keel_exec_user": "keel",
            "keel_hindsight_primary_ipv4": "100.64.0.1",
            "keel_hindsight_api_url": "http://100.64.0.1:8888",
            "keel_hindsight_api_token": TOKEN_SENTINEL,
            "keel_hindsight_api_token_present": True,
            "keel_hindsight_config_helper_copy": {"changed": False},
        }
        for check in (False, True):
            with self.subTest(check=check):
                lines = ssh_exec_lines(tasks, variables, check_mode=check)
                self.assertTrue(lines, "no SSH command was logged")
                self.assertFalse([line for line in lines if TOKEN_SENTINEL in line])


@needs_ansible
class HindsightClientRoleTest(unittest.TestCase):
    """The hindsight_client role through pinned ansible-playbook with a
    two-host local inventory (primary + worker) and stubbed Nix/npm/Tailscale."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.primary_home = scratch / "primary-home"
        self.worker_home = scratch / "worker-home"
        for home in (self.primary_home, self.worker_home):
            (home / ".local/state/keel/flake").mkdir(parents=True)
        (self.primary_home / "tailscale-ip").write_text(f"{PRIMARY_IP}\nfd7a:115c:a1e0::1\n")
        self.primary_token = self.primary_home / ".local/state/keel/hindsight/api-token"
        self.primary_token.parent.mkdir(parents=True)
        self.primary_token.write_text(f"{TOKEN_SENTINEL}\n")
        self.primary_token.chmod(0o600)

        bin_dir = scratch / "bin"
        bin_dir.mkdir()
        write_exec(bin_dir / "nix", STUB_NIX)
        write_exec(bin_dir / "tailscale", STUB_TAILSCALE)

        node_bin = scratch / "node-bin"
        node_bin.mkdir()
        write_exec(node_bin / "node", STUB_ROLE_NODE)
        write_exec(node_bin / "npm", STUB_ROLE_NPM)
        write_exec(node_bin / "installer.js", FAKE_INSTALLER)

        store = scratch / "store"
        store.mkdir()

        self.helper = scratch / "libexec/keel-hindsight-config"
        self.helper.parent.mkdir()
        self.install_helper = scratch / "libexec/keel-hindsight-install"
        self.new_pin = write_pin(scratch / "new-pin", NEW_VERSION)
        self.call_log = scratch / "calls.log"
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "STUB_NIX_STORE": str(store),
            "STUB_NODE_BIN": str(node_bin),
            "STUB_PRIMARY_HOME": str(self.primary_home),
            "STUB_CALL_LOG": str(self.call_log),
        }

    def build_inventory(self, targets=("primary", "worker"), host_overrides=None):
        user = getpass.getuser()
        overrides = host_overrides or {}
        role_defaults = yaml.safe_load((ROLE_DIR / "defaults/main.yaml").read_text())
        all_hosts = {
            "primary": {
                "ansible_connection": "local",
                "keel_exec_user": user,
                "keel_exec_home": str(self.primary_home),
                "keel_enable_hindsight": True,
                "keel_primary_node": "primary",
                **overrides.get("primary", {}),
            },
            "worker": {
                "ansible_connection": "local",
                "keel_exec_user": user,
                "keel_exec_home": str(self.worker_home),
                "keel_enable_hindsight": True,
                "keel_primary_node": "primary",
                **overrides.get("worker", {}),
            },
        }
        return {
            "all": {
                "vars": role_defaults,
                "hosts": all_hosts,
                "children": {
                    "keel_targets": {
                        "hosts": {name: {} for name in targets},
                    },
                },
            },
        }

    def run_role(self, targets=("primary", "worker"), check_mode=False,
                 host_overrides=None, **extra_overrides):
        play = role_play(
            "hindsight_client",
            drop_tasks=("Ensure /usr/local/libexec exists",),
        )
        play["hosts"] = "keel_targets"
        play["tasks"] = with_helpers_copied_to(play["tasks"], {
            "Install the keel-hindsight-config helper": self.helper,
            "Install the keel-hindsight-install helper": self.install_helper,
        })
        # Role defaults live in inventory all.vars so per-host overrides work
        # with normal Ansible precedence; role vars stay on the play without
        # overwriting per-host keel_exec_home.
        role_vars = yaml.safe_load((ROLE_DIR / "vars/main.yaml").read_text())
        role_vars.pop("keel_exec_home", None)
        play.pop("vars_files", None)
        play["vars"] = role_vars
        # Each host needs HOME pointing to its own scratch home because
        # become is stripped in local tests.
        play["environment"] = {"HOME": "{{ keel_exec_home }}"}

        extra = {
            "keel_nix_build_link": str(BUILD_LINK),
            "keel_hindsight_config_helper": str(self.helper),
            "keel_hindsight_install_helper": str(self.install_helper),
            "keel_hindsight_pin_source": str(PIN_DIR),
        }
        extra.update(extra_overrides)
        inventory = self.build_inventory(targets=targets, host_overrides=host_overrides)
        return run_inventory_playbook([play], inventory, extra, check_mode, self.env)

    def run_role_ok(self, **kwargs):
        result = self.run_role(**kwargs)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def calls(self):
        return self.call_log.read_text().splitlines() if self.call_log.exists() else []

    def clear_calls(self):
        self.call_log.unlink(missing_ok=True)

    def test_role_passes_ansible_syntax_check(self):
        play = [{"hosts": "all", "become": True, "roles": [{"role": "hindsight_client"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "hindsight_client.yaml"
            playbook.write_text(yaml.safe_dump(play))
            result = subprocess.run(
                [
                    str(REAL_ANSIBLE_PLAYBOOK),
                    "-i", str(FIXTURE_INVENTORY),
                    "--syntax-check", str(playbook),
                ],
                cwd=ROOT,
                env=dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg")),
                capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_primary_and_worker_install_link_wire_and_merge_idempotently(self):
        result = self.run_role_ok()

        # Secret never appears anywhere in Ansible stdout or stderr.
        self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)

        # Primary Tailscale IP lookup ran once for the whole play via delegate_to.
        self.assertEqual(self.calls().count("tailscale ip -4"), 1)
        primary_tasks = dict(host_task_results(result, "primary"))
        self.assertEqual(
            primary_tasks["Read the primary node's Tailscale IPv4"]["_ansible_delegated_vars"]["ansible_delegated_host"],
            "primary",
        )
        self.assertTrue(
            primary_tasks["Read the primary node's Hindsight API token"]["_ansible_no_log"]
        )

        for home, host in ((self.primary_home, "primary"), (self.worker_home, "worker")):
            with self.subTest(host=host):
                node_link = home / ".local/bin/node"
                self.assertTrue(node_link.is_symlink())
                self.assertEqual(
                    os.readlink(node_link),
                    str(home / ".local/state/keel/node/bin/node"),
                )

                launcher = home / ".local/bin/hindsight-coding-agents"
                self.assertTrue(launcher.is_file())
                self.assertFalse(launcher.is_symlink())
                self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
                self.assertIn(
                    f"versions/{PINNED_VERSION}/node_modules/@vectorize-io/hindsight-coding-agents/dist/installer.js",
                    launcher.read_text(),
                )

                marker = home / f".local/share/hindsight/versions/{PINNED_VERSION}/{MARKER}"
                self.assertEqual(marker.read_text(), f"{LOCKFILE_SHA256}\n")

                wired = home / ".hindsight/coding-agents/.keel-wired"
                self.assertEqual(
                    wired.read_text(),
                    f"{LOCKFILE_SHA256} antigravity-cli claude-code codex\n",
                )

                config_path = home / ".hindsight/coding-agent.json"
                self.assertEqual(config_path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(config_path.read_text()), {
                    "serverMode": "self-hosted",
                    "optInOnly": True,
                    "apiUrl": API_URL,
                    "autoUpdate": False,
                    "apiToken": TOKEN_SENTINEL,
                })

        install_calls = [line for line in self.calls() if line.startswith("install ")]
        self.assertEqual(len(install_calls), 2)
        for line in install_calls:
            self.assertNotIn("--api-token", line)
            self.assertNotIn(TOKEN_SENTINEL, line)
            self.assertIn(
                f"ARGS=install antigravity-cli claude-code codex --server self-hosted --api-url {API_URL}",
                line,
            )
        for home in (self.primary_home, self.worker_home):
            # Launcher prepends keel-node/bin ahead of the task's PATH
            # (~/.local/bin:~/.local/state/keel/node/bin:...).
            expected_path = (
                f"PATH={home}/.local/state/keel/node/bin:"
                f"{home}/.local/bin:{home}/.local/state/keel/node/bin:"
            )
            self.assertTrue(
                any(expected_path in line for line in install_calls),
                f"expected {expected_path} in {install_calls}",
            )

        # Rerun and --check rerun are both fully idempotent.
        self.clear_calls()
        rerun = self.run_role_ok()
        self.assertNotIn(TOKEN_SENTINEL, rerun.stdout + rerun.stderr)
        self.assertEqual(host_changed_tasks(rerun, "primary"), [])
        self.assertEqual(host_changed_tasks(rerun, "worker"), [])
        self.assertEqual(
            [c for c in self.calls() if c.startswith(("npm ", "install "))],
            [],
        )

        self.clear_calls()
        check_rerun = self.run_role_ok(check_mode=True)
        self.assertNotIn(TOKEN_SENTINEL, check_rerun.stdout + check_rerun.stderr)
        self.assertEqual(host_changed_tasks(check_rerun, "primary"), [])
        self.assertEqual(host_changed_tasks(check_rerun, "worker"), [])

    def test_worker_only_run_delegates_to_primary_without_touching_primary(self):
        result = self.run_role_ok(targets=("worker",))

        self.assertNotIn(TOKEN_SENTINEL, result.stdout + result.stderr)
        worker_config = self.worker_home / ".hindsight/coding-agent.json"
        self.assertEqual(json.loads(worker_config.read_text())["apiToken"], TOKEN_SENTINEL)
        self.assertFalse((self.primary_home / ".hindsight").exists())
        self.assertFalse((self.primary_home / ".local/bin").exists())

    def test_fresh_check_mode_reports_planned_work_without_writing(self):
        self.primary_token.unlink()

        result = self.run_role_ok(check_mode=True)

        worker_changed = host_changed_tasks(result, "worker")
        self.assertIn("Report that a real run would install Hindsight coding agents", worker_changed)
        self.assertIn("Report that a real run would wire Hindsight harnesses", worker_changed)
        self.assertIn("Report what a real run would set in ~/.hindsight/coding-agent.json", worker_changed)
        self.assertFalse(self.helper.exists())
        self.assertFalse(self.install_helper.exists())
        self.assertFalse((self.worker_home / ".local/bin").exists())
        self.assertFalse((self.worker_home / ".hindsight").exists())
        self.assertEqual([c for c in self.calls() if c.startswith(("npm ", "install "))], [])

    def test_check_mode_tolerates_missing_primary_tailscale_ip(self):
        (self.primary_home / "tailscale-ip").unlink()
        self.primary_token.unlink()

        result = self.run_role_ok(check_mode=True)

        self.assertNotIn("skipping Hindsight client", result.stdout)
        self.assertIn(
            "Report what a real run would set in ~/.hindsight/coding-agent.json",
            host_changed_tasks(result, "worker"),
        )
        self.assertIn("the primary's Tailscale IPv4", result.stdout)

    def test_skips_cleanly_when_primary_has_no_tailscale_ip(self):
        (self.primary_home / "tailscale-ip").unlink()

        result = self.run_role_ok()

        self.assertEqual(host_changed_tasks(result, "primary"), [])
        self.assertEqual(host_changed_tasks(result, "worker"), [])
        self.assertIn(
            "Tailscale has no IPv4 on primary node primary; skipping Hindsight client.",
            result.stdout,
        )
        self.assertFalse(self.helper.exists())
        self.assertFalse((self.worker_home / ".local/bin").exists())
        self.assertFalse((self.worker_home / ".hindsight").exists())

    def test_missing_or_empty_primary_token_fails_clearly(self):
        for state in ("missing", "empty"):
            with self.subTest(state=state):
                if state == "missing":
                    self.primary_token.unlink(missing_ok=True)
                else:
                    self.primary_token.write_text("   \n")

                result = self.run_role()

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "Primary node primary does not have Hindsight configured yet; "
                    "run keel configure primary first",
                    result.stdout + result.stderr,
                )
                self.assertFalse((self.worker_home / ".hindsight").exists())

    def test_disabled_role_does_nothing(self):
        result = self.run_role_ok(
            targets=("worker",),
            host_overrides={"worker": {
                "keel_enable_hindsight": False,
                "keel_primary_node": "",
            }},
        )

        self.assertEqual(host_changed_tasks(result, "worker"), [])
        self.assertFalse((self.worker_home / ".hindsight").exists())
        self.assertFalse((self.worker_home / ".local/bin").exists())

    def test_site_looks_up_primary_once_when_first_target_is_disabled(self):
        inventory = self.build_inventory(targets=("disabled", "primary", "worker"))
        hosts = inventory["all"]["hosts"]
        inventory["all"]["hosts"] = {
            "disabled": {"ansible_connection": "local", "keel_enable_hindsight": False},
            **hosts,
        }
        hosts["primary"]["keel_node_role"] = "primary"
        result = run_inventory_playbook(
            ANSIBLE_DIR / "site.yaml",
            inventory,
            {
                "ansible_become": False,
                "keel_exec_home": str(self.primary_home.parent / "{{ inventory_hostname }}-home"),
                "keel_hindsight_config_helper": str(self.helper),
                "keel_hindsight_install_helper": str(self.install_helper),
            },
            check_mode=True,
            env_overrides=self.env,
            tags="hindsight_client",
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), ["tailscale ip -4"])
        preview = "Report what a real run would set in ~/.hindsight/coding-agent.json"
        for host in ("primary", "worker"):
            self.assertIn(f"hindsight_client : {preview}", host_changed_tasks(result, host))
        self.assertEqual(host_changed_tasks(result, "disabled"), [])

    def test_partial_and_empty_harness_selection(self):
        self.run_role_ok(
            targets=("worker",),
            host_overrides={"worker": {"keel_enable_codex": False}},
        )
        wired = self.worker_home / ".hindsight/coding-agents/.keel-wired"
        self.assertEqual(wired.read_text(), f"{LOCKFILE_SHA256} antigravity-cli claude-code\n")

        # Enabling codex re-wires harnesses without re-running npm install.
        self.clear_calls()
        self.run_role_ok(
            targets=("worker",),
            host_overrides={"worker": {"keel_enable_codex": True}},
        )
        self.assertEqual(wired.read_text(), f"{LOCKFILE_SHA256} antigravity-cli claude-code codex\n")
        self.assertEqual([c for c in self.calls() if c.startswith("npm ")], [])
        self.assertEqual(len([c for c in self.calls() if c.startswith("install ")]), 1)

    def test_zero_enabled_harnesses_skips_wiring_but_configures_client(self):
        self.run_role_ok(
            targets=("worker",),
            host_overrides={"worker": {
                "keel_enable_claude": False,
                "keel_enable_codex": False,
                "keel_enable_agy": False,
            }},
        )
        self.assertEqual([c for c in self.calls() if c.startswith("install ")], [])
        self.assertFalse((self.worker_home / ".hindsight/coding-agents/.keel-wired").exists())
        worker_config = self.worker_home / ".hindsight/coding-agent.json"
        self.assertEqual(json.loads(worker_config.read_text())["apiToken"], TOKEN_SENTINEL)

    def test_upgrade_prunes_older_marked_versions_and_rewires(self):
        self.run_role_ok(targets=("worker",))
        versions = self.worker_home / ".local/share/hindsight/versions"
        unmarked = versions / "0.8.0"
        (unmarked / "node_modules").mkdir(parents=True)
        self.clear_calls()

        self.run_role_ok(
            targets=("worker",),
            keel_hindsight_pin_source=str(self.new_pin),
        )

        self.assertFalse((versions / PINNED_VERSION).exists())
        self.assertTrue((versions / NEW_VERSION / MARKER).exists())
        self.assertTrue(unmarked.is_dir())
        wired = self.worker_home / ".hindsight/coding-agents/.keel-wired"
        self.assertEqual(
            wired.read_text(),
            f"{lockfile_sha256(self.new_pin)} antigravity-cli claude-code codex\n",
        )
        self.assertEqual(len([c for c in self.calls() if c.startswith("install ")]), 1)


if __name__ == "__main__":
    unittest.main()
