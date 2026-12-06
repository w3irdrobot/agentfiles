"""The base role must resolve an EBS volume ID to the right device.

Drives the real resolver tasks (roles/base/tasks/data_volume.yml) through
the pinned ansible-playbook, with a stub /dev/disk/by-id directory standing
in for udev's links: the links systemd's persistent-storage rules create on
a Nitro node, plus the decoys the resolver must not pick — a partition link,
another volume's link, and a same-device link with the namespace suffix.

The volume IDs come from the recorded OpenTofu output fixture, so the tests
cover the whole chain: tofu output → keel-configure → role vars → glob. The
last link in that chain is replayed for real: keel-configure's actual
vars.json payload runs through the whole base role in a throwaway Fedora
container, where the disk setup must be reached on the resolved device —
extra vars outrank set_fact, so a resolver writing keel_data_device would be
shadowed by the payload's empty value and silently skip the disk setup.

Real Nitro naming is unverified until a live node; the link names here
follow the udev rule's source (see data_volume.yml).
"""

import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

# The test modules live beside this one, not in a package; unittest discovery
# runs them as top-level modules, and so does this import.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_keel_configure  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel/ansible/roles"
ANSIBLE_TESTS = REPO / "keel/ansible/tests"
FIXTURE = REPO / "tests/fixtures/keel-tofu-output.json"
MODEL = "Amazon_Elastic_Block_Store"
ROLE_TEST_IMAGE = "localhost/keel-role-test:fedora-43"

SCENARIO = """\
- name: Resolve the data volume
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Apply the data volume tasks
      ansible.builtin.import_role:
        name: base
        tasks_from: data_volume.yml
      vars:
        keel_data_volume_id: "{{ volume_id }}"
        keel_disk_by_id: "{{ by_id }}"
    - name: Report the resolved device
      ansible.builtin.debug:
        msg: "device={{ keel_resolved_data_device }}"
"""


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


def find_podman():
    return shutil.which("podman")


def fixture_volume_id():
    """The recorded volume ID of builder-1, straight from the fixture."""
    outputs = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return outputs["aws_nodes"]["value"]["builder-1"]["data_volume_id"]


