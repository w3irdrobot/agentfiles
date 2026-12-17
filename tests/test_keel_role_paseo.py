"""keel-paseo-config against fixture configs, and the paseo role through the
pinned ansible-playbook with Nix, Tailscale, and systemctl stubbed."""

import getpass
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

STUB_NIX = textwrap.dedent("""\
    #!/bin/bash
    # Stands in for `nix build <flake>#keel-paseo --out-link <link>`.
    set -euo pipefail
    store="$STUB_NIX_STORE/keel-paseo"
    mkdir -p "$store/bin"
    printf '#!/bin/sh\\necho paseo\\n' >"$store/bin/paseo"
    chmod 0755 "$store/bin/paseo"
    ln -sfn "$store" "$4"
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


def with_helper_copied_to(tasks, destination):
    """The tasks with the root-owned helper install pointed at destination."""
    rewritten = []
    for task in tasks:
        if task.get("name") == "Install the keel-paseo-config helper":
            copy = {"src": str(PASEO_CONFIG), "dest": str(destination), "mode": "0755"}
            task = dict(task, **{"ansible.builtin.copy": copy})
        if "block" in task:
            task = dict(task, block=with_helper_copied_to(task["block"], destination))
        rewritten.append(task)
    return rewritten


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
    helper installed to a scratch directory instead of /usr/local/libexec."""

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
        store = scratch / "store"
        store.mkdir()
        self.runtime_dir = scratch / "run"
        self.runtime_dir.mkdir()
        self.helper = scratch / "libexec/keel-paseo-config"
        self.helper.parent.mkdir()
        self.unit = self.home / ".config/systemd/user/paseo.service"
        self.config = self.home / ".paseo/config.json"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "STUB_NIX_STORE": str(store),
        }

    def run_role(self, check_mode=False, architecture="x86_64", **overrides):
        play = role_play("paseo", drop_tasks=("Ensure /usr/local/libexec exists",))
        play["tasks"] = with_helper_copied_to(play["tasks"], self.helper)
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        paseo = next(role for role in site[0]["roles"] if role["role"] == "paseo")
        play["tasks"] = [{"block": play["tasks"], "when": paseo["when"]}]
        extra = {
            "ansible_facts": {"architecture": architecture},
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_nix_build_link": str(BUILD_LINK),
            "keel_paseo_config_helper": str(self.helper),
            "keel_paseo_runtime_dir": str(self.runtime_dir),
        }
        return run_playbook([play], dict(extra, **overrides), check_mode, self.env)

    def run_role_ok(self, check_mode=False, architecture="x86_64", **overrides):
        result = self.run_role(check_mode, architecture=architecture, **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def systemctl_calls(self):
        log = self.home / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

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
        self.assertFalse((self.home / ".local/state/keel/paseo").exists())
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

        self.assertIn("Build paseo", changed)
        self.assertEqual(os.readlink(self.home / ".local/bin/paseo"),
                         f"{self.home}/.local/state/keel/paseo/bin/paseo")
        self.assertEqual(json.loads(self.config.read_text()), {
            "daemon": {"listen": LISTEN, "relay": {"enabled": False}},
            "agents": {"providers": expected_providers(self.home)},
        })
        self.assertEqual((self.home / ".paseo").stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.home / "service-enabled").exists())
        self.assertTrue((self.home / "service-active").exists())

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

        (self.home / "systemctl.log").unlink()
        self.assertEqual(changed_tasks(self.run_role_ok()), [])
        self.assertEqual(changed_tasks(self.run_role_ok(check_mode=True)), [])
        self.assertNotIn("--user restart paseo.service", self.systemctl_calls())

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
