"""Behavior tests for the nix role (keel/ansible/roles/nix).

The syntax-check, template-render, and labeling-play tests run the real
pinned ansible-playbook when one is available via KEEL_TOOLS or PATH. The
rest run the rendered shell helper in a clean bash, run the build helper
against a stub nix, and inspect the role's task structure.
"""

import getpass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLE_DIR = ANSIBLE_DIR / "roles" / "nix"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")

EXEC_USER = "agent"


def render_template(name, variables):
    """Render a role template with the pinned ansible-playbook."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "rendered"
        playbook = Path(tmp) / "render.yaml"
        play = {
            "hosts": "localhost",
            "gather_facts": False,
            "vars": variables,
            "tasks": [{
                "ansible.builtin.template": {
                    "src": str(ROLE_DIR / "templates" / name),
                    "dest": str(out),
                },
            }],
        }
        playbook.write_text(yaml.safe_dump([play]))
        env = dict(os.environ,
                   ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        result = subprocess.run(
            [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local",
             str(playbook)],
            cwd=ROOT, env=env, capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(
                f"rendering {name} failed:\n{result.stdout}\n{result.stderr}")
        return out.read_text()


NIX_CONF_VARIABLES = {
    "keel_exec_user": EXEC_USER,
    "keel_nix_max_jobs": 2,
    "keel_nix_cores": 4,
    "keel_nix_min_free": "10737418240",
    "keel_nix_max_free": "21474836480",
}


def parse_ini_lines(text):
    settings = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        settings[key.strip()] = value.strip()
    return settings


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class SyntaxCheckTest(unittest.TestCase):
    def test_nix_role_passes_syntax_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "nix-role-check.yaml"
            playbook.write_text(
                "- hosts: localhost\n"
                "  gather_facts: false\n"
                "  roles:\n"
                "    - role: nix\n")
            env = dict(os.environ,
                       ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", str(FIXTURE_INVENTORY),
                 "--syntax-check", str(playbook)],
                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class NixConfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = parse_ini_lines(
            render_template("nix.conf.j2", NIX_CONF_VARIABLES))

    def test_enables_flakes_and_sandbox(self):
        self.assertEqual(self.settings["experimental-features"],
                         "nix-command flakes")
        self.assertEqual(self.settings["sandbox"], "true")

    def test_allows_the_exec_user_as_an_untrusted_client(self):
        allowed = self.settings["allowed-users"].split()
        self.assertIn(EXEC_USER, allowed)
        self.assertIn("root", allowed)

    def test_trusted_users_is_root_only(self):
        trusted = self.settings["trusted-users"].split()
        self.assertEqual(trusted, ["root"])

    def test_resource_limits_come_from_the_variables(self):
        self.assertEqual(self.settings["max-jobs"], "2")
        self.assertEqual(self.settings["cores"], "4")
        self.assertEqual(self.settings["min-free"], "10737418240")
        self.assertEqual(self.settings["max-free"], "21474836480")


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class KeelEnvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "home"
        cls.home.mkdir()
        cls.local_bin = cls.home / ".local" / "bin"
        cls.rendered = Path(cls.tmp.name) / "keel-env.sh"
        cls.rendered.write_text(render_template("keel-env.sh.j2", {}))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bash(self, script, path=None):
        env = {"HOME": str(self.home),
               "PATH": path if path is not None else "/usr/bin:/bin"}
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script],
            env=env, capture_output=True, text=True, check=True)

    def sourced_path(self, path, times=1):
        source = f'source "{self.rendered}"\n' * times
        script = source + 'printf "%s\\n" "$PATH"'
        return self.run_bash(script, path=path).stdout.strip()

    def test_exports_nix_remote_and_prepends_local_bin(self):
        script = (f'source "{self.rendered}"\n'
                  'printf "%s\\n%s\\n" "$NIX_REMOTE" "$PATH"')
        out = self.run_bash(script).stdout.splitlines()
        self.assertEqual(out[0], "daemon")
        self.assertEqual(out[1], f"{self.local_bin}:/usr/bin:/bin")

    def test_local_bin_already_on_path_but_not_first_moves_to_front(self):
        path = f"/usr/bin:{self.local_bin}:/bin"
        out = self.sourced_path(path).split(":")
        self.assertEqual(out[0], str(self.local_bin))
        self.assertEqual(out.count(str(self.local_bin)), 1)
        self.assertEqual(out[1:], ["/usr/bin", "/bin"])

    def test_local_bin_on_path_twice_collapses_to_one_entry_at_front(self):
        entry = f"{self.home}/.local/bin"
        path = f"{entry}:/usr/bin:{entry}"
        out = self.sourced_path(path).split(":")
        self.assertEqual(out[0], entry)
        self.assertEqual(out.count(entry), 1)
        self.assertEqual(out[1:], ["/usr/bin"])

    def test_sourcing_twice_does_not_duplicate_local_bin(self):
        path = self.sourced_path(f"/usr/bin:{self.local_bin}:/bin", times=2)
        entries = path.split(":")
        self.assertEqual(entries[0], str(self.local_bin))
        self.assertEqual(entries.count(str(self.local_bin)), 1)


class KeelNixBuildLinkTest(unittest.TestCase):
    SCRIPT = ROLE_DIR / "files" / "keel-nix-build-link"

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        tmp = Path(tmp_dir.name)
        self.store_a = tmp / "store-a"
        self.store_b = tmp / "store-b"
        self.store_a.mkdir()
        self.store_b.mkdir()
        self.out_link = tmp / "out-link"
        self.flake_dir = tmp / "flake"
        self.flake_dir.mkdir()
        (self.flake_dir / "flake.nix").write_text("{}")
        self.target_file = tmp / "target"
        self.target_file.write_text(str(self.store_a))
        self.bin_dir = tmp / "bin"
        self.bin_dir.mkdir()
        stub = self.bin_dir / "nix"
        stub.write_text(textwrap.dedent("""\
            #!/bin/bash
            set -euo pipefail
            out_link=""
            while [[ $# -gt 0 ]]; do
              case "$1" in
                --out-link) out_link="$2"; shift 2 ;;
                *) shift ;;
              esac
            done
            if [[ "${STUB_NIX_FAIL:-0}" == "1" ]]; then
              echo "stub nix: build failed" >&2
              exit 1
            fi
            ln -sfn "$(cat "$STUB_TARGET_FILE")" "$out_link"
            """))
        stub.chmod(0o755)

    def run_helper(self, extra_env=None):
        env = {
            "PATH": f"{self.bin_dir}:/usr/bin:/bin",
            "STUB_TARGET_FILE": str(self.target_file),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(self.SCRIPT), str(self.flake_dir), "keel-node-tools",
             str(self.out_link)],
            env=env, capture_output=True, text=True)

    def test_first_run_prints_changed(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "CHANGED")

    def test_rerun_with_same_target_prints_unchanged(self):
        self.run_helper()
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "UNCHANGED")

    def test_target_update_prints_changed(self):
        self.run_helper()
        self.target_file.write_text(str(self.store_b))
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "CHANGED")
        self.assertEqual(os.readlink(self.out_link), str(self.store_b))

    def test_nix_failure_propagates_non_zero(self):
        result = self.run_helper({"STUB_NIX_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


def load_role_yaml(relative_path):
    with open(ROLE_DIR / relative_path) as handle:
        return yaml.safe_load(handle)


def write_executable(path, content):
    path.write_text(textwrap.dedent(content))
    path.chmod(0o755)
    return path


def parse_recap_counts(output):
    match = re.search(
        r"localhost\s+:\s+ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)",
        output,
    )
    if not match:
        raise AssertionError(f"missing PLAY RECAP in ansible output:\n{output}")
    return {
        "ok": int(match.group(1)),
        "changed": int(match.group(2)),
        "unreachable": int(match.group(3)),
        "failed": int(match.group(4)),
    }


def is_systemd_service_task(task):
    return "ansible.builtin.systemd_service" in task


class PackageInstallTest(unittest.TestCase):
    """The install task carries every package the rest of the role relies on."""

    def test_install_task_covers_nix_the_daemon_and_the_selinux_tooling(self):
        tasks = load_role_yaml("tasks/main.yaml")
        install = next(t for t in tasks if "ansible.builtin.dnf" in t)
        module = install["ansible.builtin.dnf"]
        self.assertEqual(module["state"], "present")
        # semanage comes from policycoreutils-python-utils; without it the
        # socket labeling below can only skip (D-064).
        self.assertEqual(
            module["name"],
            ["nix", "nix-daemon", "policycoreutils-python-utils"],
        )


# Skip in --check on a fresh node, where the packages were not installed.
FRESH_CHECK_GUARD = "not (ansible_check_mode and keel_nix_pkg is changed)"
HANDLER_CHECK_MODE_GUARD = "not ansible_check_mode"


class CheckModeGuardsTest(unittest.TestCase):
    def test_service_tasks_are_guarded_by_the_package_result(self):
        tasks = load_role_yaml("tasks/main.yaml")
        service_tasks = [t for t in tasks if is_systemd_service_task(t)]
        self.assertTrue(service_tasks, "expected at least one systemd service task")
        for task in service_tasks:
            self.assertEqual(task.get("when"), FRESH_CHECK_GUARD,
                             task["name"])

    def test_restart_handler_is_guarded_for_check_mode(self):
        handlers = load_role_yaml("handlers/main.yaml")
        service_handlers = [t for t in handlers if is_systemd_service_task(t)]
        self.assertTrue(service_handlers, "expected a nix-daemon restart handler")
        for handler in service_handlers:
            self.assertEqual(handler.get("when"), HANDLER_CHECK_MODE_GUARD,
                             handler["name"])

    def test_nix_conf_change_notifies_the_restart_handler(self):
        tasks = load_role_yaml("tasks/main.yaml")
        render = next(t for t in tasks
                      if t.get("name") == "Render /etc/nix/nix.conf")
        self.assertIn("Restart nix-daemon", str(render.get("notify", "")))
        handlers = load_role_yaml("handlers/main.yaml")
        handler_names = [h.get("name") for h in handlers]
        self.assertIn("Restart nix-daemon", handler_names)


class DirectoryOwnershipTest(unittest.TestCase):
    """Every directory in the exec user's state chain is managed, and owns its
    own entry, so a parent never survives with root ownership."""

    EXEC_USER = "{{ keel_exec_user }}"
    STATE_CHAIN = [
        "/home/{{ keel_exec_user }}/.local",
        "/home/{{ keel_exec_user }}/.local/state",
        "/home/{{ keel_exec_user }}/.local/state/keel",
        "/home/{{ keel_exec_user }}/.local/state/keel/flake",
        "/home/{{ keel_exec_user }}/.local/state/keel/flake/nix",
        "/home/{{ keel_exec_user }}/.local/state/keel/flake/nix/keel-paseo",
    ]

    def directory_tasks(self):
        tasks = load_role_yaml("tasks/main.yaml")
        return [task for task in tasks
                if task.get("ansible.builtin.file", {}).get("state") == "directory"]

    def state_chain_task(self):
        chain_tasks = [task for task in self.directory_tasks()
                       if isinstance(task.get("loop"), list)]
        self.assertEqual(len(chain_tasks), 1,
                         "expected one task looping over the state chain")
        return chain_tasks[0]

    def test_state_chain_creates_parents_before_children(self):
        self.assertEqual(self.state_chain_task()["loop"], self.STATE_CHAIN)

    def test_state_chain_is_owned_by_the_exec_user(self):
        module = self.state_chain_task()["ansible.builtin.file"]
        self.assertEqual(module.get("owner"), self.EXEC_USER)
        self.assertEqual(module.get("group"), self.EXEC_USER)
        self.assertEqual(module.get("mode"), "0755")

    def test_bashrc_d_is_owned_by_the_exec_user(self):
        bashrc_d = "/home/{{ keel_exec_user }}/.bashrc.d"
        tasks = [task["ansible.builtin.file"] for task in self.directory_tasks()
                 if task["ansible.builtin.file"].get("path") == bashrc_d]
        self.assertEqual(len(tasks), 1, "~/.bashrc.d is not managed")
        self.assertEqual(tasks[0].get("owner"), self.EXEC_USER)
        self.assertEqual(tasks[0].get("group"), self.EXEC_USER)


def flake_path_references():
    """Repo paths flake.nix builds from, such as nix/keel-paseo."""
    text = (ROOT / "flake.nix").read_text()
    return sorted(set(re.findall(r"\./((?:[\w.-]+/)*[\w.-]+)", text)))


class FlakeContentSyncTest(unittest.TestCase):
    """The synced flake carries everything flake.nix builds, so
    keel-nix-build-link works against the state flake on a real node."""

    def task(self, name):
        tasks = load_role_yaml("tasks/main.yaml")
        return next(t for t in tasks if t.get("name") == name)

    def test_every_path_flake_nix_references_is_synced(self):
        role_tasks = (ROLE_DIR / "tasks" / "main.yaml").read_text()
        for ref in flake_path_references():
            self.assertIn(
                ref, role_tasks,
                f"flake.nix builds ./{ref} but the nix role does not sync it")

    def test_the_file_list_is_the_tracked_package_files(self):
        tracked = subprocess.run(
            ["git", "ls-files", "nix/keel-paseo"], cwd=ROOT, check=True,
            capture_output=True, text=True).stdout.split()
        self.assertEqual(
            sorted(load_role_yaml("vars/main.yaml")["keel_flake_paseo_files"]),
            sorted(Path(path).name for path in tracked))

    def test_the_paseo_package_is_copied_with_exec_user_ownership(self):
        copy = self.task("Sync the Paseo package the flake builds")
        module = copy["ansible.builtin.copy"]
        self.assertEqual(copy["loop"], "{{ keel_flake_paseo_files }}")
        self.assertEqual(
            module["src"],
            "{{ keel_agentfiles_root }}/nix/keel-paseo/{{ item }}")
        self.assertEqual(
            module["dest"],
            "/home/{{ keel_exec_user }}/.local/state/keel/flake/nix/"
            "keel-paseo/{{ item }}")
        self.assertEqual(module["owner"], "{{ keel_exec_user }}")
        self.assertEqual(module["group"], "{{ keel_exec_user }}")
        self.assertEqual(module["mode"], "0644")

    def test_the_listing_sees_directories_and_hidden_entries(self):
        listing = self.task("List the synced Paseo package directory")
        module = listing["ansible.builtin.find"]
        self.assertEqual(module["file_type"], "any")
        self.assertIs(module["hidden"], True)


SOCKET_FCONTEXT_PATTERN = "/nix/var/nix/daemon-socket(/.*)?"


class SelinuxLabelingTest(unittest.TestCase):
    """The nix role labels the daemon socket directory var_run_t before the
    socket starts (D-064), skipping cleanly when SELinux or its tools are
    missing and on a fresh node's --check run."""

    ADD_TASK = "Add the Nix daemon socket file context"
    RELABEL_TASK = "Relabel the Nix daemon socket directory"
    SOCKET_TASK = "Enable and start nix-daemon.socket"
    SELINUX_PROBE_TASK = "Check whether SELinux is enabled"
    TOOLS_PROBE_TASK = "Check whether semanage and restorecon are available"
    FCONTEXT_PROBE_TASK = ("Check whether the Nix daemon socket file context "
                           "already exists")
    PROBE_TASKS = (SELINUX_PROBE_TASK, TOOLS_PROBE_TASK, FCONTEXT_PROBE_TASK)

    # The fcontext probe waits for the two earlier probes; the mutations
    # also skip a fresh node's --check run, where the packages were not
    # installed.
    PROBE_WHEN = ["keel_nix_selinux.rc == 0", "keel_nix_selinux_tools.rc == 0"]
    LABELING_WHEN = [*PROBE_WHEN, FRESH_CHECK_GUARD]

    @classmethod
    def setUpClass(cls):
        cls.tasks = load_role_yaml("tasks/main.yaml")

    def task(self, name):
        return next(t for t in self.tasks if t.get("name") == name)

    def task_index(self, name):
        return next(i for i, t in enumerate(self.tasks) if t.get("name") == name)

    def test_file_context_rule_pins_the_socket_directory_to_var_run_t(self):
        add = self.task(self.ADD_TASK)
        self.assertEqual(
            add["ansible.builtin.command"],
            f"semanage fcontext -a -t var_run_t '{SOCKET_FCONTEXT_PATTERN}'",
        )

    def test_relabel_task_reports_changed_only_when_restorecon_moves_something(self):
        relabel = self.task(self.RELABEL_TASK)
        self.assertEqual(
            relabel["ansible.builtin.command"],
            "restorecon -R -v /nix/var/nix/daemon-socket",
        )
        self.assertEqual(relabel["changed_when"],
                         "keel_nix_restorecon.stdout != ''")

    def test_labeling_runs_before_the_socket_starts(self):
        socket = self.task_index(self.SOCKET_TASK)
        self.assertLess(self.task_index(self.ADD_TASK), socket)
        self.assertLess(self.task_index(self.RELABEL_TASK), socket)

    def test_labeling_skips_without_selinux_or_tools_and_in_fresh_check_mode(self):
        # The rule-missing condition stays last in the add task's guard:
        # Jinja evaluates the conditions in order, so the probe's rc is only
        # read on runs where the probe actually ran.
        self.assertEqual(self.task(self.FCONTEXT_PROBE_TASK)["when"],
                         self.PROBE_WHEN)
        self.assertEqual(self.task(self.RELABEL_TASK)["when"],
                         self.LABELING_WHEN)
        self.assertEqual(self.task(self.ADD_TASK)["when"],
                         [*self.LABELING_WHEN,
                          "keel_nix_socket_fcontext.rc != 0"])

    def test_the_probe_looks_for_the_rule_the_add_task_installs(self):
        probe = self.task(self.FCONTEXT_PROBE_TASK)["ansible.builtin.shell"]
        self.assertIn(f"grep -F '{SOCKET_FCONTEXT_PATTERN}'", probe)

    def test_probes_never_fail_the_play_and_stay_read_only(self):
        for name in self.PROBE_TASKS:
            probe = self.task(name)
            self.assertIs(probe["changed_when"], False, name)
            self.assertIs(probe["failed_when"], False, name)
            self.assertIs(probe["check_mode"], False, name)


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class SelinuxLabelingExecutionTest(unittest.TestCase):
    """Run the nix role's real install, labeling, and service tasks against
    stubbed SELinux tools.

    The stubs model the SELinux userland the role expects on Fedora: semanage
    keeps the added rule in a file so a rerun finds it, and restorecon prints
    a Relabeled line exactly once per added rule, the way the real tool
    relabels files that predate the rule.

    The role's file, template, and copy tasks stay out of the play: they
    target root-owned paths a test run has no business touching, and the
    labeling behavior does not depend on them.
    """

    SERVICE_CALLS = [
        "systemd nix-daemon.socket started",
        "systemd nix-daemon.service started",
    ]
    FULL_RUN_CALLS = [
        "selinuxenabled",
        "semanage fcontext -l",
        f"semanage fcontext -a -t var_run_t {SOCKET_FCONTEXT_PATTERN}",
        "restorecon -R -v /nix/var/nix/daemon-socket",
        *SERVICE_CALLS,
    ]

    def make_sandbox(self, tmp, *, selinux=True, semanage=True):
        stub_bin = tmp / "bin"
        stub_bin.mkdir()
        calls = tmp / "calls.log"
        fcontexts = tmp / "fcontexts"
        needs_relabel = tmp / "needs-relabel"

        write_executable(
            stub_bin / "selinuxenabled",
            "#!/bin/sh\n"
            f'echo "selinuxenabled" >> "{calls}"\n'
            f"exit {0 if selinux else 1}\n",
        )
        if semanage:
            write_executable(
                stub_bin / "semanage",
                f'''\
                #!/bin/sh
                echo "semanage $*" >> "{calls}"
                case "$1:$2" in
                  fcontext:-l)
                    [ -f "{fcontexts}" ] && cat "{fcontexts}"
                    exit 0
                    ;;
                  fcontext:-a)
                    # $5 is the pattern in: semanage fcontext -a -t TYPE PATTERN
                    echo "$5" >> "{fcontexts}"
                    : > "{needs_relabel}"
                    exit 0
                    ;;
                esac
                echo "unexpected semanage call: $*" >&2
                exit 2
                ''',
            )
        write_executable(
            stub_bin / "restorecon",
            f'''\
            #!/bin/sh
            echo "restorecon $*" >> "{calls}"
            if [ -e "{needs_relabel}" ]; then
              echo "Relabeled /nix/var/nix/daemon-socket from default_t to var_run_t"
              rm -f "{needs_relabel}"
            fi
            exit 0
            ''',
        )
        return {"stub_bin": stub_bin, "calls": calls, "fcontexts": fcontexts}

    def labeling_play(self, sandbox, *, dnf_changed):
        """The role's real dnf, command, and service tasks, in file order."""
        calls = sandbox["calls"]
        play_tasks = []
        for task in load_role_yaml("tasks/main.yaml"):
            if "ansible.builtin.dnf" in task:
                play_tasks.append({
                    "name": task["name"],
                    "ansible.builtin.debug": {"msg": "dnf stub"},
                    "changed_when": dnf_changed,
                    "register": task["register"],
                })
            elif "ansible.builtin.systemd_service" in task:
                service = task["ansible.builtin.systemd_service"]
                stub = {
                    "name": task["name"],
                    "ansible.builtin.shell": (
                        f'echo "systemd {service["name"]} {service["state"]}"'
                        f' >> "{calls}"'
                    ),
                    "changed_when": False,
                }
                if "when" in task:
                    stub["when"] = task["when"]
                play_tasks.append(stub)
            elif ("ansible.builtin.command" in task
                  or "ansible.builtin.shell" in task):
                play_tasks.append(task)
        return [{
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "tasks": play_tasks,
        }]

    def run_play(self, sandbox, *, dnf_changed, check_mode=False):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "nix-labeling.yaml"
            playbook.write_text(yaml.safe_dump(
                self.labeling_play(sandbox, dnf_changed=dnf_changed)))
            command = [str(REAL_ANSIBLE_PLAYBOOK),
                       "-i", "localhost,", "-c", "local"]
            if check_mode:
                command.extend(["--check", "--diff"])
            command.append(str(playbook))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            env["PATH"] = f"{sandbox['stub_bin']}{os.pathsep}{env['PATH']}"
            result = subprocess.run(command, cwd=ROOT, env=env,
                                     capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        counts = parse_recap_counts(result.stdout)
        self.assertEqual(counts["failed"], 0,
                         msg=result.stdout + result.stderr)
        return counts

    def logged_calls(self, sandbox):
        if not sandbox["calls"].exists():
            return []
        return sandbox["calls"].read_text().splitlines()

    def assert_labeling_skipped(self, **sandbox_kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp), **sandbox_kwargs)
            self.run_play(sandbox, dnf_changed=False)
            self.assertEqual(self.logged_calls(sandbox),
                             ["selinuxenabled", *self.SERVICE_CALLS])

    def test_labels_before_the_socket_starts_and_a_rerun_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))

            first = self.run_play(sandbox, dnf_changed=True)
            self.assertGreater(first["changed"], 0)
            self.assertEqual(self.logged_calls(sandbox), self.FULL_RUN_CALLS)

            sandbox["calls"].unlink()
            rerun = self.run_play(sandbox, dnf_changed=False)
            self.assertEqual(rerun["changed"], 0)
            self.assertEqual(self.logged_calls(sandbox), [
                "selinuxenabled",
                "semanage fcontext -l",
                "restorecon -R -v /nix/var/nix/daemon-socket",
                *self.SERVICE_CALLS,
            ])

    def test_selinux_disabled_skips_labeling_and_still_starts_the_socket(self):
        self.assert_labeling_skipped(selinux=False)

    def test_missing_semanage_skips_labeling_and_the_play_still_succeeds(self):
        self.assert_labeling_skipped(semanage=False)

    def test_fresh_node_check_run_skips_labeling_and_touches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))
            self.run_play(sandbox, dnf_changed=True, check_mode=True)
            self.assertEqual(self.logged_calls(sandbox),
                             ["selinuxenabled", "semanage fcontext -l"])
            self.assertFalse(sandbox["fcontexts"].exists())


