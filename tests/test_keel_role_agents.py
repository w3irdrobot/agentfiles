"""Behavior tests for the claude, codex, and agy roles.

The playbook tests run the real pinned ansible-playbook (via KEEL_TOOLS or
PATH) as the current user against a temporary home: become is stripped, Nix is
a stub behind the nix role's real keel-nix-build-link, and agy downloads a
fixture archive over file://. keel-install-agy itself runs directly against
fixture archives.
"""

import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLES_DIR = ANSIBLE_DIR / "roles"
AGENT_ROLES = ("claude", "codex", "agy")
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"
BUILD_LINK = ROLES_DIR / "nix" / "files" / "keel-nix-build-link"
INSTALL_AGY = ROLES_DIR / "agy" / "files" / "keel-install-agy"

AGY_VERSION = "9.9.9"
AGY_BINARY = b"#!/bin/sh\necho fixture antigravity\n"
SHA512_HEX_LENGTH = 128
SHA256_HEX_LENGTH = 64


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")
needs_ansible = unittest.skipUnless(
    REAL_ANSIBLE_PLAYBOOK, "ansible-playbook not available via KEEL_TOOLS or PATH")


def load_role_yaml(role, relative_path):
    with open(ROLES_DIR / role / relative_path) as handle:
        return yaml.safe_load(handle)


