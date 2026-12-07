"""The fstab the base role writes must not mount under the home.

systemd's fstab generator follows symlinks when it turns /etc/fstab into
mount units, and the execution user owns every directory under their home:
a mount point like ~/.local/share/containers can be redirected onto /etc by
renaming a parent directory. This test writes the fstab with the real mount
module — the same module, arguments, and subvolume data the role's disk
tasks use, read straight from the role — replaces the home's parent
directories with symlinks to /etc, and feeds the result to the real
systemd-fstab-generator. No unit it writes may mount anywhere except the
data mount points (/srv/agent-data/* and /nix).

The generator comes from the host, not the pinned tools (Nix has no reason
to ship it); a host whose generator predates SYSTEMD_FSTAB support reads
the host's real /etc/fstab instead, so the class skips there rather than
test the wrong input.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel" / "ansible" / "roles"
BASE_DEFAULTS = ROLES / "base" / "defaults" / "main.yml"
DISK_TASKS = ROLES / "base" / "tasks" / "disk.yml"

GENERATOR_PATHS = (
    "/usr/lib/systemd/system-generators/systemd-fstab-generator",
    "/lib/systemd/system-generators/systemd-fstab-generator",
    "/usr/lib/systemd/systemd-fstab-generator",
    "/lib/systemd/systemd-fstab-generator",
)
UUID = "11111111-2222-4333-8444-555555555555"


def find_ansible_playbook():
    override = os.environ.get("ANSIBLE_PLAYBOOK")
    if override:
        return override
    tools = Path(os.environ.get(
        "KEEL_TOOLS", str(Path.home() / ".local/state/keel/tools")))
    candidate = tools / "bin" / "ansible-playbook"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ansible-playbook")


def find_generator():
    override = os.environ.get("SYSTEMD_FSTAB_GENERATOR")
    if override:
        return override
    for path in GENERATOR_PATHS:
        if Path(path).exists():
            return path
    return shutil.which("systemd-fstab-generator")


def render_subvolumes(home, top_mount):
    """The role's subvolume list with its two path templates rendered.

    The defaults reference keel_data_top_mount and keel_execution_user_home,
    which are defined in the same file; substitute the scratch paths the
    way the base role itself resolves them.
    """
    defaults = yaml.safe_load(BASE_DEFAULTS.read_text(encoding="utf-8"))
    subvolumes = []
    for raw in defaults["keel_subvolumes"]:
        entry = dict(raw)
        for key in ("path", "home"):
            if key not in entry:
                continue
            value = entry[key].replace(
                "{{ keel_data_top_mount }}", top_mount).replace(
                "{{ keel_execution_user_home }}", home)
            assert "{{" not in value, f"unrendered template in {key}: {value}"
            entry[key] = value
        subvolumes.append(entry)
    return subvolumes


def mount_tasks():
    """The role's mount tasks, rewritten to write a scratch fstab.

    State becomes present so the module writes fstab entries without
    mounting (the test is not root); the fstab argument points those writes
    at the scratch file. Everything else — src, fstype, opts, loops — is
    the role's own.
    """
    tasks = []
    for task in yaml.safe_load(DISK_TASKS.read_text(encoding="utf-8")):
        if not isinstance(task, dict) or "ansible.posix.mount" not in task:
            continue
        rewritten = dict(task)
        mount = dict(task["ansible.posix.mount"])
        mount["state"] = "present"
        mount["fstab"] = "{{ keel_fstab }}"
        del rewritten["ansible.posix.mount"]
        rewritten["ansible.posix.mount"] = mount
        tasks.append(rewritten)
    return tasks


class LayoutTest(unittest.TestCase):
    """Static checks on the role's own mount layout; no tools needed."""

    def test_no_subvolume_mounts_under_the_execution_users_home(self):
        subvolumes = render_subvolumes("/home/w3irdrobot", "/srv/agent-data")
        mounts = [entry["path"] for entry in subvolumes]
        self.assertEqual(mounts, [
            "/srv/agent-data/projects",
            "/srv/agent-data/cache",
            "/srv/agent-data/cargo",
            "/nix",
            "/srv/agent-data/containers",
        ])
        for entry in subvolumes:
            self.assertFalse(
                entry["path"].startswith("/home/"),
                f"{entry['path']} mounts under the execution user's home")
            if "home" in entry:
                self.assertTrue(
                    entry["home"].startswith("/home/w3irdrobot/"),
                    f"{entry['home']} is not a home path")


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
@unittest.skipUnless(find_generator(), "systemd-fstab-generator not available")
class FstabGeneratorTest(unittest.TestCase):
    """The generated fstab through the real systemd-fstab-generator."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.home = self.tmpdir / "home"
        self.home.mkdir()
        self.top_mount = self.tmpdir / "srv" / "agent-data"
        self.top_mount.mkdir(parents=True)
        self.subvolumes = render_subvolumes(str(self.home), str(self.top_mount))
        for entry in self.subvolumes:
            Path(entry["path"]).mkdir(parents=True, exist_ok=True)
        self.skip_unless_generator_honors_systemd_fstab()

    def skip_unless_generator_honors_systemd_fstab(self):
        """Skip when the host generator predates SYSTEMD_FSTAB support.

        An older generator reads the host's real /etc/fstab instead of the
        scratch file, so its output says nothing about the role.
        """
        empty = self.tmpdir / "empty.fstab"
        empty.write_text("", encoding="utf-8")
        if self.generated_mount_points(empty):
            self.skipTest(
                "systemd-fstab-generator ignores SYSTEMD_FSTAB (systemd "
                "older than 256); it would read this host's /etc/fstab")

    def generated_mount_points(self, fstab):
        """Run the generator on fstab; return its mount units' Where= paths."""
        out = [self.tmpdir / f"out{number}" for number in (1, 2, 3)]
        for directory in out:
            directory.mkdir(exist_ok=True)
        env = os.environ.copy()
        env["SYSTEMD_FSTAB"] = str(fstab)
        result = subprocess.run(
            [find_generator(), *(str(directory) for directory in out)],
            env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        mount_points = []
        for directory in out:
            for unit in directory.rglob("*.mount"):
                for line in unit.read_text(encoding="utf-8").splitlines():
                    if line.startswith("Where="):
                        mount_points.append(line[len("Where="):])
        # The same unit can land in more than one output directory; the
        # set of mount points is what the tests assert on.
        return sorted(set(mount_points))

    def run_playbook(self, extra_vars):
        scenario = self.tmpdir / "scenario.yml"
        playbook = [{
            "name": "Render the fstab the base role writes",
            "hosts": "localhost",
            "gather_facts": False,
            "tasks": mount_tasks(),
        }]
        scenario.write_text(yaml.safe_dump(playbook), encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        env = os.environ.copy()
        env["ANSIBLE_CONFIG"] = str(cfg)
        return subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "-e", yaml.safe_dump(extra_vars, default_flow_style=True),
             str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def write_fstab(self, mounts):
        fstab = self.tmpdir / "fstab"
        lines = [f"UUID={UUID} {path} btrfs defaults,nofail 0 0"
                 for path in mounts]
        fstab.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return fstab

    def plant_hostile_home(self):
        """A parent directory the execution user renamed into a symlink.

        This is the exact redirect the mount layout must not depend on;
        with mounts under /srv the generator never has a reason to follow
        it, and the control test proves it would.
        """
        (self.home / ".local").mkdir()
        (self.home / ".local" / "share").symlink_to("/etc")

    def test_the_role_fstab_mounts_only_under_agent_data_and_nix(self):
        self.plant_hostile_home()

        extra_vars = {
            "keel_fstab": str(self.tmpdir / "gen.fstab"),
            "keel_data_uuid": UUID,
            "keel_data_top_mount": str(self.top_mount),
            "keel_subvolumes": self.subvolumes,
        }
        result = self.run_playbook(extra_vars)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        written = (self.tmpdir / "gen.fstab").read_text(encoding="utf-8")
        expected_paths = [str(self.top_mount)] + [
            entry["path"] for entry in self.subvolumes]
        for path in expected_paths:
            self.assertIn(f"{UUID} {path} btrfs", written)

        mount_points = self.generated_mount_points(self.tmpdir / "gen.fstab")
        self.assertEqual(sorted(mount_points), sorted(expected_paths))
        for where in mount_points:
            self.assertTrue(
                where == str(self.top_mount)
                or where.startswith(str(self.top_mount) + "/")
                or where == "/nix",
                f"a unit mounts at {where}, outside the data mount points")

    def test_a_mount_point_under_the_home_would_be_redirected_to_etc(self):
        # The control: the same generator, the same planted symlink, and a
        # fstab that still mounts under the home (the old layout). The
        # generator follows the symlink — exactly what the main test
        # forbids — so this proves the setup catches a regression.
        self.plant_hostile_home()

        fstab = self.write_fstab([
            str(self.top_mount),
            str(self.home / ".local" / "share" / "containers"),
        ])
        mount_points = self.generated_mount_points(fstab)
        self.assertIn("/etc/containers", mount_points)


if __name__ == "__main__":
    unittest.main()