def rewrite_home(value, home):
    """Point a task structure's /home/<exec user> paths at the test home."""
    if isinstance(value, str):
        return value.replace("/home/{{ keel_exec_user }}", str(home))
    if isinstance(value, list):
        return [rewrite_home(item, home) for item in value]
    if isinstance(value, dict):
        return {key: rewrite_home(item, home) for key, item in value.items()}
    return value


@unittest.skipUnless(REAL_ANSIBLE_PLAYBOOK,
                     "ansible-playbook not available via KEEL_TOOLS or PATH")
class FlakeSyncExecutionTest(unittest.TestCase):
    """Run the role's real chain, copy, and prune tasks against a temporary
    home, from a scratch checkout holding this repo's flake and package
    files, so the synced flake is exercised exactly as a node receives it.

    The tasks hardcode /home/<exec user> paths, so the play rewrites them to
    the temporary home; the rest of the role stays out because it targets
    root-owned paths a test run has no business touching.
    """

    SYNC_TASKS = (
        "Ensure the exec user's state chain exists",
        "Sync flake.nix and flake.lock for the Nix tool roles",
        "Sync the Paseo package the flake builds",
        "List the synced Paseo package directory",
        "Remove synced Paseo package entries outside the file list",
    )

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.flake_dir = self.home / ".local" / "state" / "keel" / "flake"
        self.package_dir = self.flake_dir / "nix" / "keel-paseo"
        self.package_files = load_role_yaml(
            "vars/main.yaml")["keel_flake_paseo_files"]

        # A scratch checkout, so a test can leave a pnpm install's output in
        # it without touching the repo.
        self.checkout = Path(temp.name) / "agentfiles"
        (self.checkout / "nix" / "keel-paseo").mkdir(parents=True)
        for name in ("flake.nix", "flake.lock"):
            shutil.copyfile(ROOT / name, self.checkout / name)
        for name in self.package_files:
            shutil.copyfile(ROOT / "nix" / "keel-paseo" / name,
                            self.checkout / "nix" / "keel-paseo" / name)

    def sync_tasks(self):
        """The sync tasks with their /home/<exec user> paths in the test home."""
        tasks = [task for task in load_role_yaml("tasks/main.yaml")
                 if task.get("name") in self.SYNC_TASKS]
        self.assertEqual([task["name"] for task in tasks],
                         list(self.SYNC_TASKS),
                         "the role's sync tasks changed")
        return rewrite_home(tasks, self.home)

    def run_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "flake-sync.yaml"
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {
                    **load_role_yaml("vars/main.yaml"),
                    "keel_exec_user": getpass.getuser(),
                    "keel_agentfiles_root": str(self.checkout),
                },
                "tasks": self.sync_tasks(),
            }]))
            env = dict(os.environ,
                       ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "-c", "local",
                 str(playbook)],
                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0,
                         msg=result.stdout + result.stderr)
        return parse_recap_counts(result.stdout)

    def assert_owned_by_the_current_user(self, path, mode):
        info = os.stat(path)
        self.assertEqual(info.st_uid, os.getuid(), path)
        self.assertEqual(stat.S_IMODE(info.st_mode), mode, path)

    def assert_synced_flake_matches_the_repo(self):
        for name in ("flake.nix", "flake.lock"):
            self.assertEqual((self.flake_dir / name).read_bytes(),
                             (ROOT / name).read_bytes(), name)

        synced_entries = {path.relative_to(self.package_dir).as_posix()
                          for path in self.package_dir.rglob("*")}
        self.assertEqual(synced_entries, set(self.package_files))
        for name in self.package_files:
            synced = self.package_dir / name
            self.assertEqual(synced.read_bytes(),
                             (ROOT / "nix" / "keel-paseo" / name).read_bytes(),
                             name)
            self.assert_owned_by_the_current_user(synced, 0o644)

        # Every directory level of the state chain is exec-user owned, the
        # way a node needs it for keel-nix-build-link.
        chain = (
            self.home / ".local",
            self.home / ".local" / "state",
            self.home / ".local" / "state" / "keel",
            self.flake_dir,
            self.flake_dir / "nix",
            self.package_dir,
        )
        for directory in chain:
            self.assert_owned_by_the_current_user(directory, 0o755)

    def test_first_run_syncs_the_flake_and_the_package(self):
        counts = self.run_sync()
        self.assertGreater(counts["changed"], 0)
        self.assert_synced_flake_matches_the_repo()

    def test_rerun_changes_nothing(self):
        self.run_sync()
        counts = self.run_sync()
        self.assertEqual(counts["changed"], 0,
                         "the flake sync is not idempotent")

    def write_pnpm_tree(self, package_dir):
        """What `pnpm install` leaves in the package directory, hidden
        entries included."""
        modules = package_dir / "node_modules"
        store = modules / ".pnpm" / "@getpaseo+cli@0.21.5" / "node_modules"
        store.mkdir(parents=True)
        (store / "index.js").write_text("generated")
        (modules / ".modules.yaml").write_text("generated")
        (modules / "@getpaseo").mkdir()
        (modules / "@getpaseo" / "cli").symlink_to(store)
        (package_dir / ".pnpm-debug.log").write_text("generated")

    def test_a_pnpm_tree_in_the_checkout_is_not_synced(self):
        self.write_pnpm_tree(self.checkout / "nix" / "keel-paseo")
        self.run_sync()
        self.assert_synced_flake_matches_the_repo()

    def test_entries_outside_the_file_list_are_pruned(self):
        self.run_sync()
        # Left by an older sync that copied the whole directory, or by a file
        # dropped from the list.
        self.write_pnpm_tree(self.package_dir)
        (self.package_dir / "removed-upstream.nix").write_text("stale")
        counts = self.run_sync()
        self.assertGreater(counts["changed"], 0)
        self.assert_synced_flake_matches_the_repo()


if __name__ == "__main__":
    unittest.main()
