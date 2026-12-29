"""keel-paseo-config against fixture configs, the committed Paseo pin, and the
paseo role through the pinned ansible-playbook with Nix, npm, Tailscale, and
systemctl stubbed."""

import getpass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
    BUILD_LINK,
    ROLES_DIR,
    changed_tasks,
    needs_ansible,
    role_play,
    run_playbook,
    task_results,
)

PASEO_CONFIG = ROLES_DIR / "paseo/files/keel-paseo-config"
PASEO_INSTALL = ROLES_DIR / "paseo/files/keel-paseo-install"
PIN_DIR = ROLES_DIR / "paseo/files/paseo"
PASEO_PACKAGE = "@getpaseo/cli"
PINNED_VERSION = "0.23.0"
NEW_VERSION = "0.23.1"
MARKER = ".keel-installed"
TAILSCALE_IP = "100.70.1.5"
LISTEN = f"{TAILSCALE_IP}:6767"
# A value no helper or verify output may ever contain.
PASSWORD_SENTINEL = "$2b$12$sentinel-password-hash-do-not-print"


def listen_assignment(listen=LISTEN):
    return f"daemon.listen={json.dumps(listen)}"


class PaseoConfigTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / "config.json"

    def run_helper(self, *assignments, check=False):
        command = [sys.executable, "-I", PASEO_CONFIG, self.config]
        for assignment in assignments:
            command += ["--set", assignment]
        if check:
            command.append("--check")
        return subprocess.run(command, capture_output=True, text=True)

    def set_listen(self, **options):
        result = self.run_helper(listen_assignment(), **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(PASSWORD_SENTINEL, result.stdout + result.stderr)
        return result.stdout

    def write_config(self, config):
        self.config.write_text(json.dumps(config))

    def read_config(self):
        return json.loads(self.config.read_text())

    def test_sets_listen_and_keeps_the_password_and_other_keys(self):
        self.write_config({
            "daemon": {"listen": "127.0.0.1:6767", "auth": {"password": PASSWORD_SENTINEL}},
            "agents": {"providers": {"claude": {"enabled": True}}},
            "version": 3,
        })

        self.assertEqual(self.set_listen(), "CHANGED\n")

        self.assertEqual(self.read_config(), {
            "daemon": {"listen": LISTEN, "auth": {"password": PASSWORD_SENTINEL}},
            "agents": {"providers": {"claude": {"enabled": True}}},
            "version": 3,
        })

    def test_writes_mode_0600(self):
        self.config.write_text("{}")
        self.config.chmod(0o644)

        self.set_listen()

        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_second_run_is_unchanged_and_does_not_rewrite(self):
        self.set_listen()
        before = self.config.stat()

        self.assertEqual(self.set_listen(), "UNCHANGED\n")

        after = self.config.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    def test_missing_file_starts_from_an_empty_object(self):
        self.assertEqual(self.set_listen(), "CHANGED\n")
        self.assertEqual(self.read_config(), {"daemon": {"listen": LISTEN}})

    def test_check_reports_a_change_without_writing(self):
        self.assertEqual(self.set_listen(check=True), "CHANGED\n")
        self.assertFalse(self.config.exists())

    def test_changing_the_json_type_counts_as_a_change(self):
        self.write_config({"daemon": {"relay": {"enabled": 1}}})
        result = self.run_helper("daemon.relay.enabled=true")
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertIs(self.read_config()["daemon"]["relay"]["enabled"], True)

    def test_same_object_in_different_key_order_is_unchanged(self):
        self.write_config({
            "agents": {
                "providers": {
                    "codex": {"enabled": True, "command": ["/home/agent/.local/bin/codex"]},
                    "claude": {"command": ["/home/agent/.local/bin/claude"]},
                },
            },
        })
        reordered = {
            "claude": {"command": ["/home/agent/.local/bin/claude"]},
            "codex": {"command": ["/home/agent/.local/bin/codex"], "enabled": True},
        }
        result = self.run_helper(f"agents.providers={json.dumps(reordered)}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")

    def test_refuses_configs_that_are_not_an_object_without_touching_them(self):
        for text in ("[]", "{not json", '{"daemon": "127.0.0.1:6767"}'):
            with self.subTest(text=text):
                self.config.write_text(text)
                self.config.chmod(0o644)

                result = self.run_helper(listen_assignment())

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.config.read_text(), text)
                self.assertEqual(self.config.stat().st_mode & 0o777, 0o644)

    def test_refuses_an_assignment_that_is_not_json_without_echoing_it(self):
        result = self.run_helper(f"daemon.auth.password={PASSWORD_SENTINEL}")
        self.assertEqual(result.returncode, 2)
        self.assertIn("value for daemon.auth.password is not valid JSON", result.stderr)
        self.assertNotIn(PASSWORD_SENTINEL, result.stdout + result.stderr)
        self.assertFalse(self.config.exists())

    def test_never_prints_the_password_on_success_or_failure(self):
        self.write_config({"daemon": {"auth": {"password": PASSWORD_SENTINEL}}})
        self.set_listen()
        self.set_listen()
        result = self.run_helper("daemon.auth.password.inner=1")
        self.assertIn("daemon.auth.password is not a JSON object", result.stderr)
        self.assertNotIn(PASSWORD_SENTINEL, result.stdout + result.stderr)


