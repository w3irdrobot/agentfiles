"""The gui role through the pinned ansible-playbook with dnf dropped and
systemctl stubbed, keel-gui-env on its own, and keel-install-cua against
fixture archives."""

import getpass
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
    BLOCK_SECTIONS,
    ROLES_DIR,
    SHA256_HEX_LENGTH,
    changed_tasks,
    hardlink_member,
    load_role_yaml,
    make_archive,
    needs_ansible,
    regular_member,
    role_play,
    run_playbook,
    sha256,
    symlink_member,
    task_results,
)

KEEL_GUI_ENV = ROLES_DIR / "gui/files/keel-gui-env"
INSTALL_CUA = ROLES_DIR / "gui/files/keel-install-cua"
POLKIT_AUTOSTART = ROLES_DIR / "gui/files/xfce-polkit.desktop"
UNITS = (
    "keel-gui-display.service",
    "keel-gui-session.service",
    "keel-gui-cua.service",
)
CUA_VERSION = "0.76.7"


def dir_member(name):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    return info, None


# Enough of the real CLI for the role's telemetry tasks: `telemetry status
# --json` reports the persisted config, `telemetry disable` writes it.
CUA_BINARY = textwrap.dedent("""\
    #!/bin/sh
    config="$HOME/.cua-driver/config.json"
    case "$*" in
      'telemetry status --json')
        if [ -f "$config" ] && grep -q '"telemetry_enabled": *false' "$config"; then
          echo '{"enabled":false,"source":"persisted"}'
        else
          echo '{"enabled":true,"source":"default"}'
        fi
        ;;
      'telemetry disable')
        mkdir -p "$(dirname "$config")"
        printf '{"telemetry_enabled":false}\\n' > "$config"
        echo "Telemetry disabled."
        ;;
      *) echo "cua-driver fixture: $*" >&2; exit 1 ;;
    esac
    """)

UPGRADED_CUA_BINARY = CUA_BINARY.replace("cua-driver fixture", "upgraded fixture")

# The release archive wraps the binary in a versioned directory and ships
# files Keel does not install.
CUA_ARCHIVE = make_archive([
    regular_member(f"cua-driver-rs-{CUA_VERSION}-linux-x86_64/cua-driver", CUA_BINARY.encode()),
    regular_member(f"cua-driver-rs-{CUA_VERSION}-linux-x86_64/LICENSE", b"fixture"),
])
UPGRADED_CUA_ARCHIVE = make_archive([
    regular_member(f"cua-driver-rs-{CUA_VERSION}-linux-x86_64/cua-driver",
                   UPGRADED_CUA_BINARY.encode()),
    regular_member(f"cua-driver-rs-{CUA_VERSION}-linux-x86_64/LICENSE", b"fixture"),
])


def cua_release(archive_path, archive_bytes=CUA_ARCHIVE, binary_bytes=None):
    """A keel_cua_releases entry pinning archive_path's real digests."""
    binary_bytes = CUA_BINARY.encode() if binary_bytes is None else binary_bytes
    return {
        "url": archive_path.as_uri(),
        "sha256": sha256(archive_bytes),
        "binary_sha256": sha256(binary_bytes),
    }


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
        if copy and "src" in copy:
            source = str(ROLES_DIR / role / "files" / copy["src"])
            task = dict(task, **{"ansible.builtin.copy": dict(copy, src=source)})
        for section in BLOCK_SECTIONS:
            if section in task:
                task = dict(task, **{section: with_role_files(task[section], role)})
        resolved.append(task)
    return resolved