def capture_created_node_payload():
    """keel-configure's vars.json for a created AWS node, bytes as written.

    Runs a stubbed keel-configure for the fixture's builder-1 (as the test
    fleet's aws-1) and returns the exact payload text it hands to
    ansible-playbook — the payload the replay test must be able to run.
    """
    configure = test_keel_configure.configure
    outputs = json.loads(FIXTURE.read_text(encoding="utf-8"))
    entry = outputs["aws_nodes"]["value"]["builder-1"]
    captured = {}

    def fake_run(command, **kwargs):
        vars_path = command[command.index("-e") + 1].removeprefix("@")
        captured["payload"] = Path(vars_path).read_text(encoding="utf-8")
        return mock.Mock(returncode=0)

    with tempfile.TemporaryDirectory() as temporary:
        fleet = Path(temporary)
        (fleet / "nodes").mkdir()
        (fleet / "fleet.yaml").write_text(
            test_keel_configure.FLEET, encoding="utf-8")
        (fleet / "nodes" / "aws-1.yaml").write_text(
            test_keel_configure.AWS_NODE, encoding="utf-8")
        with contextlib.ExitStack() as stack:
            for patcher in (
                mock.patch.object(configure.fleet_secrets, "unlock",
                                  lambda _fleet_dir: {"state-passphrase": "stub"}),
                mock.patch.object(configure.fleet_secrets, "find_tool",
                                  lambda name: "/bin/true"),
                mock.patch.object(configure.create, "root_outputs",
                                  lambda _fleet_dir, _passphrase:
                                      {"aws_nodes": {"aws-1": entry}}),
                mock.patch.object(configure, "tailnet_address",
                                  lambda _node_name: None),
                mock.patch.object(configure.subprocess, "run", fake_run),
            ):
                stack.enter_context(patcher)
            code, _, _ = test_keel_configure.run_configure(
                [str(fleet), "aws-1", "--role", "base"])
    assert code == 0
    return captured["payload"]


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
class DataVolumeResolverTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmpdir = Path(temporary.name)
        self.devs = self.tmpdir / "devs"
        self.devs.mkdir()
        self.by_id = self.tmpdir / "by-id"
        self.by_id.mkdir()
        # The volume ID a real keel-configure run would pass for builder-1.
        self.volume_id = fixture_volume_id()
        self.serial = self.volume_id.replace("-", "")

    def device(self, name):
        """A stand-in block device; only the symlink targets matter."""
        path = self.devs / name
        path.touch()
        return path

    def link(self, name, target):
        (self.by_id / name).symlink_to(target)

    def volume_links(self, *, whole=True, namespace=True, partition=False):
        """The links udev creates for the fixture's volume, give or take.

        The shapes follow systemd's persistent-storage rules: the plain
        name, the namespace-suffixed one, and a partition's -part<n> link.
        """
        target = self.device("nvme3n1")
        if whole:
            self.link(f"nvme-{MODEL}_{self.serial}", target)
        if namespace:
            self.link(f"nvme-{MODEL}_{self.serial}_1", target)
        if partition:
            self.link(f"nvme-{MODEL}_{self.serial}-part1",
                      self.device("nvme3n1p1"))

    def run_resolver(self):
        scenario = self.tmpdir / "scenario.yml"
        scenario.write_text(SCENARIO, encoding="utf-8")
        cfg = self.tmpdir / "empty.cfg"
        cfg.touch()
        env = os.environ.copy()
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(cfg)
        return subprocess.run(
            [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
             "-e", f"volume_id={self.volume_id}",
             "-e", f"by_id={self.by_id}",
             str(scenario)],
            capture_output=True, text=True, env=env, check=False)

    def test_the_fixture_volume_resolves_to_its_stable_link(self):
        self.volume_links(partition=True)
        # Another volume's link must not match the glob.
        self.link(f"nvme-{MODEL}_volffffffffffffffff",
                 self.device("nvme1n1"))

        result = self.run_resolver()

        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        expected = str(self.by_id / f"nvme-{MODEL}_{self.serial}")
        self.assertIn(f"device={expected}", result.stdout)

    def test_a_partition_link_never_wins_even_sorting_first(self):
        # No plain link: the namespace-suffixed one is the whole disk, and
        # the partition's -part1 name sorts before it — the resolver must
        # pick by resolved target, not by name.
        self.volume_links(whole=False, partition=True)

        result = self.run_resolver()

        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        expected = str(self.by_id / f"nvme-{MODEL}_{self.serial}_1")
        self.assertIn(f"device={expected}", result.stdout)

    def test_a_partition_link_is_not_the_data_device(self):
        self.volume_links(whole=False, namespace=False, partition=True)

        result = self.run_resolver()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(self.volume_id, result.stdout + result.stderr)

    def test_a_volume_with_no_link_fails_closed(self):
        self.link(f"nvme-{MODEL}_volffffffffffffffff",
                 self.device("nvme1n1"))

        result = self.run_resolver()

        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn(self.volume_id, combined)
        self.assertIn("not attached", combined)

    def test_a_volume_matching_two_devices_fails_closed(self):
        self.link(f"nvme-{MODEL}_{self.serial}", self.device("nvme3n1"))
        self.link(f"nvme-{MODEL}_{self.serial}_1", self.device("nvme2n1"))

        result = self.run_resolver()

        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn(self.volume_id, combined)
        self.assertIn("more than one device", combined)


REPLAY_SCENARIO = """\
- name: Replay keel-configure's vars payload through the base role
  hosts: all
  gather_facts: true
  tasks:
    - name: Apply the base role with the payload as written
      ansible.builtin.import_role:
        name: base
    - name: Report the device the disk tasks will set up
      ansible.builtin.debug:
        msg: "device={{ keel_resolved_data_device }}"
"""


@unittest.skipUnless(find_ansible_playbook() and find_podman(),
                    "ansible-playbook and podman not available")
