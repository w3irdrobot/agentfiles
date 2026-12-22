"""keel-paseo-install with npm and node stubbed on PATH, plus an opt-in real
install of the committed pin from the npm registry."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

from tests.test_keel_role_agents import (
    ROOT,
    ROLES_DIR,
    needs_ansible,
    run_playbook,
    sha256,
)

INSTALL_PASEO = ROLES_DIR / "paseo/files/keel-paseo-install"
PIN_DIR = ROLES_DIR / "paseo/files/paseo"
LAUNCHER_TEMPLATE = ROLES_DIR / "paseo/templates/paseo-launcher.j2"
VERSION = "0.22.2"
OTHER_VERSION = "0.21.0"
LOCKFILE_SHA256 = sha256((PIN_DIR / "package-lock.json").read_bytes())
MARKER = ".keel-installed"

# Each stub appends what it was asked to do to $STUB_LOG and fails when
# $STUB_FAIL names its step.
STUB_NPM = textwrap.dedent("""\
    #!/bin/bash
    set -euo pipefail
    echo "npm $*" >>"$STUB_LOG"
    case "$1" in
      ci)
        [[ "${STUB_FAIL:-}" != ci ]] || exit 1
        mkdir -p node_modules/@getpaseo/cli/bin node_modules/@getpaseo/server
        echo stub >node_modules/@getpaseo/cli/bin/paseo
        ;;
      audit)
        [[ "${STUB_FAIL:-}" != audit ]] || exit 1
        ;;
      *) exit 2 ;;
    esac
    """)

STUB_NODE = textwrap.dedent("""\
    #!/bin/bash
    # Only the load check runs: node -e <script> <install dir>.
    set -euo pipefail
    [[ "$1" == -e ]] || exit 2
    echo "node load-check in $3: $(ls -A "$3" | tr '\\n' ' ')" >>"$STUB_LOG"
    [[ "${STUB_FAIL:-}" != load ]] || exit 1
    """)


def write_exec(path, text):
    path.write_text(text)
    path.chmod(0o755)


class PaseoInstallTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        self.home.mkdir()
        self.node_bin = scratch / "node/bin"
        self.node_bin.mkdir(parents=True)
        write_exec(self.node_bin / "npm", STUB_NPM)
        write_exec(self.node_bin / "node", STUB_NODE)
        self.log = scratch / "stub.log"
        self.paseo_root = self.home / ".local/share/paseo"
        self.versions = self.paseo_root / "versions"
        self.staging = self.paseo_root / "staging"
        self.version_dir = self.versions / VERSION

    def install(self, fail_step=None):
        command = [str(INSTALL_PASEO),
                   "--pin-dir", str(PIN_DIR),
                   "--versions-dir", str(self.versions),
                   "--node-bin", str(self.node_bin),
                   "--version", VERSION,
                   "--lockfile-sha256", LOCKFILE_SHA256]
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

    def test_success_installs_the_version_and_writes_the_marker(self):
        self.install_ok()

        self.assertTrue((self.version_dir / "node_modules/@getpaseo/cli/bin/paseo").is_file())
        self.assertEqual((self.version_dir / ".npmrc").read_text(), "ignore-scripts=true\n")
        self.assertEqual((self.version_dir / MARKER).read_text(), f"{LOCKFILE_SHA256}\n")
        self.assertEqual((self.version_dir / "package-lock.json").read_bytes(),
                         (PIN_DIR / "package-lock.json").read_bytes())
        self.assertFalse(self.staging.exists())

    def test_runs_npm_ci_without_scripts_then_audit_then_load_check(self):
        self.install_ok()

        calls = self.stub_calls()
        self.assertEqual(calls[0], "npm ci --ignore-scripts")
        self.assertEqual(calls[1], "npm audit signatures")
        self.assertTrue(calls[2].startswith(f"node load-check in {self.staging}/{VERSION}."))

    def test_marker_is_absent_until_the_checks_pass(self):
        self.install_ok()

        load_check = self.stub_calls()[2]
        self.assertNotIn(MARKER, load_check)

    def test_each_failing_step_leaves_versions_untouched(self):
        for step in ("ci", "audit", "load"):
            with self.subTest(step):
                other = self.add_installed_version(OTHER_VERSION)

                result = self.install(fail_step=step)

                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.version_dir.exists())
                self.assertFalse(self.staging.exists())
                self.assertEqual((other / MARKER).read_text(), "old-lockfile-hash\n")
                self.assertTrue((other / "node_modules").is_dir())

    def test_failure_keeps_an_existing_install_of_the_same_version(self):
        self.add_installed_version(VERSION)

        result = self.install(fail_step="audit")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.version_dir / MARKER).read_text(), "old-lockfile-hash\n")

    def test_removes_stale_staging_from_an_interrupted_run(self):
        stale = self.staging / f"{VERSION}.abc123"
        stale.mkdir(parents=True)
        (stale / "half-installed").touch()

        self.install_ok()

        self.assertFalse(self.staging.exists())

    def test_replaces_an_existing_install_of_the_same_version(self):
        old = self.add_installed_version(VERSION)
        (old / "from-the-old-install").touch()

        self.install_ok()

        self.assertFalse((self.version_dir / "from-the-old-install").exists())
        self.assertEqual((self.version_dir / MARKER).read_text(), f"{LOCKFILE_SHA256}\n")
        load_check = self.stub_calls()[2]
        self.assertNotIn(MARKER, load_check)

    def test_leaves_other_versions_alone(self):
        other = self.add_installed_version(OTHER_VERSION)

        self.install_ok()

        self.assertEqual((other / MARKER).read_text(), "old-lockfile-hash\n")

    def test_missing_argument_is_a_usage_error(self):
        result = subprocess.run([str(INSTALL_PASEO), "--pin-dir", str(PIN_DIR)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: keel-paseo-install", result.stderr)


@unittest.skipUnless(os.environ.get("KEEL_PASEO_NPM_E2E") == "1",
                     "set KEEL_PASEO_NPM_E2E=1 to install Paseo from the npm registry")
@needs_ansible
class RealPaseoInstallTest(unittest.TestCase):
    """The committed pin installed for real with keel-node's Node and npm,
    then run through a launcher rendered from the role's template."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scratch = Path(temp.name)
        self.home = scratch / "home"
        self.home.mkdir()
        self.node_link = scratch / "node"
        self.versions = scratch / "paseo/versions"
        self.launcher = scratch / "paseo-launcher"

    def build_node(self):
        nix = shutil.which("nix")
        self.assertIsNotNone(nix, "nix is needed to build keel-node")
        subprocess.run([nix, "build", f"{ROOT}#keel-node", "--out-link", str(self.node_link)],
                       check=True)

    def render_launcher(self):
        play = [{
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": [{"ansible.builtin.template": {
                "src": str(LAUNCHER_TEMPLATE), "dest": str(self.launcher), "mode": "0755"}}],
        }]
        extra = {
            "keel_node_out_link": str(self.node_link),
            "keel_paseo_versions_dir": str(self.versions),
            "keel_paseo_version": VERSION,
        }
        result = run_playbook(play, extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_installs_the_pin_and_runs_it_through_the_launcher(self):
        self.build_node()

        result = subprocess.run(
            [str(INSTALL_PASEO),
             "--pin-dir", str(PIN_DIR),
             "--versions-dir", str(self.versions),
             "--node-bin", str(self.node_link / "bin"),
             "--version", VERSION,
             "--lockfile-sha256", LOCKFILE_SHA256],
            env=dict(os.environ, HOME=str(self.home)), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "CHANGED\n")
        self.assertEqual((self.versions / VERSION / MARKER).read_text(), f"{LOCKFILE_SHA256}\n")

        self.render_launcher()
        version = subprocess.run([str(self.launcher), "--version"], env={"PATH": "/usr/bin:/bin"},
                                 capture_output=True, text=True)
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertEqual(version.stdout.strip(), VERSION)


if __name__ == "__main__":
    unittest.main()