def walk_tasks(tasks):
    """Yield every leaf task in execution order across nested blocks."""
    for task in tasks:
        if any(section in task for section in BLOCK_SECTIONS):
            for section in BLOCK_SECTIONS:
                if section in task:
                    yield from walk_tasks(task[section])
        else:
            yield task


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
        # The gui role probes `rpm -q rpmfusion-free-release`; exit 1 stands
        # for a node where the repository is not installed yet.
        rpm = bin_dir / "rpm"
        rpm.write_text("#!/bin/sh\nexit 1\n")
        rpm.chmod(0o755)
        self.bin_dir = bin_dir
        self.runtime_dir = scratch / "run"
        self.runtime_dir.mkdir()
        self.staging_tmp = scratch / "tmp"
        self.staging_tmp.mkdir()
        self.archive = scratch / "cua-driver.tar.gz"
        self.archive.write_bytes(CUA_ARCHIVE)
        self.unit_dir = self.home / ".config/systemd/user"
        self.polkit_autostart = self.home / ".config/autostart/xfce-polkit.desktop"
        self.display_unit = self.unit_dir / "keel-gui-display.service"
        self.session_unit = self.unit_dir / "keel-gui-session.service"
        self.cua_unit = self.unit_dir / "keel-gui-cua.service"
        self.cua_binary = self.home / ".local/bin/cua-driver"
        self.cua_config = self.home / ".cua-driver/config.json"
        self.env_helper = self.home / ".local/bin/keel-gui-env"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TMPDIR": str(self.staging_tmp),
        }

    def run_role(self, check_mode=False, **overrides):
        result = self.run_role_raw(check_mode, **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    # Tasks that need root, Fedora, or the network are dropped from the
    # unit-play runs; the real-node container run covers them.
    DROPPED_ROOT_TASKS = (
        "Install the desktop packages",
        "Import RPM Fusion's free signing key, pinned by fingerprint",
        "Create a private staging directory for the RPM Fusion release package",
        "Download the RPM Fusion free release package",
        "Check the release package's RPM signature",
        "Install the RPM Fusion free repository",
        "Remove the RPM Fusion staging directory",
        "Swap ffmpeg-free for RPM Fusion's ffmpeg",
        "Ensure /usr/local/libexec exists",
        "Install the keel-install-cua helper",
    )

    def run_role_raw(self, check_mode=False, drop_tasks=None, **overrides):
        if drop_tasks is None:
            drop_tasks = self.DROPPED_ROOT_TASKS
        play = role_play("gui", drop_tasks=drop_tasks)
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        gui = next(role for role in site[0]["roles"] if role["role"] == "gui")
        tasks = with_role_files(play["tasks"], "gui")
        play["tasks"] = [{"block": tasks, "when": gui["when"]}]
        extra = {
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_gui_runtime_dir": str(self.runtime_dir),
            "keel_cua_installer": str(INSTALL_CUA),
            "keel_cua_version": CUA_VERSION,
            "keel_cua_releases": {"x86_64": cua_release(self.archive)},
            "keel_cua_arch": "x86_64",
            # Unreachable URLs prove offline and check-mode paths never touch
            # rpmfusion.org; the real release URL also templates gathered facts.
            "keel_rpmfusion_free_key_url": "https://example.invalid/RPM-GPG-KEY-rpmfusion-free",
            "keel_rpmfusion_free_release_url": "https://example.invalid/rpmfusion-free-release.rpm",
        }
        return run_playbook([play], dict(extra, **overrides), check_mode, self.env)

    def systemctl_calls(self):
        log = self.home / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    RPMFUSION_INSTALL_TASKS = (
        "Import RPM Fusion's free signing key, pinned by fingerprint",
        "Create a private staging directory for the RPM Fusion release package",
        "Download the RPM Fusion free release package",
        "Check the release package's RPM signature",
        "Install the RPM Fusion free repository",
        "Remove the RPM Fusion staging directory",
    )

    def test_disabled_by_default_skips_everything(self):
        # No tasks are dropped, so the RPM Fusion tasks are covered too:
        # with the toggle off, the block's `when` skips every one of them.
        result = self.run_role(drop_tasks=())

        outcomes = dict(task_results(result))
        self.assertTrue(all(outcome.get("skipped") for outcome in outcomes.values()))
        for task in (
            "Check whether the RPM Fusion free repository is installed",
            *self.RPMFUSION_INSTALL_TASKS,
            "Report that a real run would add RPM Fusion",
            "Swap ffmpeg-free for RPM Fusion's ffmpeg",
        ):
            with self.subTest(task):
                self.assertTrue(outcomes[task].get("skipped"))
        self.assertFalse(self.unit_dir.exists())
        self.assertFalse(self.polkit_autostart.exists())
        self.assertFalse(self.env_helper.exists())
        self.assertFalse(self.cua_binary.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_check_reports_pending_units_without_writing_or_starting_anything(self):
        (self.runtime_dir / "bus").touch()

        changed = changed_tasks(self.run_role(check_mode=True, keel_enable_gui=True))

        self.assertIn("Install keel-gui-display.service", changed)
        self.assertIn("Install keel-gui-session.service", changed)
        self.assertIn("Install keel-gui-cua.service", changed)
        self.assertIn("Install keel-gui-env", changed)
        self.assertIn("Disable XFCE PolicyKit Agent autostart", changed)
        self.assertIn("Report that a real run would install cua-driver", changed)
        self.assertIn("Report that a real run would add RPM Fusion", changed)
        self.assertFalse(self.unit_dir.exists())
        self.assertFalse(self.polkit_autostart.exists())
        self.assertFalse(self.env_helper.exists())
        self.assertFalse(self.cua_binary.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_check_mode_downloads_nothing(self):
        (self.runtime_dir / "bus").touch()
        self.archive.unlink()

        self.run_role(check_mode=True, keel_enable_gui=True)

        self.assertFalse(self.cua_binary.exists())
        self.assertFalse(self.cua_config.exists())

    # Only the root-path tasks are dropped: every RPM Fusion task — including
    # the key import — stays in the play so its offline and check-mode gating
    # is exercised against the unreachable example.invalid URLs.
    CHECK_MODE_DROPS = (
        "Install the desktop packages",
        "Ensure /usr/local/libexec exists",
        "Install the keel-install-cua helper",
    )

    def test_check_mode_on_a_fresh_node_downloads_nothing_and_reports_the_rpmfusion_install(self):
        (self.runtime_dir / "bus").touch()

        result = self.run_role(
            check_mode=True, drop_tasks=self.CHECK_MODE_DROPS, keel_enable_gui=True,
        )
        outcomes = dict(task_results(result))
        changed = changed_tasks(result)

        # The key import, staging dir, download, signature check, and install
        # all wait for a real run; nothing is fetched and nothing is written.
        for task in (
            *self.RPMFUSION_INSTALL_TASKS,
            "Swap ffmpeg-free for RPM Fusion's ffmpeg",
        ):
            with self.subTest(task):
                self.assertTrue(outcomes[task].get("skipped"))
        self.assertIn("Report that a real run would add RPM Fusion", changed)
        self.assertEqual(list(self.staging_tmp.glob("keel-rpmfusion.*")), [])

    def test_rpmfusion_tasks_stay_offline_once_the_repository_is_installed(self):
        (self.runtime_dir / "bus").touch()
        # The probe's rpm answers "installed".
        rpm = self.bin_dir / "rpm"
        rpm.write_text("#!/bin/sh\nexit 0\n")
        rpm.chmod(0o755)

        for check_mode in (False, True):
            with self.subTest(check_mode=check_mode):
                result = self.run_role(
                    check_mode=check_mode,
                    drop_tasks=self.CHECK_MODE_DROPS
                    + ("Swap ffmpeg-free for RPM Fusion's ffmpeg",),
                    keel_enable_gui=True,
                )
                outcomes = dict(task_results(result))

                for task in (
                    *self.RPMFUSION_INSTALL_TASKS,
                    "Report that a real run would add RPM Fusion",
                ):
                    with self.subTest(task=task):
                        self.assertTrue(outcomes[task].get("skipped"))

    STAGING_DROPS = (
        "Install the desktop packages",
        "Import RPM Fusion's free signing key, pinned by fingerprint",
        "Install the RPM Fusion free repository",
        "Swap ffmpeg-free for RPM Fusion's ffmpeg",
        "Ensure /usr/local/libexec exists",
        "Install the keel-install-cua helper",
    )

    def write_rpmkeys_stub(self, exit_code=0):
        record = self.home.parent / "rpmkeys-record.txt"
        rpmkeys = self.bin_dir / "rpmkeys"
        rpmkeys.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            rpm_path="$4"
            staging_dir="$(dirname "$rpm_path")"
            printf '%s\\n%s\\n%s\\n' \\
              "$rpm_path" \\
              "$(stat -c %a "$staging_dir")" \\
              "$(stat -c %a "$rpm_path")" > "{record}"
            exit {exit_code}
            """))
        rpmkeys.chmod(0o755)
        return record

    def test_rpmfusion_release_package_stages_in_private_temp_dir_and_cleans_up(self):
        (self.runtime_dir / "bus").touch()
        fixture_rpm = self.home.parent / "fixture-release.rpm"
        fixture_rpm.write_bytes(b"fixture-rpm-bytes")
        record = self.write_rpmkeys_stub(exit_code=0)

        self.run_role(
            drop_tasks=self.STAGING_DROPS,
            keel_enable_gui=True,
            keel_rpmfusion_free_release_url=fixture_rpm.as_uri(),
        )

        rpm_path_text, dir_mode, file_mode = record.read_text().splitlines()
        rpm_path = Path(rpm_path_text)
        self.assertEqual(rpm_path.parent.parent, self.staging_tmp)
        self.assertTrue(rpm_path.parent.name.startswith("keel-rpmfusion."))
        self.assertEqual(dir_mode, "700")
        self.assertEqual(file_mode, "600")
        self.assertFalse(rpm_path.parent.exists())
        self.assertEqual(list(self.staging_tmp.glob("keel-rpmfusion.*")), [])

    def test_rpmfusion_staging_dir_is_removed_when_signature_check_fails(self):
        (self.runtime_dir / "bus").touch()
        fixture_rpm = self.home.parent / "fixture-release.rpm"
        fixture_rpm.write_bytes(b"tampered-rpm-bytes")
        record = self.write_rpmkeys_stub(exit_code=1)

        result = self.run_role_raw(
            drop_tasks=self.STAGING_DROPS,
            keel_enable_gui=True,
            keel_rpmfusion_free_release_url=fixture_rpm.as_uri(),
        )

        self.assertNotEqual(result.returncode, 0)
        rpm_path = Path(record.read_text().splitlines()[0])
        self.assertFalse(rpm_path.parent.exists())
        self.assertEqual(list(self.staging_tmp.glob("keel-rpmfusion.*")), [])

    def test_installs_units_helper_and_cua_starts_all_services_and_reruns_with_zero_changes(self):
        (self.runtime_dir / "bus").touch()

        self.run_role(keel_enable_gui=True)

        self.assertEqual(self.env_helper.read_bytes(), KEEL_GUI_ENV.read_bytes())
        self.assertEqual(self.env_helper.stat().st_mode & 0o777, 0o755)
        self.assertEqual(
            self.polkit_autostart.read_bytes(), POLKIT_AUTOSTART.read_bytes(),
        )
        self.assertEqual(self.polkit_autostart.stat().st_mode & 0o777, 0o644)
        self.assertIn("Hidden=true", self.polkit_autostart.read_text().splitlines())
        self.assertEqual(self.cua_binary.read_bytes(), CUA_BINARY.encode())
        self.assertEqual(self.cua_binary.stat().st_mode & 0o777, 0o755)
        self.assertEqual(
            self.cua_config.read_text(), '{"telemetry_enabled":false}\n',
        )
        for unit in UNITS:
            with self.subTest(unit):
                self.assertTrue((self.home / f"{unit}.enabled").exists())
                self.assertTrue((self.home / f"{unit}.active").exists())

        # Rerun must not download again and must report zero changes: the
        # binary matches the pin, telemetry is already disabled, and the
        # RPM Fusion probe now answers "installed" the way the configured
        # node would.
        self.archive.unlink()
        (self.home / "systemctl.log").unlink()
        rpm = self.bin_dir / "rpm"
        rpm.write_text("#!/bin/sh\nexit 0\n")
        rpm.chmod(0o755)
        self.assertEqual(changed_tasks(self.run_role(keel_enable_gui=True)), [])
        self.assertEqual(
            changed_tasks(self.run_role(check_mode=True, keel_enable_gui=True)),
            [],
        )
        restarts = [call for call in self.systemctl_calls() if " restart " in call]
        self.assertEqual(restarts, [])

    def test_upgrading_the_pinned_cua_binary_restarts_only_the_cua_daemon(self):
        (self.runtime_dir / "bus").touch()
        self.run_role(keel_enable_gui=True)

        self.archive.write_bytes(UPGRADED_CUA_ARCHIVE)
        (self.home / "systemctl.log").unlink()

        upgraded_release = cua_release(
            self.archive, UPGRADED_CUA_ARCHIVE, UPGRADED_CUA_BINARY.encode())
        changed = changed_tasks(self.run_role(
            keel_enable_gui=True,
            keel_cua_releases={"x86_64": upgraded_release},
        ))

        self.assertIn("Install the pinned cua-driver release", changed)
        self.assertEqual(self.cua_binary.read_bytes(), UPGRADED_CUA_BINARY.encode())
        calls = self.systemctl_calls()
        self.assertIn("--user restart keel-gui-cua.service", calls)
        self.assertNotIn("--user restart keel-gui-display.service", calls)
        self.assertNotIn("--user restart keel-gui-session.service", calls)

    def test_fails_clearly_on_an_unpinned_architecture(self):
        for check_mode in (True, False):
            with self.subTest(check_mode=check_mode):
                result = self.run_role_raw(
                    check_mode=check_mode,
                    keel_enable_gui=True,
                    keel_cua_arch="riscv64",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"No cua-driver {CUA_VERSION} release is pinned for riscv64",
                    result.stdout,
                )
                self.assertFalse(self.cua_binary.exists())
                self.assertFalse(self.cua_unit.exists())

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
        self.assertNotIn("--user restart keel-gui-cua.service", calls)

    def test_adding_the_polkit_autostart_override_restarts_the_session(self):
        (self.runtime_dir / "bus").touch()
        self.run_role(keel_enable_gui=True)
        self.polkit_autostart.unlink()
        (self.home / "systemctl.log").unlink()

        self.run_role(keel_enable_gui=True)

        self.assertTrue(self.polkit_autostart.exists())
        calls = self.systemctl_calls()
        self.assertIn("--user restart keel-gui-session.service", calls)
        self.assertNotIn("--user restart keel-gui-display.service", calls)
        self.assertNotIn("--user restart keel-gui-cua.service", calls)

    def test_cua_unit_serves_on_the_display_with_telemetry_off(self):
        (self.runtime_dir / "bus").touch()

        self.run_role(keel_enable_gui=True)

        settings = unit_settings(self.cua_unit)
        for setting in (
            "Requires=keel-gui-session.service",
            "After=keel-gui-session.service",
            "PartOf=keel-gui-display.service",
            "PartOf=keel-gui-session.service",
            "Environment=DISPLAY=:1",
            "Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus",
            "Environment=CUA_DRIVER_RS_TELEMETRY_ENABLED=false",
            f"ExecStart={self.home}/.local/bin/cua-driver serve",
            "Restart=always",
            "WantedBy=default.target",
        ):
            self.assertIn(setting, settings)


class InstallCuaTest(unittest.TestCase):
    """keel-install-cua against fixture archives served over file://."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        self.archive = Path(tmp.name) / "cua-driver.tar.gz"
        self.archive.write_bytes(CUA_ARCHIVE)
        self.bin_dir = self.home / ".local/bin"
        self.target = self.bin_dir / "cua-driver"

    def install(self, release):
        command = [
            str(INSTALL_CUA),
            "--url", release["url"],
            "--sha256", release["sha256"],
            "--binary-sha256", release["binary_sha256"],
        ]
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        return subprocess.run(command, env=env, capture_output=True, text=True)

    def assert_installs(self, release):
        result = self.install(release)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")

    def assert_rejected(self, release, message):
        result = self.install(release)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assert_no_staging_left()

    def assert_no_staging_left(self):
        if not self.bin_dir.exists():
            return
        leftovers = [path.name for path in self.bin_dir.glob(".cua-staging.*")]
        self.assertEqual(leftovers, [])

    def test_valid_archive_installs_only_the_binary(self):
        self.assert_installs(cua_release(self.archive))
        self.assertEqual(self.target.read_text(), CUA_BINARY)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o755)
        self.assertEqual(sorted(self.bin_dir.iterdir()), [self.target])
        self.assert_no_staging_left()

    def test_rerun_prints_unchanged_without_downloading(self):
        release = cua_release(self.archive)
        self.assert_installs(release)
        self.archive.unlink()

        result = self.install(release)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")

    def test_installed_binary_without_execute_bit_is_repaired_without_downloading(self):
        release = cua_release(self.archive)
        self.assert_installs(release)
        self.target.chmod(0o644)
        self.archive.unlink()

        self.assert_installs(release)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o755)

    def test_installed_binary_with_the_wrong_hash_is_replaced(self):
        release = cua_release(self.archive)
        self.assert_installs(release)
        self.target.write_bytes(b"tampered")

        self.assert_installs(release)
        self.assertEqual(self.target.read_text(), CUA_BINARY)

    def test_symlink_at_target_is_replaced_with_a_regular_binary(self):
        other = self.home / "other-cua-driver"
        other.write_text(CUA_BINARY)
        other.chmod(0o755)
        self.bin_dir.mkdir(parents=True)
        self.target.symlink_to(other)

        self.assert_installs(cua_release(self.archive))
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(self.target.read_text(), CUA_BINARY)

    def test_sha256_mismatch_installs_nothing_and_leaves_the_binary_alone(self):
        release = cua_release(self.archive)
        self.assert_installs(release)
        self.target.write_bytes(b"installed before the bad archive")
        release["sha256"] = "0" * SHA256_HEX_LENGTH

        self.assert_rejected(release, "archive SHA-256 does not match")
        self.assertEqual(self.target.read_bytes(), b"installed before the bad archive")

    def test_binary_hash_mismatch_installs_nothing(self):
        release = cua_release(self.archive)
        release["binary_sha256"] = "0" * SHA256_HEX_LENGTH
        self.assert_rejected(release, "extracted binary SHA-256 does not match")

    # (label, archive members, expected error). Each archive is pinned with
    # its own correct digest, so only the content check can reject it.
    UNSAFE_ARCHIVES = [
        ("no binary",
         [regular_member("cua-driver-rs-0.76.7-linux-x86_64/LICENSE", b"fixture")],
         "must hold exactly one"),
        ("two binaries",
         [regular_member("one/cua-driver", CUA_BINARY.encode()),
          regular_member("two/cua-driver", CUA_BINARY.encode())],
         "must hold exactly one"),
        ("path traversal",
         [regular_member("../cua-driver", CUA_BINARY.encode())],
         "unsafe path"),
        ("absolute path",
         [regular_member("/tmp/cua-driver", CUA_BINARY.encode())],
         "unsafe path"),
        ("symlink",
         [symlink_member("cua-driver", "/bin/sh")],
         "is not a regular file"),
        ("hard link",
         [hardlink_member("cua-driver", "/bin/sh")],
         "is not a regular file"),
        ("directory",
         [dir_member("cua-driver")],
         "is not a regular file"),
    ]

    def test_unsafe_archives_install_nothing(self):
        for label, members, message in self.UNSAFE_ARCHIVES:
            with self.subTest(label):
                archive_bytes = make_archive(members)
                self.archive.write_bytes(archive_bytes)
                self.assert_rejected(
                    cua_release(self.archive, archive_bytes, CUA_BINARY.encode()),
                    message,
                )


class GuiRoleShapeTest(unittest.TestCase):
    """What the role installs and what it leaves alone."""

    def role_text(self):
        return "".join(
            path.read_text() for path in (ROLES_DIR / "gui").rglob("*") if path.is_file()
        )

    def test_defaults_keep_the_desktop_disabled(self):
        defaults = load_role_yaml("gui", "defaults/main.yaml")
        self.assertIs(defaults["keel_enable_gui"], False)

    def test_packages_come_from_dnf_only(self):
        tasks = load_role_yaml("gui", "tasks/main.yaml")[0]["block"]
        install = next(task for task in tasks if task["name"] == "Install the desktop packages")
        self.assertEqual(install["ansible.builtin.dnf"]["name"], "{{ keel_gui_packages }}")

    def test_gpg_checks_are_never_skipped(self):
        for marker in ("--nogpgcheck", "disable_gpg_check"):
            self.assertNotIn(marker, self.role_text(), msg=marker)

    def test_rpmfusion_key_is_imported_only_with_the_pinned_fingerprint(self):
        tasks = list(walk_tasks(load_role_yaml("gui", "tasks/main.yaml")))
        names = [task["name"] for task in tasks]
        probe_name = "Check whether the RPM Fusion free repository is installed"
        key_name = "Import RPM Fusion's free signing key, pinned by fingerprint"
        self.assertLess(names.index(probe_name), names.index(key_name))
        import_key = next(task for task in tasks if task["name"] == key_name)
        rpm_key = import_key["ansible.builtin.rpm_key"]
        self.assertEqual(rpm_key["key"], "{{ keel_rpmfusion_free_key_url }}")
        self.assertEqual(rpm_key["fingerprint"], "{{ keel_rpmfusion_free_fingerprint }}")
        self.assertEqual(rpm_key["state"], "present")

    def test_rpmfusion_release_package_is_signature_checked_before_install(self):
        outer_tasks = load_role_yaml("gui", "tasks/main.yaml")[0]["block"]
        probe = next(
            task for task in outer_tasks
            if task["name"] == "Check whether the RPM Fusion free repository is installed"
        )
        # The probe runs even in --check, so a dry run can tell a fresh node
        # from a configured one.
        self.assertEqual(probe["ansible.builtin.command"]["argv"],
                         ["rpm", "-q", "rpmfusion-free-release"])
        self.assertFalse(probe["changed_when"])
        self.assertFalse(probe["failed_when"])
        self.assertFalse(probe["check_mode"])

        rpmfusion_block = next(
            task for task in outer_tasks
            if task["name"] == "Add the RPM Fusion free repository"
        )
        block_tasks = rpmfusion_block["block"]
        staging = next(
            task for task in block_tasks
            if task["name"] == "Create a private staging directory for the RPM Fusion release package"
        )
        self.assertEqual(staging["ansible.builtin.tempfile"]["state"], "directory")
        self.assertFalse(staging["changed_when"])

        download = next(
            task for task in block_tasks
            if task["name"] == "Download the RPM Fusion free release package"
        )
        get_url = download["ansible.builtin.get_url"]
        self.assertEqual(get_url["url"], "{{ keel_rpmfusion_free_release_url }}")
        self.assertEqual(get_url["dest"], "{{ keel_rpmfusion_staged_rpm }}")
        self.assertEqual(get_url["mode"], "0600")
        # The staged copy is scratch for the signature check; the install task
        # reports the real change.
        self.assertFalse(download["changed_when"])

        check = next(
            task for task in block_tasks
            if task["name"] == "Check the release package's RPM signature"
        )
        # Plain rpmkeys --checksig exits 0 for a package with its signature
        # stripped; _pkgverify_level all is what refuses it.
        self.assertEqual(
            check["ansible.builtin.command"]["argv"],
            ["rpmkeys", "--define", "_pkgverify_level all", "--checksig",
             "{{ keel_rpmfusion_staged_rpm }}"],
        )
        self.assertFalse(check["changed_when"])

        install = next(
            task for task in block_tasks
            if task["name"] == "Install the RPM Fusion free repository"
        )
        self.assertEqual(
            install["ansible.builtin.dnf"]["name"],
            "{{ keel_rpmfusion_staged_rpm }}",
        )

        # Cleanup lives in `always` so a failed download or signature check
        # still removes the private staging directory.
        cleanup = next(
            task for task in rpmfusion_block["always"]
            if task["name"] == "Remove the RPM Fusion staging directory"
        )
        self.assertEqual(
            cleanup["ansible.builtin.file"],
            {"path": "{{ keel_rpmfusion_staging_dir.path }}", "state": "absent"},
        )
        self.assertFalse(cleanup["changed_when"])
        self.assertNotIn("/tmp/rpmfusion", self.role_text())

    def test_ffmpeg_swap_goes_through_dnf_with_allowerasing(self):
        tasks = load_role_yaml("gui", "tasks/main.yaml")[0]["block"]
        install = next(
            task for task in tasks
            if task["name"] == "Swap ffmpeg-free for RPM Fusion's ffmpeg"
        )
        self.assertEqual(
            install["ansible.builtin.dnf"],
            {"name": "ffmpeg", "state": "present", "allowerasing": True},
        )

    def test_role_opens_no_firewall_port(self):
        for marker in ("firewall", "iptables", "nftables"):
            self.assertNotIn(marker, self.role_text())

    def test_role_never_writes_agent_configs_or_shell_rc_files(self):
        for marker in (".claude", ".codex", ".config/claude", ".bashrc", ".profile"):
            self.assertNotIn(marker, self.role_text(), msg=marker)

    def test_role_never_fetches_the_upstream_installer(self):
        for marker in ("install.sh", "install.ps1", "cua.ai"):
            self.assertNotIn(marker, self.role_text(), msg=marker)


class CuaPinTest(unittest.TestCase):
    """The shipped vars pin a complete, verified release per architecture."""

    def setUp(self):
        self.vars = load_role_yaml("gui", "vars/main.yaml")

    def test_version_is_exact(self):
        self.assertRegex(self.vars["keel_cua_version"], r"^\d+\.\d+\.\d+$")

    def test_each_architecture_pins_url_and_both_digests(self):
        version = self.vars["keel_cua_version"]
        releases = self.vars["keel_cua_releases"]
        self.assertEqual(sorted(releases), ["aarch64", "x86_64"])
        expected_asset = {
            "x86_64": f"cua-driver-rs-{version}-linux-x86_64.tar.gz",
            "aarch64": f"cua-driver-rs-{version}-linux-arm64.tar.gz",
        }
        for architecture, release in releases.items():
            with self.subTest(architecture):
                self.assertEqual(
                    release["url"],
                    "https://github.com/trycua/cua/releases/download/"
                    f"cua-driver-rs-v{version}/{expected_asset[architecture]}",
                )
                self.assertRegex(release["sha256"], rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$")
                self.assertRegex(
                    release["binary_sha256"],
                    rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$",
                )

    def test_vars_comment_records_the_signature_verification(self):
        text = (ROLES_DIR / "gui/vars/main.yaml").read_text()
        for marker in (
            "cosign verify-blob",
            "certificate-identity",
            "https://token.actions.githubusercontent.com",
            "checksums.txt",
        ):
            self.assertIn(marker, text)


class RpmFusionPinTest(unittest.TestCase):
    """The shipped vars pin RPM Fusion's free key and release package."""

    def setUp(self):
        self.vars = load_role_yaml("gui", "vars/main.yaml")

    def test_pins_the_free_key_fingerprint_checked_against_two_sources(self):
        self.assertEqual(
            self.vars["keel_rpmfusion_free_fingerprint"],
            "E9A4 91A3 DE24 7814 E7E0 67EA E06F 8ECD D651 FF2E",
        )
        self.assertEqual(
            self.vars["keel_rpmfusion_free_key_url"],
            "https://rpmfusion.org/keys?action=AttachFile&do=get"
            "&target=RPM-GPG-KEY-rpmfusion-free-fedora-2020",
        )

    def test_release_package_is_pinned_per_fedora_version(self):
        self.assertEqual(
            self.vars["keel_rpmfusion_free_release_url"],
            "https://download1.rpmfusion.org/free/fedora/"
            "rpmfusion-free-release-{{ ansible_facts['distribution_version'] }}.noarch.rpm",
        )

    def test_vars_comment_names_where_the_fingerprint_was_checked(self):
        text = (ROLES_DIR / "gui/vars/main.yaml").read_text()
        for marker in (
            "https://rpmfusion.org/keys",
            "rpmfusion-free-release-45.noarch.rpm",
            "byte-identical",
        ):
            self.assertIn(marker, text)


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

    def test_turns_cua_driver_telemetry_off(self):
        env = self.environment_after_eval(CUA_DRIVER_RS_TELEMETRY_ENABLED="true")

        self.assertEqual(env["CUA_DRIVER_RS_TELEMETRY_ENABLED"], "false")


if __name__ == "__main__":
    unittest.main()
