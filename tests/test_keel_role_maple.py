"""Signed Maple release fixtures and Ansible user-service tests."""

import getpass
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest

import yaml

from tests.test_keel_role_agents import (
    ANSIBLE_DIR,
    ROLES_DIR,
    changed_tasks,
    make_archive,
    needs_ansible,
    real_tool,
    regular_member,
    role_play,
    run_playbook,
    sha256,
    task_results,
)

INSTALL_MAPLE = ROLES_DIR / "maple/files/keel-install-maple-agent"
ACTIVATE_MAPLE = ROLES_DIR / "maple/files/keel-activate-maple-agent"
MINISIGN = real_tool("minisign")
JQ = real_tool("jq")
needs_signing_tools = unittest.skipUnless(
    MINISIGN and JQ, "minisign and jq required via KEEL_TOOLS or PATH"
)
VERSION = "9.9.9"
BUILD = "123"
SOURCE_SHA = "a" * 40
TRUSTED_COMMENT = f"product=maple-agent channel=stable version={VERSION}"
BUNDLE_PATH = f"/agent/stable/releases/{VERSION}/fixture.tar.gz"
INSTALL_SCRIPT = textwrap.dedent(f"""\
    #!/bin/bash
    set -euo pipefail
    mkdir -p "$HOME/.local/share/maple-agent-installer"
    echo '{{"version": "{VERSION}"}}' > "$HOME/.local/share/maple-agent-installer/prod.json"
    touch "$HOME/installer-ran"
    """)
