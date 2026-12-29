"""Tests for the keyring Ansible role and keel-keyring-unlock helper."""

import getpass
import os
from pathlib import Path
import pty
import select
import socket
import struct
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest

from tests.test_keel_role_agents import (
    BLOCK_SECTIONS,
    ROLES_DIR,
    changed_tasks,
    load_role_yaml,
    needs_ansible,
    run_playbook,
    without_become,
    without_tasks,
)


def with_role_files(tasks, role):
    """Make ansible.builtin.copy src paths absolute when running outside the role."""
    resolved = []
    for task in tasks:
        copy = task.get("ansible.builtin.copy")
        if copy and "src" in copy:
            source = str(ROLES_DIR / role / "files" / copy["src"])
            task = dict(task, **{"ansible.builtin.copy": dict(copy, src=source)})
        for section in BLOCK_SECTIONS:
            if section in task:
                task = dict(task, **{section: with_role_files(task[section], role)})
        resolved.append(task)
    return resolved

UNLOCK_HELPER = ROLES_DIR / "keyring/files/keel-keyring-unlock"
DBUS_SERVICE_FILE = ROLES_DIR / "keyring/files/org.freedesktop.secrets.service"


class KeyringStaticTest(unittest.TestCase):
    def test_vars_install_fedora_keyring_packages(self):
        role_vars = load_role_yaml("keyring", "vars/main.yaml")
        self.assertEqual(
            role_vars["keel_keyring_packages"],
            ["gnome-keyring", "libsecret"],
        )

    def test_dbus_override_routes_secret_service_to_systemd(self):
        lines = DBUS_SERVICE_FILE.read_text().splitlines()
        self.assertIn("Name=org.freedesktop.secrets", lines)
        self.assertIn("SystemdService=gnome-keyring-daemon.service", lines)


