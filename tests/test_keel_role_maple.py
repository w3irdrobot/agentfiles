"""Signed Maple release fixtures and Ansible user-service tests."""

import getpass
import json
import os
from pathlib import Path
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
MINISIGN = real_tool("minisign")
JQ = real_tool("jq")
needs_signing_tools = unittest.skipUnless(
    MINISIGN and JQ, "minisign and jq required via KEEL_TOOLS or PATH"
)
VERSION = "9.9.9"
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
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.home = self.scratch / "home"
        self.home.mkdir()
        self.marker = self.home / "installer-ran"
        self.receipt = self.home / ".local/share/maple-agent-installer/prod.json"
        self.feed = self.scratch / "latest.json"
        self.manifest = self.scratch / "manifest.json"
        self.bundle = self.scratch / BUNDLE_PATH.lstrip("/")
        self.bundle.parent.mkdir(parents=True)
        member = regular_member("maple-agent.app/install.sh", INSTALL_SCRIPT.encode())
        bundle_bytes = make_archive([member])
        self.bundle.write_bytes(bundle_bytes)
        self.release = {
            "format": "maple-agent-update-v2",
            "product": "maple-agent",
            "channel": "stable",
            "version": VERSION,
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
                                             "Install the keel-install-maple-agent helper"))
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