def sha512(data):
    return hashlib.sha512(data).hexdigest()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def regular_member(name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o755
    return info, data


def symlink_member(name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    return info, None


def hardlink_member(name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE
    info.linkname = target
    return info, None


def make_archive(members):
    """A gzipped tarball holding the given (TarInfo, data) members."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for info, data in members:
            archive.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


GOOD_ARCHIVE = make_archive([regular_member("antigravity", AGY_BINARY)])


def fixture_release(archive_path, archive_bytes=GOOD_ARCHIVE):
    """A keel_agy_releases entry pinning archive_path's real digests."""
    return {
        "url": archive_path.as_uri(),
        "sha512": sha512(archive_bytes),
        "sha256": sha256(archive_bytes),
        "binary_sha256": sha256(AGY_BINARY),
    }


class InstallAgyTest(unittest.TestCase):
    """keel-install-agy against fixture archives served over file://."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        self.archive = Path(tmp.name) / "agy.tar.gz"
        self.archive.write_bytes(GOOD_ARCHIVE)
        self.agy_root = self.home / ".local/share/agy"
        self.version_dir = self.agy_root / "versions" / AGY_VERSION

    def install(self, release):
        command = [str(INSTALL_AGY), "--version", AGY_VERSION,
                   "--url", release["url"],
                   "--sha512", release["sha512"],
                   "--sha256", release["sha256"],
                   "--binary-sha256", release["binary_sha256"]]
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
        self.assertFalse(self.version_dir.exists())
        self.assert_no_staging_left()

    def assert_no_staging_left(self):
        leftovers = [path.name for path in self.agy_root.glob(".staging.*")]
        self.assertEqual(leftovers, [])

    def test_valid_archive_installs_the_binary_and_prints_changed(self):
        self.assert_installs(fixture_release(self.archive))
        binary = self.version_dir / "agy"
        self.assertEqual(binary.read_bytes(), AGY_BINARY)
        self.assertEqual(binary.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.version_dir.stat().st_mode & 0o777, 0o755)
        self.assert_no_staging_left()

    def test_install_records_provenance(self):
        release = fixture_release(self.archive)
        self.assert_installs(release)
        provenance = json.loads((self.version_dir / "provenance.json").read_text())
        self.assertEqual(provenance, {
            "version": AGY_VERSION,
            "url": release["url"],
            "archive_sha512": release["sha512"],
            "archive_sha256": release["sha256"],
            "binary_sha256": release["binary_sha256"],
        })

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
        binary = self.version_dir / "agy"
        binary.chmod(0o644)
        self.archive.unlink()

        self.assert_installs(release)
        self.assertEqual(binary.stat().st_mode & 0o777, 0o755)
        self.assertEqual(binary.read_bytes(), AGY_BINARY)

    def test_installed_binary_with_the_wrong_hash_is_replaced(self):
        release = fixture_release(self.archive)
        self.assert_installs(release)
        (self.version_dir / "agy").write_bytes(b"tampered")

        self.assert_installs(release)
        self.assertEqual((self.version_dir / "agy").read_bytes(), AGY_BINARY)

    def test_sha512_mismatch_installs_nothing(self):
        release = fixture_release(self.archive)
        release["sha512"] = "0" * SHA512_HEX_LENGTH
        self.assert_rejected(release, "SHA-512 does not match")

    def test_sha256_mismatch_installs_nothing(self):
        release = fixture_release(self.archive)
        release["sha256"] = "0" * SHA256_HEX_LENGTH
        self.assert_rejected(release, "SHA-256 does not match")

    def test_binary_hash_mismatch_installs_nothing(self):
        release = fixture_release(self.archive)
        release["binary_sha256"] = "0" * SHA256_HEX_LENGTH
        self.assert_rejected(release, "extracted binary SHA-256 does not match")

    # (label, archive members, expected error). Each archive is pinned with
    # its own correct digests, so only the content check can reject it.
    UNSAFE_ARCHIVES = [
        ("extra entry",
         [regular_member("antigravity", AGY_BINARY), regular_member("extra", b"x")],
         "must hold only"),
        ("differently named entry",
         [regular_member("agy", AGY_BINARY)],
         "must hold only"),
        ("path traversal",
         [regular_member("../antigravity", AGY_BINARY)],
         "must hold only"),
        ("absolute path",
         [regular_member("/tmp/antigravity", AGY_BINARY)],
         "must hold only"),
        ("symlink",
         [symlink_member("antigravity", "/bin/sh")],
         "is not a regular file"),
        ("hard link",
         [hardlink_member("antigravity", "/bin/sh")],
         "is not a regular file"),
    ]

    def test_unsafe_archives_install_nothing(self):
        for label, members, message in self.UNSAFE_ARCHIVES:
            with self.subTest(label):
                archive_bytes = make_archive(members)
                self.archive.write_bytes(archive_bytes)
                self.assert_rejected(fixture_release(self.archive, archive_bytes),
                                     message)


class AgyPinTest(unittest.TestCase):
    """The shipped defaults pin a complete release for each architecture."""

    def setUp(self):
        self.defaults = load_role_yaml("agy", "defaults/main.yaml")

    def test_version_is_exact(self):
        self.assertRegex(self.defaults["keel_agy_version"], r"^\d+\.\d+\.\d+$")

    def test_each_architecture_pins_url_and_all_three_digests(self):
        version = self.defaults["keel_agy_version"]
        releases = self.defaults["keel_agy_releases"]
        self.assertEqual(sorted(releases), ["aarch64", "x86_64"])
        for architecture, release in releases.items():
            with self.subTest(architecture):
                self.assertTrue(release["url"].startswith(
                    "https://storage.googleapis.com/antigravity-public/antigravity-cli/"
                    f"{version}-"))
                self.assertRegex(release["sha512"], rf"^[0-9a-f]{{{SHA512_HEX_LENGTH}}}$")
                self.assertRegex(release["sha256"], rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$")
                self.assertRegex(release["binary_sha256"],
                                 rf"^[0-9a-f]{{{SHA256_HEX_LENGTH}}}$")


class NoLoginTest(unittest.TestCase):
    """Sign-in stays manual: the roles never start a login or agy's installer."""

    FORBIDDEN = re.compile(r"auth\s+login|codex\s+login|agy\s+install\b|--login")

    def test_roles_never_run_an_interactive_login(self):
        for role in AGENT_ROLES:
            for path in sorted((ROLES_DIR / role).rglob("*")):
                if path.is_file():
                    with self.subTest(str(path.relative_to(ROOT))):
                        self.assertIsNone(self.FORBIDDEN.search(path.read_text()))


def run_playbook(play, extra_vars, check_mode=False, env_overrides=None):
    with tempfile.TemporaryDirectory() as tmp:
        playbook = Path(tmp) / "play.yaml"
        playbook.write_text(yaml.safe_dump(play))
        vars_file = Path(tmp) / "vars.json"
        vars_file.write_text(json.dumps(extra_vars))
        command = [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local",
                   "-e", f"@{vars_file}"]
        if check_mode:
            command.append("--check")
        command.append(str(playbook))
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"),
                   ANSIBLE_STDOUT_CALLBACK="json")
        env.update(env_overrides or {})
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                              text=True)


@needs_ansible
class SyntaxCheckTest(unittest.TestCase):
    def test_agent_roles_pass_syntax_check(self):
        play = [{"hosts": "all", "become": True,
                 "roles": [{"role": role} for role in AGENT_ROLES]}]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "agents.yaml"
            playbook.write_text(yaml.safe_dump(play))
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", str(FIXTURE_INVENTORY),
                 "--syntax-check", str(playbook)],
                cwd=ROOT, env=dict(os.environ,
                                   ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg")),
                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


@needs_ansible
class AgyWrapperTest(unittest.TestCase):
    """The rendered ~/.local/bin/agy, run against a stub pinned binary."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.wrapper = Path(tmp.name) / "agy"
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": [{
            "ansible.builtin.template": {
                "src": str(ROLES_DIR / "agy/templates/agy-wrapper.sh.j2"),
                "dest": str(self.wrapper),
                "mode": "0755",
            }}]}]
        result = run_playbook(play, {"keel_agy_version": AGY_VERSION})
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

        binary = self.home / ".local/share/agy/versions" / AGY_VERSION / "agy"
        binary.parent.mkdir(parents=True)
        binary.write_text(textwrap.dedent("""\
            #!/bin/bash
            printf 'auto-update-disabled=%s\\n' "$AGY_CLI_DISABLE_AUTO_UPDATE"
            printf 'arg=%s\\n' "$@"
            """))
        binary.chmod(0o755)

    def run_wrapper(self, *args):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        result = subprocess.run([str(self.wrapper), *args], env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return result.stdout.splitlines()

    def test_exports_auto_update_disabled(self):
        self.assertEqual(self.run_wrapper()[0], "auto-update-disabled=true")

    def test_passes_arguments_through_intact(self):
        lines = self.run_wrapper("acp", "two words", "", "--flag=$HOME")
        self.assertEqual(lines[1:], ["arg=acp", "arg=two words", "arg=",
                                     "arg=--flag=$HOME"])


BLOCK_SECTIONS = ("block", "rescue", "always")


def without_become(tasks):
    """The tasks with become removed, inside blocks too."""
    stripped = []
    for task in tasks:
        task = {key: value for key, value in task.items()
                if key not in ("become", "become_user")}
        for section in BLOCK_SECTIONS:
            if section in task:
                task[section] = without_become(task[section])
        stripped.append(task)
    return stripped


def without_tasks(tasks, names):
    """The tasks with the named ones dropped, inside blocks too."""
    kept = []
    for task in tasks:
        if task.get("name") in names:
            continue
        for section in BLOCK_SECTIONS:
            if section in task:
                task = dict(task, **{section: without_tasks(task[section], names)})
        kept.append(task)
    return kept


def with_role_templates(tasks, role):
    """The tasks with template sources made absolute, since they no longer run
    from inside the role."""
    resolved = []
    for task in tasks:
        template = task.get("ansible.builtin.template")
        if template:
            source = str(ROLES_DIR / role / "templates" / template["src"])
            task = dict(task, **{"ansible.builtin.template": dict(template, src=source)})
        for section in BLOCK_SECTIONS:
            if section in task:
                task = dict(task, **{section: with_role_templates(task[section], role)})
        resolved.append(task)
    return resolved


def find_task(tasks, name):
    """The task or block called name, searching inside blocks."""
    for task in tasks:
        if task.get("name") == name:
            return task
        for section in BLOCK_SECTIONS:
            found = find_task(task.get(section, ()), name)
            if found:
                return found
    return None


def ssh_exec_lines(tasks, extra_vars, check_mode=False, env_overrides=None):
    """The SSH command lines Ansible builds to run tasks on a node.

    A stub SSH executable fails every connection, and -vvvv logs each
    command line it would have run, so nothing reaches a real host.
    """
    play = [{"hosts": "all", "gather_facts": False, "tasks": tasks}]
    with tempfile.TemporaryDirectory() as tmp:
        playbook = Path(tmp) / "play.yaml"
        playbook.write_text(yaml.safe_dump(play))
        vars_file = Path(tmp) / "vars.json"
        vars_file.write_text(json.dumps(
            {**extra_vars, "ansible_ssh_executable": "/bin/false"}))
        command = [str(REAL_ANSIBLE_PLAYBOOK), "-vvvv", "-i", "node.invalid,",
                   "-c", "ssh", "-e", f"@{vars_file}", str(playbook)]
        if check_mode:
            command.append("--check")
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"),
                   ANSIBLE_PIPELINING="1")
        env.update(env_overrides or {})
        result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                text=True)
    return [line for line in (result.stdout + result.stderr).splitlines()
            if "SSH: EXEC" in line]


def role_play(role, drop_tasks=()):
    tasks = without_become(load_role_yaml(role, "tasks/main.yaml"))
    tasks = with_role_templates(tasks, role)
    return {
        "hosts": "localhost",
        "gather_facts": False,
        "vars_files": [str(ROLES_DIR / role / "defaults/main.yaml"),
                       str(ROLES_DIR / role / "vars/main.yaml")],
        "tasks": without_tasks(tasks, drop_tasks),
    }


def task_results(result):
    """[(task name, localhost result)] from the json callback's output."""
    report = json.loads(result.stdout)
    return [(task["task"]["name"], task["hosts"]["localhost"])
            for play in report["plays"] for task in play["tasks"]]


def changed_tasks(result):
    return [name for name, outcome in task_results(result) if outcome.get("changed")]


STUB_NIX = textwrap.dedent("""\
    #!/bin/bash
    # Stands in for `nix build <flake>#<attr> --out-link <link>`: links the
    # out-link to a fake store path holding that package's executables.
    set -euo pipefail
    attr="${2#*#}"
    out_link="$4"
    store="${STUB_NIX_STORE}/${attr}"
    mkdir -p "${store}/bin"
    case "$attr" in
      keel-claude-code) names=(claude) ;;
      keel-codex) names=(codex codex-code-mode-host) ;;
    esac
    for name in "${names[@]}"; do
      printf '#!/bin/sh\\necho %s\\n' "$name" >"${store}/bin/${name}"
      chmod 0755 "${store}/bin/${name}"
    done
    ln -sfn "$store" "$out_link"
    """)


@needs_ansible
class RoleRunTest(unittest.TestCase):
    """Each role on a fresh home: --check, a real run, and a rerun.

    The helper-install tasks that write root-owned files under
    /usr/local/libexec are dropped; the roles call the repository's helpers.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp = Path(tmp.name)
        self.home = tmp / "home"
        (self.home / ".local/state/keel/flake").mkdir(parents=True)
        stub_bin = tmp / "stub-bin"
        stub_bin.mkdir()
        (stub_bin / "nix").write_text(STUB_NIX)
        (stub_bin / "nix").chmod(0o755)
        store = tmp / "store"
        store.mkdir()
        # become_user would give the helpers the exec user's HOME; with become
        # stripped, HOME has to point at the temporary home instead.
        self.env = {"HOME": str(self.home),
                    "PATH": f"{stub_bin}:{os.environ['PATH']}",
                    "STUB_NIX_STORE": str(store)}
        archive = tmp / "agy.tar.gz"
        archive.write_bytes(GOOD_ARCHIVE)
        self.extra_vars = {
            "keel_exec_user": getpass.getuser(),
            "keel_exec_home": str(self.home),
            "keel_nix_build_link": str(BUILD_LINK),
            "keel_agy_installer": str(INSTALL_AGY),
            "keel_agy_version": AGY_VERSION,
            "keel_agy_releases": {"x86_64": fixture_release(archive)},
            "keel_agy_arch": "x86_64",
        }

    def run_role(self, role, check_mode=False, **overrides):
        play = role_play(role, drop_tasks=("Ensure /usr/local/libexec exists",
                                           "Install the keel-install-agy helper"))
        return run_playbook([play], dict(self.extra_vars, **overrides),
                            check_mode, self.env)

    def run_role_ok(self, role, check_mode=False, **overrides):
        result = self.run_role(role, check_mode, **overrides)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        return result

    def assert_links(self, expected):
        for name, target in expected.items():
            link = self.home / ".local/bin" / name
            self.assertEqual(os.readlink(link), target, name)
            self.assertTrue(link.exists(), f"{name} does not resolve")

    def test_check_on_a_fresh_node_changes_nothing(self):
        for role in AGENT_ROLES:
            with self.subTest(role):
                self.run_role_ok(role, check_mode=True)
                self.assertFalse((self.home / ".local/bin").exists())
                self.assertFalse((self.home / ".local/share").exists())

    def test_check_reports_the_agy_install_a_real_run_would_make(self):
        result = self.run_role_ok("agy", check_mode=True)
        self.assertIn("Report that a real run would install agy",
                      changed_tasks(result))

    def test_claude_links_through_its_out_link_and_rerun_changes_nothing(self):
        self.assertIn("Build claude-code", changed_tasks(self.run_role_ok("claude")))
        out_link = self.home / ".local/state/keel/claude-code"
        self.assert_links({"claude": f"{out_link}/bin/claude"})

        self.assertEqual(changed_tasks(self.run_role_ok("claude")), [])
        self.assertEqual(changed_tasks(self.run_role_ok("claude", check_mode=True)), [])

    def test_codex_links_its_helpers_and_rerun_changes_nothing(self):
        self.assertIn("Build codex", changed_tasks(self.run_role_ok("codex")))
        out_link = self.home / ".local/state/keel/codex"
        self.assert_links({
            "codex": f"{out_link}/bin/codex",
            "codex-code-mode-host": f"{out_link}/bin/codex-code-mode-host",
        })

        self.assertEqual(changed_tasks(self.run_role_ok("codex")), [])
        self.assertEqual(changed_tasks(self.run_role_ok("codex", check_mode=True)), [])

    def test_agy_installs_its_wrapper_and_rerun_changes_nothing(self):
        changed = changed_tasks(self.run_role_ok("agy"))
        self.assertIn("Install the pinned agy release", changed)
        self.assertIn("Install the agy wrapper", changed)
        binary = self.home / ".local/share/agy/versions" / AGY_VERSION / "agy"
        self.assertEqual(binary.read_bytes(), AGY_BINARY)
        wrapper = self.home / ".local/bin/agy"
        self.assertIn(f"/versions/{AGY_VERSION}/agy", wrapper.read_text())
        self.assertEqual(wrapper.stat().st_mode & 0o777, 0o755)

        self.assertEqual(changed_tasks(self.run_role_ok("agy")), [])
        self.assertEqual(changed_tasks(self.run_role_ok("agy", check_mode=True)), [])

    def test_agy_fails_clearly_on_an_unpinned_architecture(self):
        for check_mode in (True, False):
            with self.subTest(check_mode=check_mode):
                result = self.run_role("agy", check_mode,
                                       keel_agy_arch="riscv64")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("No agy 9.9.9 release is pinned for riscv64",
                              result.stdout)
                self.assertFalse((self.home / ".local/share/agy").exists())

    def test_disabled_roles_do_nothing(self):
        toggles = {"claude": "keel_enable_claude", "codex": "keel_enable_codex",
                   "agy": "keel_enable_agy"}
        for role, toggle in toggles.items():
            with self.subTest(role):
                result = self.run_role_ok(role, **{toggle: False})
                outcomes = [outcome for _, outcome in task_results(result)]
                self.assertTrue(all(outcome.get("skipped") for outcome in outcomes))
                self.assertFalse((self.home / ".local/bin").exists())


if __name__ == "__main__":
    unittest.main()