class PaseoPinTest(unittest.TestCase):
    """The committed package.json and package-lock.json the role installs."""

    # Lockfile packages that declare an install script. None of them runs on a
    # node (D-105), so each must work without it; a bump that adds one fails
    # here until someone checks it and records why.
    REVIEWED_INSTALL_SCRIPTS = {
        # Its JS API runs the binary from the @esbuild/<platform> optional
        # package; the script only verifies or copies that binary.
        "esbuild",
        # Ships prebuilds for linux-x64, linux-arm64, and darwin-arm64; the
        # script only builds from source when no prebuild matches.
        "node-pty",
        # An optional accelerator for msgpackr, which falls back to pure JS
        # when the native build is missing.
        "msgpackr-extract",
    }

    def setUp(self):
        self.package = json.loads((PIN_DIR / "package.json").read_text())
        self.lockfile = json.loads((PIN_DIR / "package-lock.json").read_text())

    def pinned_version(self):
        """The version the role reads: the pin's dependency on the CLI."""
        return self.package["dependencies"][PASEO_PACKAGE]

    def test_pins_an_exact_version(self):
        self.assertEqual(self.pinned_version(), PINNED_VERSION)

    def test_lockfile_is_v3_and_matches_the_pin(self):
        root = self.lockfile["packages"][""]
        installed = self.lockfile["packages"][f"node_modules/{PASEO_PACKAGE}"]
        self.assertEqual(self.lockfile["lockfileVersion"], 3)
        self.assertEqual(root["dependencies"], {PASEO_PACKAGE: self.pinned_version()})
        self.assertEqual(installed["version"], self.pinned_version())

    def test_install_scripts_are_the_reviewed_list(self):
        with_scripts = {
            path.rpartition("node_modules/")[2]
            for path, package in self.lockfile["packages"].items()
            if package.get("hasInstallScript")
        }
        self.assertEqual(with_scripts, self.REVIEWED_INSTALL_SCRIPTS)


SYSTEMCTL = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$1" == --user && "$DBUS_SESSION_BUS_ADDRESS" == "unix:path=$XDG_RUNTIME_DIR/bus" ]]
    echo "$*" >>"$HOME/systemctl.log"
    case "$2" in
      daemon-reload) exit 0 ;;
      show)
        state=inactive
        if [[ -f "$HOME/service-active" ]]; then state=active; fi
        printf 'LoadState=loaded\\nActiveState=%s\\n' "$state"
        ;;
      is-enabled)
        if [[ -f "$HOME/service-enabled" ]]; then echo enabled; else echo disabled; exit 1; fi
        ;;
      enable) touch "$HOME/service-enabled" ;;
      start | restart) touch "$HOME/service-active" ;;
      *) exit 2 ;;
    esac
    """)

# Stands in for `nix build <flake>#keel-node --out-link <link>`. Writing a
# new $HOME/node-generation moves the out-link, like a Node bump.
STUB_NIX = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$2" == *#keel-node ]] || exit 2
    generation="$(cat "$HOME/node-generation" 2>/dev/null || echo 1)"
    store="$STUB_NIX_STORE/keel-node-$generation"
    mkdir -p "$store/bin"
    cp "$STUB_NODE_BIN/node" "$STUB_NODE_BIN/npm" "$store/bin/"
    ln -sfn "$store" "$4"
    """)

