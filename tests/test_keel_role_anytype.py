"""keel-install-anytype against fixture archives, and the anytype role through
the pinned ansible-playbook with systemctl stubbed."""

import getpass
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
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

INSTALL_ANYTYPE = ROLES_DIR / "anytype/files/keel-install-anytype"
ANYTYPE_VERSION = "0.5.4"
ANYTYPE_BINARY = b"#!/bin/sh\necho anytype-cli fixture\n"
UPGRADED_BINARY = b"#!/bin/sh\necho anytype-cli upgraded fixture\n"


def dir_member(name):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    return info, None


GOOD_ARCHIVE = make_archive([regular_member("anytype", ANYTYPE_BINARY)])
UPGRADED_ARCHIVE = make_archive([regular_member("anytype", UPGRADED_BINARY)])


def fixture_release(archive_path, archive_bytes=GOOD_ARCHIVE, binary_bytes=ANYTYPE_BINARY):
    """A keel_anytype_releases entry pinning archive_path's real digests."""
    return {
        "url": archive_path.as_uri(),
        "sha256": sha256(archive_bytes),
        "binary_sha256": sha256(binary_bytes),
    }


class InstallAnytypeTest(unittest.TestCase):
    """keel-install-anytype against fixture archives served over file://."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        self.archive = Path(tmp.name) / "anytype.tar.gz"
        self.archive.write_bytes(GOOD_ARCHIVE)
        self.bin_dir = self.home / ".local/bin"
        self.target = self.bin_dir / "anytype"

    def install(self, release):
        command = [
            str(INSTALL_ANYTYPE),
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
        self.assertFalse(self.target.exists())
        self.assert_no_staging_left()

    def assert_no_staging_left(self):
        if not self.bin_dir.exists():
            return
        leftovers = [path.name for path in self.bin_dir.glob(".anytype-staging.*")]
        self.assertEqual(leftovers, [])

    def test_valid_archive_installs_the_binary_and_prints_changed(self):
        self.assert_installs(fixture_release(self.archive))
        self.assertEqual(self.target.read_bytes(), ANYTYPE_BINARY)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o755)
        self.assert_no_staging_left()

    def test_rerun_prints_unchanged_without_downloading(self):
        release = fixture_release(self.archive)
        self.assert_installs(release)
        self.archive.unlink()

        result = self.install(release)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")

    def test_installed_binary_without_execute_bit_is_repaired_without_downloading(self):
        release = fixture_release(self.archive)
        self.assert_installs(release)
        self.target.chmod(0o644)
        self.archive.unlink()

        self.assert_installs(release)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.target.read_bytes(), ANYTYPE_BINARY)

    def test_installed_binary_with_the_wrong_hash_is_replaced(self):
        release = fixture_release(self.archive)
        self.assert_installs(release)
        self.target.write_bytes(b"tampered")

        self.assert_installs(release)
        self.assertEqual(self.target.read_bytes(), ANYTYPE_BINARY)

    def test_symlink_at_target_is_replaced_with_a_regular_binary(self):
        other = self.home / "other-anytype"
        other.write_bytes(ANYTYPE_BINARY)
        other.chmod(0o755)
        self.bin_dir.mkdir(parents=True)
        self.target.symlink_to(other)

        self.assert_installs(fixture_release(self.archive))
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(self.target.read_bytes(), ANYTYPE_BINARY)

    def test_sha256_mismatch_installs_nothing(self):
        release = fixture_release(self.archive)
        release["sha256"] = "0" * SHA256_HEX_LENGTH
        self.assert_rejected(release, "archive SHA-256 does not match")

    def test_binary_hash_mismatch_installs_nothing(self):
        release = fixture_release(self.archive)
        release["binary_sha256"] = "0" * SHA256_HEX_LENGTH
        self.assert_rejected(release, "extracted binary SHA-256 does not match")

    # (label, archive members, expected error). Each archive is pinned with
    # its own correct digest, so only the content check can reject it.
    UNSAFE_ARCHIVES = [
        ("extra entry",
         [regular_member("anytype", ANYTYPE_BINARY), regular_member("extra", b"x")],
         "must hold only"),
        ("differently named entry",
         [regular_member("anytype-cli", ANYTYPE_BINARY)],
         "must hold only"),
        ("path traversal",
         [regular_member("../anytype", ANYTYPE_BINARY)],
         "must hold only"),
        ("nested path traversal",
         [regular_member("sub/../anytype", ANYTYPE_BINARY)],
         "must hold only"),
        ("absolute path",
         [regular_member("/tmp/anytype", ANYTYPE_BINARY)],
         "must hold only"),
        ("symlink",
         [symlink_member("anytype", "/bin/sh")],
         "is not a regular file"),
        ("hard link",
         [hardlink_member("anytype", "/bin/sh")],
         "is not a regular file"),
        ("directory",
         [dir_member("anytype")],
         "must hold only"),
    ]

    def test_unsafe_archives_install_nothing(self):
        for label, members, message in self.UNSAFE_ARCHIVES:
            with self.subTest(label):
                archive_bytes = make_archive(members)
                self.archive.write_bytes(archive_bytes)
                self.assert_rejected(
                    fixture_release(self.archive, archive_bytes),
                    message,
                )


class AnytypePinTest(unittest.TestCase):
    """The shipped defaults stay opt-in and pin a complete release per arch."""

    def setUp(self):
        self.defaults = load_role_yaml("anytype", "defaults/main.yaml")

    def test_defaults_keep_anytype_disabled(self):
        self.assertIs(self.defaults["keel_enable_anytype"], False)

    def test_version_is_exact(self):
        self.assertRegex(self.defaults["keel_anytype_version"], r"^\d+\.\d+\.\d+$")

    def test_each_architecture_pins_url_and_both_digests(self):
        version = self.defaults["keel_anytype_version"]
        releases = self.defaults["keel_anytype_releases"]
        self.assertEqual(sorted(releases), ["aarch64", "x86_64"])
        expected_suffix = {
            "x86_64": f"anytype-cli-v{version}-linux-amd64.tar.gz",
            "aarch64": f"anytype-cli-v{version}-linux-arm64.tar.gz",
        }
        for architecture, release in releases.items():
            with self.subTest(architecture):
                self.assertEqual(
                    release["url"],
                    f"https://github.com/anyproto/anytype-cli/releases/download/"
                    f"v{version}/{expected_suffix[architecture]}",
                )
                self.assertRegex(release["sha256"], rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$")
                self.assertRegex(
                    release["binary_sha256"],
                    rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$",
                )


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


@needs_ansible
class AnytypeRoleTest(unittest.TestCase):
    """The anytype role as the current user against a temporary home."""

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
        self.archive = scratch / "anytype.tar.gz"
        self.archive.write_bytes(GOOD_ARCHIVE)
        self.unit = self.home / ".config/systemd/user/anytype.service"
        self.binary = self.home / ".local/bin/anytype"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
        }

    def run_role(self, check_mode=False, **overrides):
        play = role_play(
            "anytype",
            drop_tasks=(
                "Ensure /usr/local/libexec exists",
                "Install the keel-install-anytype helper",
            ),
        )
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        anytype = next(role for role in site[0]["roles"] if role["role"] == "anytype")
        play["tasks"] = [{"block": play["tasks"], "when": anytype["when"]}]
        extra = {
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_anytype_installer": str(INSTALL_ANYTYPE),
            "keel_anytype_version": ANYTYPE_VERSION,
            "keel_anytype_releases": {"x86_64": fixture_release(self.archive)},
            "keel_anytype_arch": "x86_64",
            "keel_anytype_runtime_dir": str(self.runtime_dir),
        }
        return run_playbook([play], dict(extra, **overrides), check_mode, self.env)

    def run_role_ok(self, check_mode=False, **overrides):
        result = self.run_role(check_mode, **overrides)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def systemctl_calls(self):
        log = self.home / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_disabled_by_default_skips_everything(self):
        result = self.run_role_ok()
        self.assertTrue(all(outcome.get("skipped") for _, outcome in task_results(result)))
        self.assertFalse(self.binary.exists())
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_fresh_check_downloads_nothing_and_reports_pending_install(self):
        self.archive.unlink()
        result = self.run_role_ok(check_mode=True, keel_enable_anytype=True)
        self.assertIn(
            "Report that a real run would install anytype",
            changed_tasks(result),
        )
        self.assertFalse(self.binary.exists())
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_installs_renders_unit_starts_service_and_reruns_with_zero_changes(self):
        (self.runtime_dir / "bus").touch()

        changed = changed_tasks(self.run_role_ok(keel_enable_anytype=True))

        self.assertIn("Install the pinned anytype release", changed)
        self.assertIn("Install anytype.service", changed)
        self.assertEqual(self.binary.read_bytes(), ANYTYPE_BINARY)
        self.assertEqual(self.binary.stat().st_mode & 0o777, 0o755)
        self.assertTrue((self.home / "service-enabled").exists())
        self.assertTrue((self.home / "service-active").exists())

        settings = self.unit.read_text().splitlines()
        for setting in (
            "ExecStart=%h/.local/bin/anytype serve",
            "UMask=0077",
            "Restart=always",
            "RestartSec=10",
            "WantedBy=default.target",
        ):
            self.assertIn(setting, settings)

        # Rerun must not download again and must report zero changes.
        self.archive.unlink()
        (self.home / "systemctl.log").unlink()
        self.assertEqual(changed_tasks(self.run_role_ok(keel_enable_anytype=True)), [])
        self.assertEqual(
            changed_tasks(self.run_role_ok(check_mode=True, keel_enable_anytype=True)),
            [],
        )
        self.assertNotIn("--user restart anytype.service", self.systemctl_calls())

    def test_upgrading_the_pinned_binary_restarts_the_service(self):
        (self.runtime_dir / "bus").touch()
        self.run_role_ok(keel_enable_anytype=True)

        self.archive.write_bytes(UPGRADED_ARCHIVE)
        upgraded = fixture_release(self.archive, UPGRADED_ARCHIVE, UPGRADED_BINARY)
        (self.home / "systemctl.log").unlink()

        result = self.run_role_ok(
            keel_enable_anytype=True,
            keel_anytype_releases={"x86_64": upgraded},
        )

        self.assertIn("Install the pinned anytype release", changed_tasks(result))
        self.assertEqual(self.binary.read_bytes(), UPGRADED_BINARY)
        self.assertIn("--user restart anytype.service", self.systemctl_calls())

    def test_fails_clearly_on_an_unpinned_architecture(self):
        for check_mode in (True, False):
            with self.subTest(check_mode=check_mode):
                result = self.run_role(
                    check_mode=check_mode,
                    keel_enable_anytype=True,
                    keel_anytype_arch="riscv64",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    f"No anytype {ANYTYPE_VERSION} release is pinned for riscv64",
                    result.stdout,
                )
                self.assertFalse(self.binary.exists())
                self.assertFalse(self.unit.exists())


if __name__ == "__main__":
    unittest.main()
