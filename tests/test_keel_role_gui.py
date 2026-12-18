"""The gui role through the pinned ansible-playbook with dnf dropped and
systemctl stubbed, plus keel-gui-env on its own."""

import getpass
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
    ROLES_DIR,
    changed_tasks,
    load_role_yaml,
    needs_ansible,
    role_play,
    run_playbook,
    task_results,
)

KEEL_GUI_ENV = ROLES_DIR / "gui/files/keel-gui-env"
UNITS = ("keel-gui-display.service", "keel-gui-session.service")

# Records every call and keeps each unit's enabled and active state in a file
# named after the unit, so the role's own systemd_service calls can read it.
SYSTEMCTL = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$1" == --user && "$DBUS_SESSION_BUS_ADDRESS" == "unix:path=$XDG_RUNTIME_DIR/bus" ]]
    echo "$*" >>"$HOME/systemctl.log"
    unit="${3:-}"
    case "$2" in
      daemon-reload) exit 0 ;;
      show)
        state=inactive
        if [[ -f "$HOME/$unit.active" ]]; then state=active; fi
        printf 'LoadState=loaded\\nActiveState=%s\\n' "$state"
        ;;
      is-enabled)
        if [[ -f "$HOME/$unit.enabled" ]]; then echo enabled; else echo disabled; exit 1; fi
        ;;
      enable) touch "$HOME/$unit.enabled" ;;
      start | restart) touch "$HOME/$unit.active" ;;
      *) exit 2 ;;
    esac
    """)


def with_role_files(tasks, role):
    """The tasks with copy sources made absolute, since they no longer run
    from inside the role."""
    resolved = []
    for task in tasks:
        copy = task.get("ansible.builtin.copy")
        if copy:
            source = str(ROLES_DIR / role / "files" / copy["src"])
            task = dict(task, **{"ansible.builtin.copy": dict(copy, src=source)})
        if "block" in task:
            task = dict(task, block=with_role_files(task["block"], role))
        resolved.append(task)
    return resolved


def unit_settings(path):
    return path.read_text().splitlines()


@needs_ansible
class GuiRoleTest(unittest.TestCase):
    """The gui role as the current user against a temporary home."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        self.home.mkdir()
        bin_dir = scratch / "bin"
        bin_dir.mkdir()
        systemctl = bin_dir / "systemctl"
        systemctl.write_text(SYSTEMCTL)
        systemctl.chmod(0o755)
        self.runtime_dir = scratch / "run"
        self.runtime_dir.mkdir()
        self.unit_dir = self.home / ".config/systemd/user"
        self.display_unit = self.unit_dir / "keel-gui-display.service"
        self.session_unit = self.unit_dir / "keel-gui-session.service"
        self.env_helper = self.home / ".local/bin/keel-gui-env"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        }

    def run_role(self, check_mode=False, **overrides):
        # dnf needs root and Fedora; the real-node run covers it.
        play = role_play("gui", drop_tasks=("Install the desktop packages",))
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        gui = next(role for role in site[0]["roles"] if role["role"] == "gui")
        tasks = with_role_files(play["tasks"], "gui")
        play["tasks"] = [{"block": tasks, "when": gui["when"]}]
        extra = {
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_gui_runtime_dir": str(self.runtime_dir),
        }
        result = run_playbook([play], dict(extra, **overrides), check_mode, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def systemctl_calls(self):
        log = self.home / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_disabled_by_default_skips_everything(self):
        result = self.run_role()

        self.assertTrue(all(outcome.get("skipped") for _, outcome in task_results(result)))
        self.assertFalse(self.unit_dir.exists())
        self.assertFalse(self.env_helper.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_check_reports_pending_units_without_writing_or_starting_anything(self):
        (self.runtime_dir / "bus").touch()

        changed = changed_tasks(self.run_role(check_mode=True, keel_enable_gui=True))

        self.assertIn("Install keel-gui-display.service", changed)
        self.assertIn("Install keel-gui-session.service", changed)
        self.assertIn("Install keel-gui-env", changed)
        self.assertFalse(self.unit_dir.exists())
        self.assertFalse(self.env_helper.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_installs_units_and_helper_starts_both_services_and_reruns_with_zero_changes(self):
        (self.runtime_dir / "bus").touch()

        self.run_role(keel_enable_gui=True)

        self.assertEqual(self.env_helper.read_bytes(), KEEL_GUI_ENV.read_bytes())
        self.assertEqual(self.env_helper.stat().st_mode & 0o777, 0o755)
        for unit in UNITS:
            with self.subTest(unit):
                self.assertTrue((self.home / f"{unit}.enabled").exists())
                self.assertTrue((self.home / f"{unit}.active").exists())

        (self.home / "systemctl.log").unlink()
        self.assertEqual(changed_tasks(self.run_role(keel_enable_gui=True)), [])
        self.assertEqual(
            changed_tasks(self.run_role(check_mode=True, keel_enable_gui=True)),
            [],
        )
        restarts = [call for call in self.systemctl_calls() if " restart " in call]
        self.assertEqual(restarts, [])

    def test_display_unit_runs_xvnc_on_loopback_without_a_vnc_password(self):
        (self.runtime_dir / "bus").touch()

        self.run_role(keel_enable_gui=True)

        exec_start = next(
            line for line in unit_settings(self.display_unit)
            if line.startswith("ExecStart=")
        )
        argv = shlex.split(exec_start.removeprefix("ExecStart="))
        self.assertEqual(argv[:2], ["/usr/bin/Xvnc", ":1"])
        self.assertIn("-localhost", argv)
        self.assertEqual(argv[argv.index("-interface") + 1], "127.0.0.1")
        self.assertIn("-UseIPv6=0", argv)
        self.assertEqual(argv[argv.index("-rfbport") + 1], "5901")
        self.assertEqual(argv[argv.index("-geometry") + 1], "1920x1080")
        self.assertEqual(argv[argv.index("-depth") + 1], "24")
        self.assertEqual(argv[argv.index("-SecurityTypes") + 1], "None")
        self.assertIn("WantedBy=default.target", unit_settings(self.display_unit))

    def test_session_unit_runs_xfce_on_the_display_and_the_user_bus(self):
        (self.runtime_dir / "bus").touch()

        self.run_role(keel_enable_gui=True)

        settings = unit_settings(self.session_unit)
        for setting in (
            "Requires=keel-gui-display.service",
            "After=keel-gui-display.service",
            "PartOf=keel-gui-display.service",
            "Environment=DISPLAY=:1",
            "Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus",
            "ExecStart=/usr/bin/xfce4-session",
            "WantedBy=default.target",
        ):
            self.assertIn(setting, settings)

    def test_changing_the_display_unit_restarts_the_display(self):
        (self.runtime_dir / "bus").touch()
        self.run_role(keel_enable_gui=True)
        (self.home / "systemctl.log").unlink()

        self.run_role(keel_enable_gui=True, keel_gui_geometry="1280x720")

        calls = self.systemctl_calls()
        self.assertIn("--user daemon-reload", calls)
        self.assertIn("--user restart keel-gui-display.service", calls)
        self.assertNotIn("--user restart keel-gui-session.service", calls)


class GuiRoleShapeTest(unittest.TestCase):
    """What the role installs and what it leaves alone."""

    def test_defaults_keep_the_desktop_disabled(self):
        defaults = load_role_yaml("gui", "defaults/main.yaml")
        self.assertIs(defaults["keel_enable_gui"], False)

    def test_packages_come_from_dnf_only(self):
        tasks = load_role_yaml("gui", "tasks/main.yaml")[0]["block"]
        install = next(task for task in tasks if task["name"] == "Install the desktop packages")
        self.assertEqual(install["ansible.builtin.dnf"]["name"], "{{ keel_gui_packages }}")

    def test_role_opens_no_firewall_port(self):
        role_text = "".join(
            path.read_text() for path in (ROLES_DIR / "gui").rglob("*") if path.is_file()
        )
        for marker in ("firewall", "iptables", "nftables"):
            self.assertNotIn(marker, role_text)


class KeelGuiEnvTest(unittest.TestCase):
    """keel-gui-env's exports, evaluated the way agents use them."""

    def environment_after_eval(self, **inherited):
        script = 'eval "$("$1")" && env'
        result = subprocess.run(
            ["bash", "-c", script, "bash", str(KEEL_GUI_ENV)],
            env={"PATH": "/usr/bin:/bin", **inherited},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    def test_points_at_display_one_and_the_users_session_bus(self):
        runtime_dir = f"/run/user/{os.getuid()}"

        env = self.environment_after_eval()

        self.assertEqual(env["DISPLAY"], ":1")
        self.assertEqual(env["XDG_RUNTIME_DIR"], runtime_dir)
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], f"unix:path={runtime_dir}/bus")
        self.assertEqual(env["XDG_SESSION_TYPE"], "x11")

    def test_turns_accessibility_on_and_wayland_off(self):
        env = self.environment_after_eval(NO_AT_BRIDGE="1", WAYLAND_DISPLAY="wayland-0")

        self.assertEqual(env["QT_LINUX_ACCESSIBILITY_ALWAYS_ON"], "1")
        self.assertNotIn("NO_AT_BRIDGE", env)
        self.assertNotIn("WAYLAND_DISPLAY", env)


if __name__ == "__main__":
    unittest.main()