# npm ci installs the fake paseo below; the audit always passes.
STUB_NPM = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    echo "npm $*" >>"$HOME/npm.log"
    if [[ "$1" == ci ]]; then
      mkdir -p node_modules/@getpaseo/cli/bin
      cp "$STUB_NODE_BIN/paseo" node_modules/@getpaseo/cli/bin/paseo
    fi
    """)

# Passes the load check, and otherwise runs the script the launcher hands it.
STUB_NODE = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$1" != -e ]] || exit 0
    [[ "$1" != --disable-warning=DEP0040 ]] || shift
    exec bash "$@"
    """)

# `paseo ls` prints $HOME/paseo-agents.json, or fails when
# $HOME/paseo-ls-fails exists, like a daemon that doesn't answer.
FAKE_PASEO = textwrap.dedent("""\
    echo "paseo $*" >>"$HOME/paseo.log"
    if [[ "$1" == ls ]]; then
      if [[ -f "$HOME/paseo-ls-fails" ]]; then
        echo "connect ECONNREFUSED" >&2
        exit 1
      fi
      cat "$HOME/paseo-agents.json" 2>/dev/null || echo "[]"
    fi
    """)

# Prints whatever $HOME/tailscale-ip holds, like `tailscale ip -4` printing
# nothing when the node is logged out.
TAILSCALE = textwrap.dedent("""\
    #!/bin/bash
    [[ "$*" == "ip -4" ]] || exit 2
    cat "$HOME/tailscale-ip" 2>/dev/null
    """)


def write_exec(path, text):
    path.write_text(text)
    path.chmod(0o755)


def with_helpers_copied_to(tasks, destinations):
    """The tasks with the root-owned helper installs pointed at scratch
    destinations, keyed by task name."""
    rewritten = []
    for task in tasks:
        destination = destinations.get(task.get("name"))
        if destination:
            source = PASEO_CONFIG.parent / task["ansible.builtin.copy"]["src"]
            copy = {"src": str(source), "dest": str(destination), "mode": "0755"}
            task = dict(task, **{"ansible.builtin.copy": copy})
        if "block" in task:
            task = dict(task, block=with_helpers_copied_to(task["block"], destinations))
        rewritten.append(task)
    return rewritten


def write_pin(directory, version):
    """A copy of the committed pin moved to version, with its own lockfile
    hash. The stubbed npm never reads it."""
    directory.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        text = (PIN_DIR / name).read_text()
        (directory / name).write_text(text.replace(PINNED_VERSION, version))
    return directory


def write_refreshed_pin(directory):
    """A copy of the committed pin whose lockfile bytes differ, like a
    lockfile refresh without a version change. The stubbed npm never reads
    it; only its SHA-256 matters."""
    directory.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        (directory / name).write_text((PIN_DIR / name).read_text())
    lockfile = json.loads((PIN_DIR / "package-lock.json").read_text())
    (directory / "package-lock.json").write_text(json.dumps(lockfile, indent=4) + "\n")
    return directory


def lockfile_sha256(pin_dir):
    return hashlib.sha256((pin_dir / "package-lock.json").read_bytes()).hexdigest()


def expected_providers(home, claude=True, codex=True, agy=True, maple=True):
    disabled = {"enabled": False}
    return {
        "claude": {"command": [f"{home}/.local/bin/claude"]} if claude else disabled,
        "codex": (
            {"command": [f"{home}/.local/bin/codex"], "enabled": True}
            if codex else disabled
        ),
        "antigravity": {"enabled": True} if agy else disabled,
        "copilot": disabled,
        "opencode": disabled,
        "muse": disabled,
        "mistral-vibe": disabled,
        "pi": disabled,
        "omp": disabled,
        "maple": (
            {
                "extends": "acp",
                "label": "Maple Work",
                "command": [f"{home}/.local/bin/maple-agent", "acp"],
            }
            if maple else disabled
        ),
    }