class ConfigurePayloadReplayTest(unittest.TestCase):
    """keel-configure's real vars.json payload, through the real base role.

    The payload is what keel-configure writes for a created AWS node —
    keel_data_device empty, the volume ID from the recorded OpenTofu output.
    It is replayed into a throwaway Fedora container (the same image
    run-role uses), first applying the role once for real so the services
    the check-mode replay asks about exist, then in check mode with udev's
    by-id links stubbed: nothing is formatted, and the play must still
    reach the disk setup on the resolved device.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        self.payload = capture_created_node_payload()
        self.volume_id = json.loads(self.payload)["keel_data_volume_id"]
        self.serial = self.volume_id.replace("-", "")
        self.container = None
        self.addCleanup(self.remove_container)

    def remove_container(self):
        if self.container:
            subprocess.run(["podman", "rm", "-f", self.container],
                           capture_output=True, check=False)

    def podman(self, *arguments, check=True):
        return subprocess.run(["podman", *arguments], capture_output=True,
                               text=True, check=check)

    def network_arguments(self):
        # Rootless podman defaults to pasta; use slirp4netns on hosts that
        # only have that, like run-role. Rootful podman needs no flag.
        if os.geteuid() != 0 and not shutil.which("pasta") \
                and shutil.which("slirp4netns"):
            return ["--network", "slirp4netns"]
        return []

    def start_container(self):
        if self.podman("image", "exists", ROLE_TEST_IMAGE,
                       check=False).returncode != 0:
            self.podman("build", *self.network_arguments(), "-t",
                        ROLE_TEST_IMAGE,
                        "-f", str(ANSIBLE_TESTS / "Containerfile"),
                        str(ANSIBLE_TESTS))
        name = f"keel-payload-replay-{os.getpid()}"
        self.podman("run", "-d", "--name", name, "--systemd=always",
                    *self.network_arguments(), ROLE_TEST_IMAGE)
        self.container = name
        # 'degraded' counts as up, like run-role: some units fail in a
        # container and the roles only need local services.
        deadline = time.monotonic() + 60
        while True:
            state = self.podman("exec", name, "systemctl", "is-system-running",
                                check=False).stdout.strip()
            if state in ("running", "degraded"):
                return
            if time.monotonic() >= deadline:
                self.fail(f"systemd did not come up (state: {state or 'unknown'})")
            time.sleep(2)

    def exec(self, *arguments):
        self.podman("exec", self.container, *arguments)

    def run_playbook(self, playbook, *extra, check_mode=False,
                     with_payload=False):
        arguments = [find_ansible_playbook(), "-i", f"{self.container},",
                    "-c", "containers.podman.podman"]
        if check_mode:
            arguments.append("--check")
        if with_payload:
            payload_path = self.tmpdir / "vars.json"
            payload_path.write_text(self.payload, encoding="utf-8")
            arguments += ["-e", f"@{payload_path}"]
        arguments += [*extra, str(playbook)]
        env = os.environ.copy()
        env["ANSIBLE_ROLES_PATH"] = str(ROLES)
        env["ANSIBLE_CONFIG"] = str(self.write_ansible_cfg())
        return subprocess.run(arguments, capture_output=True, text=True,
                               env=env, check=False)

    def write_ansible_cfg(self):
        # run-role's empty config: keep interpreter noise out of the output.
        path = self.tmpdir / "ansible.cfg"
        path.write_text("[defaults]\ninterpreter_python = auto_silent\n",
                        encoding="utf-8")
        return path

    def test_the_payload_reaches_the_disk_setup_on_the_resolved_device(self):
        self.start_container()
        # Apply the role once for real, as run-role does, so the services
        # and packages the replay asks about exist; no data device is given,
        # so this run skips the disk setup.
        applied = self.run_playbook(
            ANSIBLE_TESTS / "base.yml",
            "-e", f"@{ANSIBLE_TESTS / 'base.vars.yml'}")
        self.assertEqual(applied.returncode, 0,
                        applied.stdout + applied.stderr)

        # udev's links for the payload's volume, as a Nitro node would have
        # them, pointing at a blank stand-in device.
        self.exec("mkdir", "-p", "/dev/disk/by-id")
        for suffix in ("", "_1", "-part1"):
            self.exec("ln", "-s", "/tmp/keel-data.img",
                      f"/dev/disk/by-id/nvme-{MODEL}_{self.serial}{suffix}")
        self.exec("truncate", "-s", "256M", "/tmp/keel-data.img")
        # The replay reaches the format step, which needs the mkfs binary
        # present even though check mode will not run it; the apply run
        # above skipped the disk setup and never installed it.
        self.exec("dnf", "install", "-y", "--quiet", "btrfs-progs")
        stub = self.podman("exec", self.container, "ls", "/dev/disk/by-id")
        self.assertIn(f"nvme-{MODEL}_{self.serial}\n", stub.stdout)

        replayed = self.run_playbook(self.write_replay_scenario(),
                                     check_mode=True, with_payload=True)

        self.assertEqual(replayed.returncode, 0,
                         replayed.stdout + replayed.stderr)
        self.assertNotIn("skipping the data volume setup", replayed.stdout)
        self.assertIn("TASK [base : Probe the data device for a filesystem]",
                      replayed.stdout)
        expected = f"/dev/disk/by-id/nvme-{MODEL}_{self.serial}"
        self.assertIn(f"device={expected}", replayed.stdout)

    def write_replay_scenario(self):
        path = self.tmpdir / "replay.yml"
        path.write_text(REPLAY_SCENARIO, encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