SYSTEMCTL = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    [[ "$1" == --user && "$DBUS_SESSION_BUS_ADDRESS" == "unix:path=$XDG_RUNTIME_DIR/bus" ]]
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
      start)
        if [[ -f "$HOME/unpaired" ]]; then echo 'host is unpaired' >&2; exit 1; fi
        touch "$HOME/service-active"
        ;;
      *) exit 2 ;;
    esac
    """)


class SignedReleaseFixture(unittest.TestCase):
    @staticmethod
    def app_descriptor(version, build=BUILD, source_sha=SOURCE_SHA):
        return json.dumps({
            "format": "maple-agent-linux-bundle-v1",
            "product": "maple-agent",
            "profile": "prod",
            "version": version,
            "build": build,
            "source_sha": source_sha,
            "bundle_id": "cloud.opensecret.maple.agent",
            "entrypoint": "AppRun",
            "executable": "usr/bin/maple-agent",
        }).encode()

    @classmethod
    def app_members(cls, version, build=BUILD, source_sha=SOURCE_SHA):
        """A bundle archive holding the production app directory."""
        return [
            regular_member("maple-agent.app/bundle.json",
                           cls.app_descriptor(version, build, source_sha)),
            regular_member("maple-agent.app/AppRun", b"#!/bin/sh\nexit 0\n"),
            regular_member("maple-agent.app/usr/bin/maple-agent",
                           b"#!/bin/sh\nexit 0\n"),
            regular_member("maple-agent.app/install.sh", INSTALL_SCRIPT.encode()),
        ]

    @classmethod
    def write_installed_app(cls, home, version, build=BUILD, source_sha=SOURCE_SHA):
        """A pre-existing Maple installation: the app plus its receipt."""
        app = home / ".local/maple-agent.app"
        (app / "usr/bin").mkdir(parents=True)
        (app / "bundle.json").write_bytes(cls.app_descriptor(version, build, source_sha))
        for name in ("AppRun", "usr/bin/maple-agent"):
            executable = app / name
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        receipt = home / ".local/share/maple-agent-installer/prod.json"
        receipt.parent.mkdir(parents=True)
        # Current first-install receipts carry no version; the app's
        # bundle.json beside them does.
        receipt.write_text(json.dumps({
            "format": "maple-agent-user-install-v1",
            "profile": "prod",
            "bundle_id": "cloud.opensecret.maple.agent",
            "files": {},
        }))
        return app

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.home = self.scratch / "home"
        self.home.mkdir()
        self.marker = self.home / "installer-ran"
        self.receipt = self.home / ".local/share/maple-agent-installer/prod.json"
        self.staged_root = self.home / ".local/share/keel/maple-staged"
        self.feed = self.scratch / "latest.json"
        self.manifest = self.scratch / "manifest.json"
        self.bundle = self.scratch / BUNDLE_PATH.lstrip("/")
        self.bundle.parent.mkdir(parents=True)
        bundle_bytes = make_archive(self.app_members(VERSION))
        self.bundle.write_bytes(bundle_bytes)
        self.release = {
            "format": "maple-agent-update-v2",
            "product": "maple-agent",
            "channel": "stable",
            "version": VERSION,
            "build": BUILD,
            "source_sha": SOURCE_SHA,
            "downloads": {
                "linux-bundle": {
                    "path": BUNDLE_PATH,
                    "size": len(bundle_bytes),
                    "sha256": sha256(bundle_bytes),
                },
            },
        }
        self.primary_secret, self.primary_key = self.generate_key("primary")
        self.backup_secret, self.backup_key = self.generate_key("backup")

    def generate_key(self, label):
        secret = self.scratch / f"{label}.key"
        public = self.scratch / f"{label}.pub"
        subprocess.run(
            [MINISIGN, "-G", "-W", "-s", secret, "-p", public],
            check=True, capture_output=True,
        )
        return secret, public.read_text().splitlines()[1]

    def sign_feed(self, key=None, comment=TRUSTED_COMMENT):
        # A terminal newline exercises preserving the publisher's bytes.
        manifest = json.dumps(self.release) + "\n"
        self.manifest.write_bytes(manifest.encode())
        signature = self.scratch / "manifest.minisig"
        subprocess.run(
            [MINISIGN, "-S", "-s", key or self.primary_secret, "-m", self.manifest,
             "-x", signature, "-t", comment],
            check=True, capture_output=True,
        )
        self.feed.write_text(json.dumps({
            "manifest": manifest, "signature": signature.read_text(),
        }))


@needs_signing_tools
class InstallMapleTest(SignedReleaseFixture):
    def install(self):
        return subprocess.run(
            [INSTALL_MAPLE, "--feed-url", self.feed.as_uri(),
             "--origin", self.scratch.as_uri(), "--minisign", MINISIGN,
             "--public-key", self.primary_key, "--public-key", self.backup_key],
            env={"HOME": str(self.home), "PATH": f"{Path(JQ).parent}:/usr/bin:/bin"},
            capture_output=True, text=True,
        )

    def assert_rejected(self, diagnostic):
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(diagnostic, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.receipt.exists())

    def test_installs_with_the_backup_key_and_rerun_needs_no_feed(self):
        self.sign_feed(key=self.backup_secret)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertTrue(self.marker.exists())
        self.assertEqual(json.loads(self.receipt.read_text())["version"], VERSION)

        self.feed.unlink()
        self.marker.unlink()
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")
        self.assertFalse(self.marker.exists())

    def test_refuses_an_unpinned_key(self):
        secret, _ = self.generate_key("foreign")
        self.sign_feed(key=secret)
        self.assert_rejected("signature did not verify")

    def test_refuses_one_changed_manifest_byte(self):
        self.sign_feed()
        envelope = json.loads(self.feed.read_text())
        envelope["manifest"] = envelope["manifest"][:-1] + " "
        self.feed.write_text(json.dumps(envelope))
        self.assert_rejected("signature did not verify")

    def test_refuses_a_trusted_comment_for_a_different_release(self):
        comments = (
            "product=other channel=stable version=9.9.9",
            "product=maple-agent channel=beta version=9.9.9",
            "product=maple-agent channel=stable version=8.8.8",
        )
        for comment in comments:
            with self.subTest(comment=comment):
                self.sign_feed(comment=comment)
                self.assert_rejected("trusted comment does not match")

    def test_refuses_a_signed_manifest_with_the_wrong_identity(self):
        for field, value in (("format", "maple-agent-update-v1"),
                             ("product", "other"), ("channel", "beta")):
            with self.subTest(field=field):
                original = self.release[field]
                self.release[field] = value
                self.sign_feed()
                self.assert_rejected("unexpected manifest format, product, or channel")
                self.release[field] = original

    def test_refuses_a_bundle_with_the_wrong_size(self):
        self.sign_feed()
        with self.bundle.open("ab") as archive:
            archive.write(b" ")
        self.assert_rejected("bundle size does not match")

    def test_refuses_a_bundle_with_the_wrong_hash(self):
        self.sign_feed()
        data = self.bundle.read_bytes()
        self.bundle.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.assert_rejected("bundle SHA-256 does not match")


@needs_signing_tools
class UpgradeMapleTest(SignedReleaseFixture):
    """--upgrade stages a newer release and never touches the running host."""

    def install(self, path=()):
        path_entries = [str(entry) for entry in path]
        path_entries += [str(Path(JQ).parent), "/usr/bin", "/bin"]
        return subprocess.run(
            [INSTALL_MAPLE, "--feed-url", self.feed.as_uri(),
             "--origin", self.scratch.as_uri(), "--minisign", MINISIGN,
             "--public-key", self.primary_key, "--public-key", self.backup_key,
             "--upgrade"],
            env={"HOME": str(self.home), "PATH": ":".join(path_entries)},
            capture_output=True, text=True,
        )

    def staged_version(self):
        marker = self.staged_root / "staged-version"
        return marker.read_text().strip() if marker.is_file() else None

    def test_stages_a_newer_release_without_touching_the_installed_app(self):
        installed = self.write_installed_app(self.home, "9.9.8")
        self.sign_feed()

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertEqual(self.staged_version(), VERSION)
        staged_descriptor = json.loads(
            (self.staged_root / "maple-agent.app/bundle.json").read_text()
        )
        self.assertEqual(staged_descriptor["version"], VERSION)
        self.assertFalse((self.staged_root / ".building").exists())
        # The installed app is untouched until the next service start.
        self.assertEqual(
            json.loads((installed / "bundle.json").read_text())["version"],
            "9.9.8",
        )
        self.assertFalse(self.marker.exists())

    def test_an_equal_or_older_feed_stages_nothing(self):
        self.sign_feed()
        for installed_version in (VERSION, "9.10.0"):
            with self.subTest(installed_version=installed_version):
                shutil.rmtree(self.home)
                self.home.mkdir()
                self.write_installed_app(self.home, installed_version)

                result = self.install()

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "UNCHANGED\n")
                self.assertFalse(self.staged_root.exists())

    def test_the_receipt_version_is_read_when_the_app_has_none(self):
        # Old receipts record the version themselves; the app may be absent.
        receipt = self.home / ".local/share/maple-agent-installer/prod.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"version": VERSION}))
        self.sign_feed()

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "UNCHANGED\n")
        self.assertFalse(self.staged_root.exists())

    def test_upgrade_without_an_install_runs_the_first_install(self):
        self.sign_feed()

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.staged_root.exists())

    def test_refusals_stage_nothing(self):
        refusals = {
            "unpinned key": lambda: self.sign_feed(key=self.generate_key("foreign")[0]),
            "altered manifest": self.alter_one_manifest_byte,
            "wrong trusted comment": lambda: self.sign_feed(
                comment="product=maple-agent channel=stable version=8.8.8"),
            "wrong size": self.append_one_bundle_byte,
            "wrong hash": self.flip_one_bundle_byte,
        }
        for diagnostic, refuse in refusals.items():
            with self.subTest(diagnostic=diagnostic):
                shutil.rmtree(self.home)
                self.home.mkdir()
                self.write_installed_app(self.home, "9.9.8")
                self.sign_feed()
                refuse()

                result = self.install()

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                # No complete stage: neither the marker nor a staged app.
                self.assertFalse((self.staged_root / "staged-version").exists())
                self.assertFalse((self.staged_root / "maple-agent.app").exists())
                installed = json.loads(
                    (self.home / ".local/maple-agent.app/bundle.json").read_text()
                )
                self.assertEqual(installed["version"], "9.9.8")

    def test_never_stops_or_signals_the_running_host(self):
        self.write_installed_app(self.home, "9.9.8")
        self.sign_feed()
        # Anything that could stop or signal the host, placed on PATH.
        stub_bin = self.scratch / "stub-bin"
        stub_bin.mkdir()
        touched = self.home / "host-was-touched"
        for name in ("systemctl", "maple-agent", "kill", "pkill"):
            stub = stub_bin / name
            stub.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(touched))}\n")
            stub.chmod(0o755)

        result = self.install(path=(stub_bin,))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertFalse(touched.exists())

    def alter_one_manifest_byte(self):
        envelope = json.loads(self.feed.read_text())
        envelope["manifest"] = envelope["manifest"][:-1] + " "
        self.feed.write_text(json.dumps(envelope))

    def append_one_bundle_byte(self):
        with self.bundle.open("ab") as archive:
            archive.write(b" ")

    def flip_one_bundle_byte(self):
        data = self.bundle.read_bytes()
        self.bundle.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))


@unittest.skipUnless(JQ, "jq required via KEEL_TOOLS or PATH")
class ActivateMapleTest(SignedReleaseFixture):
    """The ExecStartPre swap, in a scratch HOME."""

    def setUp(self):
        super().setUp()
        self.installed_app = self.write_installed_app(self.home, "9.9.8")

    def activate(self, path=()):
        path_entries = [str(entry) for entry in path]
        path_entries += [str(Path(JQ).parent), "/usr/bin", "/bin"]
        return subprocess.run(
            [ACTIVATE_MAPLE],
            env={"HOME": str(self.home), "PATH": ":".join(path_entries)},
            capture_output=True, text=True,
        )

    def write_stage(self, version):
        staged_app = self.staged_root / "maple-agent.app"
        staged_app.parent.mkdir(parents=True)
        (staged_app / "usr/bin").mkdir(parents=True)
        (staged_app / "bundle.json").write_bytes(self.app_descriptor(version))
        (self.staged_root / "staged-version").write_text(version + "\n")

    def installed_bundle_version(self, app=None):
        bundle = (app or self.installed_app) / "bundle.json"
        return json.loads(bundle.read_text())["version"]

    def test_recovers_an_interrupted_swap_and_leaves_incoming_and_stage_alone(self):
        # A crash between the swap's two renames: the app is at .previous,
        # the stage at .incoming, and the marker is left without its app.
        previous = self.home / ".local/maple-agent.app.previous"
        incoming = self.home / ".local/maple-agent.app.incoming"
        self.write_stage("9.9.9")
        shutil.move(self.installed_app, previous)
        shutil.move(self.staged_root / "maple-agent.app", incoming)

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restored the previous Maple Agent app after an interrupted swap",
                      result.stderr)
        self.assertEqual(self.installed_bundle_version(), "9.9.8")
        self.assertFalse(previous.exists())
        # .incoming and the marker stay for a later start or --upgrade to retry.
        self.assertEqual(self.installed_bundle_version(incoming), "9.9.9")
        self.assertEqual((self.staged_root / "staged-version").read_text(), "9.9.9\n")

    def test_a_missing_app_without_previous_still_fails(self):
        self.write_stage("9.9.9")
        shutil.rmtree(self.installed_app)

        result = self.activate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the installed Maple Agent app is missing", result.stderr)
        # The stage stays complete for the start after a reinstall.
        self.assertEqual((self.staged_root / "staged-version").read_text(), "9.9.9\n")
        self.assertEqual(
            self.installed_bundle_version(self.staged_root / "maple-agent.app"),
            "9.9.9",
        )

    def test_does_nothing_without_a_stage(self):
        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.installed_bundle_version(), "9.9.8")
        self.assertFalse((self.home / ".local/maple-agent.app.previous").exists())

    def test_ignores_an_incomplete_stage(self):
        self.write_stage("9.9.9")
        (self.staged_root / "staged-version").unlink()

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed_bundle_version(), "9.9.8")
        self.assertFalse((self.home / ".local/maple-agent.app.previous").exists())
        # The incomplete stage is left for the next upgrade run to replace.
        self.assertTrue((self.staged_root / "maple-agent.app").exists())

    def test_swaps_a_complete_stage_and_keeps_one_previous(self):
        self.write_stage("9.9.9")
        receipt_before = self.receipt.read_bytes()

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("activated Maple Agent 9.9.9", result.stdout)
        self.assertEqual(self.installed_bundle_version(), "9.9.9")
        previous = self.home / ".local/maple-agent.app.previous"
        self.assertEqual(self.installed_bundle_version(previous), "9.9.8")
        self.assertFalse(self.staged_root.exists())
        # A receipt that records no version is left byte-for-byte alone.
        self.assertEqual(self.receipt.read_bytes(), receipt_before)

        # A second swap replaces the older previous app, keeping one slot.
        self.write_stage("9.9.10")
        result = self.activate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed_bundle_version(), "9.9.10")
        self.assertEqual(self.installed_bundle_version(previous), "9.9.9")

    def test_updates_a_receipt_that_records_a_version(self):
        self.receipt.write_text(json.dumps({"version": "9.9.8"}))
        self.receipt.chmod(0o600)
        self.write_stage("9.9.9")

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.receipt.read_text())["version"], "9.9.9")
        self.assertEqual(stat.S_IMODE(self.receipt.stat().st_mode), 0o600)

    def test_refuses_and_removes_a_stage_that_is_not_newer(self):
        self.write_stage("9.9.8")

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not newer than 9.9.8", result.stderr)
        self.assertFalse(self.staged_root.exists())
        self.assertEqual(self.installed_bundle_version(), "9.9.8")
        self.assertFalse((self.home / ".local/maple-agent.app.previous").exists())

    def test_removes_a_stage_with_an_unreadable_marker(self):
        self.write_stage("9.9.9")
        (self.staged_root / "staged-version").write_text("soon\n")

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.staged_root.exists())
        self.assertEqual(self.installed_bundle_version(), "9.9.8")

    def test_an_unreadable_installed_version_swaps_nothing_and_keeps_the_stage(self):
        # The receipt carries no version and the app's descriptor is gone, so
        # the installed version can't be read; the app may still work, so the
        # start goes ahead and the stage waits for a later one.
        self.write_stage("9.9.9")
        (self.installed_app / "bundle.json").unlink()

        result = self.activate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("couldn't read the installed Maple Agent version", result.stderr)
        self.assertFalse((self.home / ".local/maple-agent.app.previous").exists())
        self.assertTrue(self.installed_app.is_dir())
        self.assertEqual(
            self.installed_bundle_version(self.staged_root / "maple-agent.app"),
            "9.9.9",
        )
        self.assertEqual((self.staged_root / "staged-version").read_text(), "9.9.9\n")

    def test_leaves_the_current_app_in_place_when_the_final_move_fails(self):
        self.write_stage("9.9.9")
        stub_bin = self.scratch / "stub-bin"
        stub_bin.mkdir()
        incoming = self.home / ".local/maple-agent.app.incoming"
        # Fail only the final move into the app path; delegate everything else.
        stub = stub_bin / "mv"
        stub.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            if [ "$1" = {shlex.quote(str(incoming))} ] && [ "$2" = {shlex.quote(str(self.installed_app))} ]; then
                echo "final move refused" >&2
                exit 1
            fi
            exec /usr/bin/mv "$@"
            """))
        stub.chmod(0o755)

        result = self.activate(path=(stub_bin,))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the current app is unchanged", result.stderr)
        self.assertEqual(self.installed_bundle_version(), "9.9.8")
        self.assertFalse((self.home / ".local/maple-agent.app.previous").exists())
        # The stage stays complete, so the next start can retry it.
        self.assertEqual((self.staged_root / "staged-version").read_text(), "9.9.9\n")
        self.assertEqual(
            self.installed_bundle_version(self.staged_root / "maple-agent.app"),
            "9.9.9",
        )