@needs_ansible
class PaseoRoleTest(unittest.TestCase):
    """The role as the current user against a temporary home, with its
    helpers installed to a scratch directory instead of /usr/local/libexec."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        (self.home / ".local/state/keel/flake").mkdir(parents=True)
        (self.home / "tailscale-ip").write_text(f"{TAILSCALE_IP}\nfd7a:115c:a1e0::1\n")
        bin_dir = scratch / "bin"
        bin_dir.mkdir()
        write_exec(bin_dir / "systemctl", SYSTEMCTL)
        write_exec(bin_dir / "nix", STUB_NIX)
        write_exec(bin_dir / "tailscale", TAILSCALE)
        node_bin = scratch / "node-bin"
        node_bin.mkdir()
        write_exec(node_bin / "node", STUB_NODE)
        write_exec(node_bin / "npm", STUB_NPM)
        write_exec(node_bin / "paseo", FAKE_PASEO)
        store = scratch / "store"
        store.mkdir()
        self.runtime_dir = scratch / "run"
        self.runtime_dir.mkdir()
        self.helper = scratch / "libexec/keel-paseo-config"
        self.helper.parent.mkdir()
        self.install_helper = scratch / "libexec/keel-paseo-install"
        self.new_pin = write_pin(scratch / "new-pin", NEW_VERSION)
        self.refreshed_pin = write_refreshed_pin(scratch / "refreshed-pin")
        self.launcher = self.home / ".local/bin/paseo"
        self.versions = self.home / ".local/share/paseo/versions"
        self.unit = self.home / ".config/systemd/user/paseo.service"
        self.config = self.home / ".paseo/config.json"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "STUB_NIX_STORE": str(store),
            "STUB_NODE_BIN": str(node_bin),
        }

    def run_role(self, check_mode=False, architecture="x86_64", **overrides):
        play = role_play("paseo", drop_tasks=("Ensure /usr/local/libexec exists",))
        play["tasks"] = with_helpers_copied_to(play["tasks"], {
            "Install the keel-paseo-config helper": self.helper,
            "Install the keel-paseo-install helper": self.install_helper,
        })
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        paseo = next(role for role in site[0]["roles"] if role["role"] == "paseo")
        play["tasks"] = [{"block": play["tasks"], "when": paseo["when"]}]
        extra = {
            "ansible_facts": {"architecture": architecture},
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_nix_build_link": str(BUILD_LINK),
            "keel_paseo_config_helper": str(self.helper),
            "keel_paseo_install_helper": str(self.install_helper),
            "keel_paseo_pin_source": str(PIN_DIR),
            "keel_paseo_runtime_dir": str(self.runtime_dir),
        }
        return run_playbook([play], dict(extra, **overrides), check_mode, self.env)

    def run_role_ok(self, check_mode=False, architecture="x86_64", **overrides):
        result = self.run_role(check_mode, architecture=architecture, **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def systemctl_calls(self):
        return self.log_lines("systemctl.log")

    def npm_calls(self):
        return self.log_lines("npm.log")

    def log_lines(self, name):
        log = self.home / name
        return log.read_text().splitlines() if log.exists() else []

    def clear_logs(self):
        for name in ("systemctl.log", "npm.log", "paseo.log"):
            (self.home / name).unlink(missing_ok=True)

    def mark_installed(self, version, pin_dir=PIN_DIR):
        directory = self.versions / version
        (directory / "node_modules").mkdir(parents=True)
        (directory / MARKER).write_text(f"{lockfile_sha256(pin_dir)}\n")
        return directory

    def launcher_target(self, version):
        return f"{self.versions}/{version}/node_modules/@getpaseo/cli/bin/paseo"

    def assert_launcher_runs(self, version):
        self.assertIn(self.launcher_target(version), self.launcher.read_text())

    def install_pinned_and_start(self):
        """A node already running the pinned version, with fresh logs."""
        (self.runtime_dir / "bus").touch()
        self.run_role_ok()
        self.clear_logs()

    def set_agents(self, *statuses):
        agents = [{"id": f"agent-{index}", "status": status}
                  for index, status in enumerate(statuses)]
        (self.home / "paseo-agents.json").write_text(json.dumps(agents))

    def run_new_pin(self):
        return self.run_role_ok(keel_paseo_pin_source=str(self.new_pin))

    def run_refreshed_pin(self):
        return self.run_role_ok(keel_paseo_pin_source=str(self.refreshed_pin))

    def test_fresh_check_reports_the_listen_address_without_a_user_bus(self):
        result = self.run_role_ok(check_mode=True)
        self.assertIn("Report what a real run would set in ~/.paseo/config.json",
                      changed_tasks(result))
        self.assertIn(
            f"A real run sets daemon.listen to {LISTEN}, "
            "daemon.relay.enabled to false, and agents.providers for this node.",
            result.stdout,
        )
        self.assertFalse(self.helper.exists())
        self.assertFalse(self.config.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse((self.home / ".local/bin").exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_fresh_check_reports_the_install_without_touching_disk(self):
        result = self.run_role_ok(check_mode=True)

        self.assertIn("Report that a real run would install Paseo", changed_tasks(result))
        self.assertIn(f"A real run would install Paseo {PINNED_VERSION} with npm.",
                      result.stdout)
        self.assertFalse(self.install_helper.exists())
        self.assertFalse((self.home / ".local/share").exists())
        self.assertFalse((self.home / ".local/state/keel/paseo-pin").exists())
        self.assertFalse((self.home / ".local/state/keel/node").exists())
        self.assertEqual(self.npm_calls(), [])

    def test_check_tolerates_a_missing_tailscale_ip(self):
        (self.home / "tailscale-ip").unlink()
        result = self.run_role_ok(check_mode=True)
        self.assertIn("Report what a real run would set in ~/.paseo/config.json",
                      changed_tasks(result))
        self.assertIn(
            "A real run sets daemon.listen to the node's Tailscale IPv4:6767, "
            "daemon.relay.enabled to false, and agents.providers for this node.",
            result.stdout,
        )
        self.assertNotIn("skipping Paseo", result.stdout)

    def test_skips_cleanly_when_tailscale_has_no_ip(self):
        (self.home / "tailscale-ip").unlink()
        result = self.run_role_ok()
        self.assertEqual(changed_tasks(result), [])
        self.assertIn(
            "Tailscale has no IPv4 on localhost; skipping Paseo. "
            "`keel configure` configures Paseo after the node joins Tailscale.",
            result.stdout,
        )
        self.assertFalse(self.helper.exists())
        self.assertFalse(self.config.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse((self.home / ".local/state/keel/node").exists())
        self.assertFalse((self.home / ".local/share").exists())
        self.assertFalse((self.home / ".local/bin").exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_disabled_role_does_nothing(self):
        result = self.run_role_ok(keel_enable_paseo=False)
        self.assertTrue(all(task.get("skipped") for _, task in task_results(result)))
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.config.exists())

    def test_installs_configures_and_starts_the_service_idempotently(self):
        (self.runtime_dir / "bus").touch()

        changed = changed_tasks(self.run_role_ok())

        self.assertIn("Install Paseo with npm", changed)
        self.assertIn("Install the paseo launcher", changed)
        self.assertEqual(self.npm_calls(), ["npm ci --ignore-scripts", "npm audit signatures"])
        self.assertEqual((self.versions / PINNED_VERSION / MARKER).read_text(),
                         f"{lockfile_sha256(PIN_DIR)}\n")
        self.assertEqual(json.loads(self.config.read_text()), {
            "daemon": {"listen": LISTEN, "relay": {"enabled": False}},
            "agents": {"providers": expected_providers(self.home)},
        })
        self.assertEqual((self.home / ".paseo").stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.home / "service-enabled").exists())
        self.assertTrue((self.home / "service-active").exists())
        # A fresh install changes the unit, the launcher, and the install
        # itself; all three reasons must still bring the service up once.
        # systemd_service maps a restart of an inactive service to a start.
        service_starts = [call for call in self.systemctl_calls()
                          if call in ("--user start paseo.service",
                                      "--user restart paseo.service")]
        self.assertEqual(service_starts, ["--user start paseo.service"])

        settings = self.unit.read_text().splitlines()
        for setting in (
            "ExecStart=%h/.local/bin/paseo daemon run --home %h/.paseo",
            "ExecStop=%h/.local/bin/paseo daemon stop --home %h/.paseo",
            "WorkingDirectory=%h/projects",
            "Environment=NIX_REMOTE=daemon",
            "Environment=DISABLE_AUTOUPDATER=1",
            "UMask=0077",
            "Restart=on-failure",
            "RestartSec=10",
            "StartLimitIntervalSec=120",
            "StartLimitBurst=5",
            "TimeoutStopSec=120",
            "KillMode=control-group",
            "Delegate=yes",
            "WantedBy=default.target",
        ):
            self.assertIn(setting, settings)
        self.assertRegex(self.unit.read_text(), r"(?m)^Environment=PATH=%h/\.local/bin:")

        self.clear_logs()
        self.assertEqual(changed_tasks(self.run_role_ok()), [])
        self.assertEqual(changed_tasks(self.run_role_ok(check_mode=True)), [])
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assertEqual(self.npm_calls(), [])

    def test_launcher_runs_the_pinned_version_under_keel_node(self):
        (self.runtime_dir / "bus").touch()

        self.run_role_ok()

        node_bin = f"{self.home}/.local/state/keel/node/bin"
        self.assertFalse(self.launcher.is_symlink())
        self.assertEqual(self.launcher.stat().st_mode & 0o777, 0o755)
        lines = self.launcher.read_text().splitlines()
        self.assertIn(f'export PATH="{node_bin}:${{PATH}}"', lines)
        self.assertIn(f'exec "{node_bin}/node" --disable-warning=DEP0040 \\', lines)
        self.assertIn(f'\t"{self.launcher_target(PINNED_VERSION)}" "$@"', lines)

    def test_matching_marker_skips_the_install(self):
        (self.runtime_dir / "bus").touch()
        self.mark_installed(PINNED_VERSION)

        result = self.run_role_ok()

        install = dict(task_results(result))["Install Paseo with npm"]
        self.assertTrue(install.get("skipped"))
        self.assertEqual(self.npm_calls(), [])
        self.assertFalse((self.home / ".local/state/keel/paseo-pin").exists())

    def test_replaces_a_leftover_launcher_symlink(self):
        (self.runtime_dir / "bus").touch()
        old_binary = self.home / "old-out-link/bin/paseo"
        old_binary.parent.mkdir(parents=True)
        old_binary.write_text("old paseo\n")
        self.launcher.parent.mkdir(parents=True)
        self.launcher.symlink_to(old_binary)

        self.run_role_ok()

        self.assertFalse(self.launcher.is_symlink())
        self.assert_launcher_runs(PINNED_VERSION)
        self.assertEqual(old_binary.read_text(), "old paseo\n")

    def test_new_pin_while_agents_run_installs_without_switching(self):
        self.install_pinned_and_start()
        self.set_agents("running", "idle", "running")

        result = self.run_new_pin()

        changed = changed_tasks(result)
        self.assertIn("Install Paseo with npm", changed)
        self.assertNotIn("Install the paseo launcher", changed)
        self.assertTrue((self.versions / NEW_VERSION / MARKER).exists())
        self.assert_launcher_runs(PINNED_VERSION)
        self.assertIn("paseo ls -a -g --json", self.log_lines("paseo.log"))
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assertIn(
            f"Paseo {NEW_VERSION} is installed but not switched: "
            "2 agents are running on localhost. "
            "Rerun `keel configure` when no agents are running to switch.",
            result.stdout,
        )

    def test_rerun_after_agents_finish_switches_without_reinstalling(self):
        self.install_pinned_and_start()
        self.set_agents("running")
        self.run_new_pin()
        self.clear_logs()
        self.set_agents("idle")

        result = self.run_new_pin()

        self.assertIn("Install the paseo launcher", changed_tasks(result))
        self.assertEqual(self.npm_calls(), [])
        self.assert_launcher_runs(NEW_VERSION)
        self.assertIn("--user restart paseo.service", self.systemctl_calls())

    def test_new_pin_on_an_idle_node_switches_and_restarts(self):
        self.install_pinned_and_start()
        self.set_agents("idle", "archived")

        result = self.run_new_pin()

        self.assertIn("Install the paseo launcher", changed_tasks(result))
        self.assert_launcher_runs(NEW_VERSION)
        self.assertIn("--user restart paseo.service", self.systemctl_calls())
        self.assertNotIn(f"Paseo {NEW_VERSION} is installed but not switched:", result.stdout)

    def test_failing_listing_on_an_active_service_counts_as_busy(self):
        self.install_pinned_and_start()
        (self.home / "paseo-ls-fails").touch()

        result = self.run_new_pin()

        self.assert_launcher_runs(PINNED_VERSION)
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assertIn(
            f"Paseo {NEW_VERSION} is installed but not switched: "
            "`paseo ls` failed (connect ECONNREFUSED) on localhost.",
            result.stdout,
        )

    def test_unparseable_listing_on_an_active_service_counts_as_busy(self):
        self.install_pinned_and_start()
        (self.home / "paseo-agents.json").write_text("Paseo daemon starting...\n")

        result = self.run_new_pin()

        self.assert_launcher_runs(PINNED_VERSION)
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assertIn(
            f"Paseo {NEW_VERSION} is installed but not switched: "
            "could not parse `paseo ls` output on localhost.",
            result.stdout,
        )

    def test_inactive_service_switches_without_listing_agents(self):
        self.install_pinned_and_start()
        (self.home / "service-active").unlink()
        self.set_agents("running")

        self.run_new_pin()

        self.assert_launcher_runs(NEW_VERSION)
        self.assertEqual(self.log_lines("paseo.log"), [])

    def test_switch_prunes_only_marked_versions_but_the_pin_and_previous(self):
        self.install_pinned_and_start()
        older = self.mark_installed("0.21.0")
        unmarked = self.versions / "0.20.0"
        (unmarked / "node_modules").mkdir(parents=True)

        self.run_new_pin()

        self.assertFalse(older.exists())
        self.assertTrue(unmarked.is_dir())
        self.assertTrue((self.versions / PINNED_VERSION / MARKER).exists())
        self.assertTrue((self.versions / NEW_VERSION / MARKER).exists())

    def test_deferred_switch_prunes_nothing(self):
        self.install_pinned_and_start()
        older = self.mark_installed("0.21.0")
        self.set_agents("running")

        self.run_new_pin()

        self.assertTrue(older.is_dir())

    def test_node_change_restarts_an_idle_service(self):
        self.install_pinned_and_start()
        (self.home / "node-generation").write_text("2\n")

        result = self.run_role_ok()

        changed = changed_tasks(result)
        self.assertIn("Build Node.js for Paseo", changed)
        self.assertNotIn("Install the paseo launcher", changed)
        self.assertIn("--user restart paseo.service", self.systemctl_calls())

    def test_node_change_while_agents_run_defers_the_restart(self):
        self.install_pinned_and_start()
        (self.home / "node-generation").write_text("2\n")
        self.set_agents("running")

        result = self.run_role_ok()

        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assertIn(
            "Node.js for Paseo changed, but paseo.service was not restarted: "
            "1 agent is running on localhost. "
            "Restart paseo.service when no agents are running.",
            result.stdout,
        )

    def test_lockfile_refresh_on_an_idle_node_reinstalls_and_restarts(self):
        self.install_pinned_and_start()

        result = self.run_refreshed_pin()

        changed = changed_tasks(result)
        self.assertIn("Install Paseo with npm", changed)
        self.assertNotIn("Install the paseo launcher", changed)
        self.assertEqual(self.npm_calls(), ["npm ci --ignore-scripts", "npm audit signatures"])
        self.assertIn("paseo ls -a -g --json", self.log_lines("paseo.log"))
        self.assertEqual(self.systemctl_calls().count("--user restart paseo.service"), 1)
        self.assertEqual((self.versions / PINNED_VERSION / MARKER).read_text(),
                         f"{lockfile_sha256(self.refreshed_pin)}\n")
        self.assert_launcher_runs(PINNED_VERSION)
        self.assertNotIn("Paseo's pinned lockfile changed", result.stdout)

    def test_lockfile_refresh_while_agents_run_defers_the_restart(self):
        self.install_pinned_and_start()
        self.set_agents("running", "idle", "running")

        result = self.run_refreshed_pin()

        self.assertIn("Install Paseo with npm", changed_tasks(result))
        self.assertEqual((self.versions / PINNED_VERSION / MARKER).read_text(),
                         f"{lockfile_sha256(self.refreshed_pin)}\n")
        self.assertIn("paseo ls -a -g --json", self.log_lines("paseo.log"))
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())
        self.assert_launcher_runs(PINNED_VERSION)
        self.assertIn(
            "Paseo's pinned lockfile changed, but paseo.service was not restarted: "
            "2 agents are running on localhost. "
            "Restart paseo.service when no agents are running.",
            result.stdout,
        )

    def test_a_new_tailscale_ip_rewrites_listen_and_restarts(self):
        (self.runtime_dir / "bus").touch()
        self.run_role_ok()
        self.config.write_text(json.dumps({
            "daemon": {"listen": LISTEN, "auth": {"password": PASSWORD_SENTINEL}},
        }))
        (self.home / "tailscale-ip").write_text("100.70.9.9\n")
        log = self.home / "systemctl.log"
        log.unlink()

        result = self.run_role_ok()

        self.assertIn("Set Keel's keys in ~/.paseo/config.json", changed_tasks(result))
        self.assertEqual(json.loads(self.config.read_text())["daemon"], {
            "listen": "100.70.9.9:6767",
            "auth": {"password": PASSWORD_SENTINEL},
            "relay": {"enabled": False},
        })
        self.assertIn("--user restart paseo.service", self.systemctl_calls())
        self.assertNotIn(PASSWORD_SENTINEL, result.stdout + result.stderr)

    def test_disabled_agents_become_disabled_entries_without_command(self):
        (self.runtime_dir / "bus").touch()

        self.run_role_ok(keel_enable_codex=False, keel_enable_maple=False)

        providers = json.loads(self.config.read_text())["agents"]["providers"]
        self.assertEqual(providers, expected_providers(self.home, codex=False, maple=False))
        self.assertEqual(providers["codex"], {"enabled": False})
        self.assertEqual(providers["maple"], {"enabled": False})
        self.assertNotIn("command", providers["maple"])

    def test_aarch64_disables_maple_without_command(self):
        (self.runtime_dir / "bus").touch()

        self.run_role_ok(architecture="aarch64", keel_enable_maple=True)

        providers = json.loads(self.config.read_text())["agents"]["providers"]
        self.assertEqual(providers, expected_providers(self.home, maple=False))
        self.assertEqual(providers["maple"], {"enabled": False})
        self.assertNotIn("command", providers["maple"])

    def test_replaces_provider_map_and_preserves_password_and_other_keys(self):
        (self.runtime_dir / "bus").touch()
        self.run_role_ok()
        self.config.write_text(json.dumps({
            "version": 3,
            "daemon": {
                "listen": LISTEN,
                "auth": {"password": PASSWORD_SENTINEL},
                "relay": {"enabled": False},
            },
            "agents": {
                "defaultProvider": "claude",
                "providers": {
                    **expected_providers(self.home),
                    "hand_added": {"enabled": True, "command": ["/usr/local/bin/custom"]},
                },
            },
        }))
        (self.home / "systemctl.log").unlink()

        result = self.run_role_ok()

        self.assertIn("Set Keel's keys in ~/.paseo/config.json", changed_tasks(result))
        self.assertEqual(json.loads(self.config.read_text()), {
            "version": 3,
            "daemon": {
                "listen": LISTEN,
                "auth": {"password": PASSWORD_SENTINEL},
                "relay": {"enabled": False},
            },
            "agents": {
                "defaultProvider": "claude",
                "providers": expected_providers(self.home),
            },
        })
        self.assertIn("--user restart paseo.service", self.systemctl_calls())
        self.assertNotIn(PASSWORD_SENTINEL, result.stdout + result.stderr)

    def test_toggling_paseo_relay_updates_config_and_restarts_idempotently(self):
        (self.runtime_dir / "bus").touch()
        self.run_role_ok()
        self.assertIs(json.loads(self.config.read_text())["daemon"]["relay"]["enabled"], False)

        (self.home / "systemctl.log").unlink()
        enable_result = self.run_role_ok(keel_enable_paseo_relay=True)
        self.assertIn("Set Keel's keys in ~/.paseo/config.json", changed_tasks(enable_result))
        self.assertIs(json.loads(self.config.read_text())["daemon"]["relay"]["enabled"], True)
        self.assertIn("--user restart paseo.service", self.systemctl_calls())

        (self.home / "systemctl.log").unlink()
        self.assertEqual(changed_tasks(self.run_role_ok(keel_enable_paseo_relay=True)), [])
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())

        (self.home / "systemctl.log").unlink()
        disable_result = self.run_role_ok(keel_enable_paseo_relay=False)
        self.assertIn("Set Keel's keys in ~/.paseo/config.json", changed_tasks(disable_result))
        self.assertIs(json.loads(self.config.read_text())["daemon"]["relay"]["enabled"], False)
        self.assertIn("--user restart paseo.service", self.systemctl_calls())


if __name__ == "__main__":
    unittest.main()