SYSTEMCTL = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$1" == --user && "$DBUS_SESSION_BUS_ADDRESS" == "unix:path=$XDG_RUNTIME_DIR/bus" ]]
    echo "$*" >>"$HOME/systemctl.log"
    case "$2" in
      daemon-reload) exit 0 ;;
      show)
        unit="$3"
        state=inactive
        if [[ -f "$HOME/active-$unit" ]]; then state=active; fi
        printf 'LoadState=loaded\\nActiveState=%s\\n' "$state"
        ;;
      is-enabled)
        unit="$3"
        if [[ -f "$HOME/enabled-$unit" ]]; then echo enabled; else echo disabled; exit 1; fi
        ;;
      enable) touch "$HOME/enabled-$3" ;;
      start) touch "$HOME/active-$3" ;;
      restart)
        echo "unexpected restart of $3" >&2
        exit 99
        ;;
      *) exit 2 ;;
    esac
    """)


@needs_ansible
class KeyringRoleTest(unittest.TestCase):
    """The keyring role as the current user against a temporary home."""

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
        self.unit_source = scratch / "gnome-keyring-daemon.service"
        self.unit_source.write_text("[Unit]\nDescription=stub\n")
        self.dbus_file = (
            self.home / ".local/share/dbus-1/services/org.freedesktop.secrets.service"
        )
        self.helper = self.home / ".local/bin/keel-keyring-unlock"
        self.wants_link = (
            self.home
            / ".config/systemd/user/default.target.wants/gnome-keyring-daemon.service"
        )
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        }

    def run_role(self, check_mode=False, **overrides):
        tasks = without_become(load_role_yaml("keyring", "tasks/main.yaml"))
        tasks = with_role_files(tasks, "keyring")
        tasks = without_tasks(tasks, ("Install GNOME Keyring and libsecret",))
        play = {
            "hosts": "localhost",
            "gather_facts": False,
            "vars_files": [str(ROLES_DIR / "keyring/vars/main.yaml")],
            "tasks": tasks,
        }
        extra = {
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_keyring_runtime_dir": str(self.runtime_dir),
            "keel_keyring_unit_source": str(self.unit_source),
        }
        return run_playbook([play], dict(extra, **overrides), check_mode, self.env)

    def run_role_ok(self, check_mode=False, **overrides):
        result = self.run_role(check_mode, **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def systemctl_calls(self):
        log = self.home / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_fresh_check_creates_nothing_and_skips_systemctl(self):
        self.unit_source.unlink()
        changed = changed_tasks(self.run_role_ok(check_mode=True))

        self.assertIn("Route org.freedesktop.secrets D-Bus activation to systemd", changed)
        self.assertIn("Install keel-keyring-unlock", changed)
        self.assertIn("Wire gnome-keyring-daemon.service into default.target", changed)
        self.assertFalse(self.dbus_file.exists())
        self.assertFalse(self.helper.exists())
        self.assertFalse(self.wants_link.is_symlink())
        self.assertEqual(self.systemctl_calls(), [])

    def test_installs_config_enables_units_and_reruns_without_changes_or_restart(self):
        (self.runtime_dir / "bus").touch()

        changed = changed_tasks(self.run_role_ok())

        self.assertIn("Route org.freedesktop.secrets D-Bus activation to systemd", changed)
        self.assertIn("Install keel-keyring-unlock", changed)
        self.assertIn("Wire gnome-keyring-daemon.service into default.target", changed)
        self.assertEqual(self.dbus_file.read_bytes(), DBUS_SERVICE_FILE.read_bytes())
        self.assertEqual(self.dbus_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.helper.read_bytes(), UNLOCK_HELPER.read_bytes())
        self.assertEqual(self.helper.stat().st_mode & 0o777, 0o755)
        self.assertTrue(self.wants_link.is_symlink())
        self.assertEqual(os.readlink(self.wants_link), str(self.unit_source))
        self.assertTrue((self.home / "enabled-gnome-keyring-daemon.socket").exists())
        self.assertTrue((self.home / "active-gnome-keyring-daemon.socket").exists())
        self.assertTrue((self.home / "enabled-gnome-keyring-daemon.service").exists())
        self.assertTrue((self.home / "active-gnome-keyring-daemon.service").exists())
        self.assertIn("--user daemon-reload", self.systemctl_calls())

        # Reruns must report zero changes and never restart the running daemon.
        (self.home / "systemctl.log").unlink()
        self.assertEqual(changed_tasks(self.run_role_ok()), [])
        self.assertEqual(changed_tasks(self.run_role_ok(check_mode=True)), [])
        for call in self.systemctl_calls():
            self.assertNotIn("restart", call)


class KeyringUnlockHelperTest(unittest.TestCase):
    """keel-keyring-unlock against a stubbed systemd bus and control socket."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.bin_dir = self.scratch / "bin"
        self.bin_dir.mkdir()
        self.runtime = self.scratch / "run"
        self.runtime.mkdir(mode=0o700)
        self.bus_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.bus_server.bind(str(self.runtime / "bus"))
        self.bus_server.listen(1)
        self.addCleanup(self.bus_server.close)
        (self.runtime / "keyring").mkdir(mode=0o700)
        self.log = self.scratch / "systemctl.log"
        self.write_systemctl(active=True, main_pid=os.getpid())

    def write_systemctl(self, *, active=True, main_pid=0):
        script = self.bin_dir / "systemctl"
        active_rc = 0 if active else 3
        script.write_text(textwrap.dedent(f"""\
            #!/bin/bash
            set -euo pipefail
            [[ "$1" == --user && "$DBUS_SESSION_BUS_ADDRESS" == "unix:path=$XDG_RUNTIME_DIR/bus" ]]
            echo "$*" >>"{self.log}"
            case "$2" in
              is-active) exit {active_rc} ;;
              start) exit 0 ;;
              show) echo {main_pid} ;;
              *) exit 2 ;;
            esac
            """))
        script.chmod(0o755)

    def env(self):
        return {
            "HOME": str(self.scratch),
            "PATH": f"{self.bin_dir}:/usr/bin:/bin",
            "XDG_RUNTIME_DIR": str(self.runtime),
        }

    def run_helper(self, *args):
        return subprocess.run(
            [str(UNLOCK_HELPER), *args],
            env=self.env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    def run_helper_pty(self, password_line):
        master, slave = pty.openpty()
        process = subprocess.Popen(
            [str(UNLOCK_HELPER)],
            env=self.env(),
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            start_new_session=True,
        )
        os.close(slave)
        output = b""
        sent = False
        deadline = time.monotonic() + 15
        try:
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
                    if not sent and b"Keyring password:" in output:
                        os.write(master, password_line)
                        sent = True
                elif process.poll() is not None:
                    break
        finally:
            os.close(master)
        returncode = process.wait(timeout=5)
        return returncode, output.decode(errors="replace")

    def start_control_server(self, reply_code=0):
        received = {}
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.runtime / "keyring/control"))
        server.listen(1)
        server.settimeout(10)
        self.addCleanup(server.close)

        def serve():
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                cred = conn.recv(1)
                received["cred"] = cred
                header = conn.recv(12)
                if len(header) == 12:
                    total_len, op, pw_len = struct.unpack("!III", header)
                    pw = conn.recv(pw_len)
                    received["packet"] = (total_len, op, pw_len, pw)
                    conn.sendall(struct.pack("!II", 8, reply_code))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        return received, thread

    def test_help_and_invalid_arguments(self):
        ok = self.run_helper("--help")
        self.assertEqual(ok.returncode, 0)
        self.assertIn("Usage: keel-keyring-unlock", ok.stdout)

        bad = self.run_helper("--bogus")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("Usage: keel-keyring-unlock", bad.stderr)

    def test_status_reports_active_and_inactive_without_starting(self):
        ok = self.run_helper("--status")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("Keyring: service active", ok.stdout)
        self.assertEqual(
            self.log.read_text().splitlines(),
            ["--user is-active --quiet gnome-keyring-daemon.service"],
        )

        self.write_systemctl(active=False)
        inactive = self.run_helper("--status")
        self.assertEqual(inactive.returncode, 1)
        self.assertIn("Keyring: service inactive", inactive.stdout)

    def test_unlock_refuses_non_tty_stdin(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 1)
        self.assertIn("interactive terminal", result.stderr)

    def test_unlock_sends_pam_control_packet_and_accepts_ok(self):
        received, thread = self.start_control_server(reply_code=0)

        code, output = self.run_helper_pty(b"s3cret-pass\n")
        thread.join(timeout=5)

        self.assertEqual(code, 0, output)
        self.assertIn("Keyring: unlocked", output)
        self.assertEqual(received["cred"], b"\0")
        self.assertEqual(
            received["packet"],
            (12 + len(b"s3cret-pass"), 1, len(b"s3cret-pass"), b"s3cret-pass"),
        )
        self.assertIn(
            "--user start gnome-keyring-daemon.service",
            self.log.read_text().splitlines(),
        )

    def test_unlock_reports_wrong_password(self):
        _, thread = self.start_control_server(reply_code=1)

        code, output = self.run_helper_pty(b"wrong-pass\n")
        thread.join(timeout=5)

        self.assertEqual(code, 1, output)
        self.assertIn("GNOME Keyring rejected that password", output)

    def test_unlock_rejects_empty_password(self):
        received, thread = self.start_control_server(reply_code=0)

        code, output = self.run_helper_pty(b"\n")
        thread.join(timeout=5)

        self.assertEqual(code, 1, output)
        self.assertIn("Refusing an empty keyring password", output)
        self.assertNotIn("packet", received)

    def test_unlock_rejects_mismatched_peer_pid(self):
        # MainPID does not match our test server's PID (and our process is not
        # named systemd), so SO_PEERCRED must refuse the socket before prompting.
        self.write_systemctl(active=True, main_pid=999999)
        _, thread = self.start_control_server(reply_code=0)

        code, output = self.run_helper_pty(b"unused\n")
        thread.join(timeout=5)

        self.assertEqual(code, 1, output)
        self.assertIn("does not belong to the systemd-managed keyring", output)


if __name__ == "__main__":
    unittest.main()