@needs_ansible
@needs_signing_tools
class MapleRoleTest(SignedReleaseFixture):
    def setUp(self):
        super().setUp()
        self.bin_dir = self.scratch / "bin"
        self.bin_dir.mkdir()
        systemctl = self.bin_dir / "systemctl"
        systemctl.write_text(SYSTEMCTL)
        systemctl.chmod(0o755)
        self.runtime_dir = self.scratch / "run"
        self.runtime_dir.mkdir()
        self.unit = self.home / ".config/systemd/user/maple-agent.service"

    def run_role(self, check_mode=False, architecture="x86_64", **overrides):
        # As with agy, execute the repository helper and omit its root-owned
        # installation. The real systemd module talks to the fixture systemctl.
        play = role_play("maple", drop_tasks=("Ensure /usr/local/libexec exists",
                                             "Install the keel-install-maple-agent helper",
                                             "Install the keel-activate-maple-agent script"))
        site = yaml.safe_load((ANSIBLE_DIR / "site.yaml").read_text())
        maple = next(role for role in site[0]["roles"] if role["role"] == "maple")
        play["tasks"] = [{"block": play["tasks"], "when": maple["when"]}]
        path = f"{self.bin_dir}:{Path(JQ).parent}:/usr/bin:/bin"
        extra = {
            "ansible_facts": {"architecture": architecture, "env": {"PATH": path}},
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_maple_runtime_dir": str(self.runtime_dir),
            "keel_maple_installer": str(INSTALL_MAPLE),
            "keel_maple_activator": str(ACTIVATE_MAPLE),
            "keel_maple_node_tools_bin": str(Path(MINISIGN).parent),
            "keel_maple_feed_url": self.feed.as_uri(),
            "keel_maple_origin": self.scratch.as_uri(),
            "keel_maple_public_keys": [self.primary_key, self.backup_key],
        }
        result = run_playbook(
            [play], dict(extra, **overrides), check_mode,
            env_overrides={"HOME": str(self.home), "PATH": path},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_passes_the_upgrade_flag_to_the_helper_only_when_asked(self):
        self.sign_feed()
        (self.runtime_dir / "bus").touch()
        calls = self.scratch / "installer-calls.jsonl"
        installer = self.bin_dir / "keel-install-recorder"
        installer.write_text(
            "#!/bin/bash\n"
            f"printf '%s\\n' \"$@\" >> {shlex.quote(str(calls))}\n"
            "echo UNCHANGED\n"
        )
        installer.chmod(0o755)

        for upgrade in (False, True):
            with self.subTest(upgrade=upgrade):
                calls.unlink(missing_ok=True)
                self.run_role(keel_maple_upgrade=upgrade,
                              keel_maple_installer=str(installer))
                arguments = calls.read_text().splitlines()
                if upgrade:
                    self.assertIn("--upgrade", arguments)
                else:
                    self.assertNotIn("--upgrade", arguments)

    def test_fresh_check_reports_install_without_a_feed_or_user_bus(self):
        result = self.run_role(check_mode=True)
        self.assertIn("Report that a real run would install Maple Agent", changed_tasks(result))
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.marker.exists())

    def test_skips_aarch64(self):
        result = self.run_role(architecture="aarch64")
        self.assertIn("Maple Agent has no Linux build for aarch64", result.stdout)
        self.assertEqual(changed_tasks(result), [])
        self.assertFalse(self.unit.exists())

    def test_disabled_role_does_nothing(self):
        result = self.run_role(keel_enable_maple=False)
        self.assertTrue(all(task.get("skipped") for _, task in task_results(result)))
        self.assertFalse(self.unit.exists())

    def test_installs_enables_and_starts_the_service_idempotently(self):
        self.sign_feed()
        (self.runtime_dir / "bus").touch()
        result = self.run_role()
        self.assertIn("Install Maple Agent from the signed stable feed", changed_tasks(result))
        self.assertTrue((self.home / "service-enabled").exists())
        self.assertTrue((self.home / "service-active").exists())
        settings = self.unit.read_text().splitlines()
        for setting in (
            f"ExecStartPre={ACTIVATE_MAPLE}",
            "ExecStart=%h/.local/bin/maple-agent host serve",
            "ExecStop=%h/.local/bin/maple-agent host stop",
            "WorkingDirectory=%h/projects",
            "Environment=NIX_REMOTE=daemon",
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
        self.feed.unlink()
        self.assertEqual(changed_tasks(self.run_role()), [])
        self.assertEqual(changed_tasks(self.run_role(check_mode=True)), [])

    def test_unpaired_host_can_fail_to_start_after_unit_is_enabled(self):
        self.sign_feed()
        (self.runtime_dir / "bus").touch()
        (self.home / "unpaired").touch()
        result = self.run_role()
        self.assertIn("host is unpaired", result.stdout)
        self.assertTrue((self.home / "service-enabled").exists())
        self.assertFalse((self.home / "service-active").exists())


if __name__ == "__main__":
    unittest.main()
