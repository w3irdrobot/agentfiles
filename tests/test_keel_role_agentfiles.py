"""Behavior checks for the keel agentfiles role.

Templates are rendered by the real pinned ansible-playbook (via KEEL_TOOLS or
PATH) from hostvars that keel/lib/fleet_config.py produces, then executed or
inspected. The rendered keel-agentfiles-sync runs against stub commands and a
real bare Git remote in temporary directories.
"""

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLE_DIR = ANSIBLE_DIR / "roles" / "agentfiles"
FLEET_CONFIG = ROOT / "keel" / "lib" / "fleet_config.py"

NODE_NAME = "builder-1"
EXEC_USER = "agent"
TEMPLATES = (
    "node.md",
    "keel-agentfiles-sync.sh",
    "keel-agentfiles-sync.service",
    "keel-agentfiles-sync.timer",
)
ALL_TOOLS = "maple,claude,codex,antigravity"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")
SHELLCHECK = shutil.which("shellcheck")
needs_ansible = unittest.skipUnless(
    REAL_ANSIBLE_PLAYBOOK, "ansible-playbook not available via KEEL_TOOLS or PATH")


def load_tasks(name):
    with open(ROLE_DIR / "tasks" / name) as handle:
        return yaml.safe_load(handle)


def task_named(tasks, name):
    return next(task for task in tasks if task.get("name") == name)


def fleet_hostvars(keel_yaml=None):
    """Hostvars for one node as keel configure builds them."""
    nodes = {NODE_NAME: {"public_ip": "198.51.100.10", "admin_user": "fedora",
                         "exec_user": EXEC_USER}}
    with tempfile.TemporaryDirectory() as fleet:
        if keel_yaml:
            (Path(fleet) / "keel.yaml").write_text(keel_yaml)
        result = subprocess.run(
            [sys.executable, str(FLEET_CONFIG), "--fleet", fleet],
            input=json.dumps(nodes), capture_output=True, text=True, check=True)
    hostvars = json.loads(result.stdout)[NODE_NAME]
    hostvars.update(keel_node_name=NODE_NAME, keel_exec_user=EXEC_USER)
    return hostvars


def run_playbook(play, extra_vars, check_mode=False):
    """Run a play on localhost with the role's defaults and vars loaded."""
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
        # link.py refuses custom provider homes; the role's tasks never set them.
        for name in ("XDG_CONFIG_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
            env.pop(name, None)
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                              text=True)


def local_play(tasks):
    return [{
        "hosts": "localhost",
        "gather_facts": False,
        "vars_files": [str(ROLE_DIR / "defaults/main.yaml"),
                       str(ROLE_DIR / "vars/main.yaml")],
        "tasks": tasks,
    }]


def task_results(result):
    """{task name: localhost result} from the json callback's output."""
    report = json.loads(result.stdout)
    return {task["task"]["name"]: task["hosts"]["localhost"]
            for play in report["plays"] for task in play["tasks"]}


def render(out_dir, home, keel_yaml=None):
    """Render every role template into out_dir for a node whose home is `home`."""
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    extra_vars = fleet_hostvars(keel_yaml)
    extra_vars.update(keel_exec_home=str(home),
                      keel_agentfiles_dest=str(home / "checkout"))
    template = {
        "name": "Render",
        "ansible.builtin.template": {
            "src": str(ROLE_DIR / "templates" / "{{ item }}.j2"),
            "dest": f"{out_dir}/{{{{ item }}}}",
        },
        "loop": list(TEMPLATES),
    }
    result = run_playbook(local_play([template]), extra_vars)
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return {name: Path(out_dir) / name for name in TEMPLATES}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True,
                          text=True, check=True).stdout.strip()


# Temporary repositories ignore the machine's Git config, such as signing.
GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL=os.devnull,
    GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="Test",
    GIT_AUTHOR_EMAIL="test@example.com",
    GIT_COMMITTER_NAME="Test",
    GIT_COMMITTER_EMAIL="test@example.com",
)


@needs_ansible
class SyntaxCheckTest(unittest.TestCase):
    def test_play_loading_the_role_passes_syntax_check(self):
        play = [{"hosts": "all", "become": True,
                 "roles": [{"role": "agentfiles", "tags": ["agentfiles"]}]}]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "agentfiles.yaml"
            playbook.write_text(yaml.safe_dump(play))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [str(REAL_ANSIBLE_PLAYBOOK), "-i", "localhost,", "--syntax-check",
                 str(playbook)],
                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


class SyncScriptFixture(unittest.TestCase):
    """A temporary home with rendered templates and a log for stub calls."""

    KEEL_YML = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.checkout = self.home / "checkout"
        self.calls = self.tmp / "calls.log"
        self.rendered = render(self.tmp / "rendered", self.home, self.KEEL_YML)
        self.script = self.rendered["keel-agentfiles-sync.sh"]
        self.script.chmod(0o755)
        self.lock_file = self.home / ".local/state/keel/agentfiles-sync.lock"

    def run_sync(self, path_prefix=None):
        env = dict(GIT_ENV, CALLS_LOG=str(self.calls))
        if path_prefix:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
        return subprocess.run([str(self.script)], env=env, capture_output=True,
                              text=True)

    def logged_calls(self):
        if not self.calls.exists():
            return []
        return self.calls.read_text().splitlines()

    def hold_lock(self):
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        holder = open(self.lock_file, "w")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)


@needs_ansible
class CapstanSyncScriptTest(SyncScriptFixture):
    def setUp(self):
        super().setUp()
        stub = self.home / ".local/bin/capstan-sync"
        stub.parent.mkdir(parents=True)
        # Records its arguments and whether the sync lock was still held.
        stub.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            if flock --nonblock {self.lock_file} true; then lock=free; else lock=held; fi
            echo "capstan-sync $* lock=$lock" >> "$CALLS_LOG"
            """))
        stub.chmod(0o755)

    @unittest.skipUnless(SHELLCHECK, "shellcheck not installed")
    def test_rendered_script_passes_shellcheck(self):
        result = subprocess.run([SHELLCHECK, str(self.script)], capture_output=True,
                                text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout)

    def test_delegates_to_capstan_sync_pull_while_holding_the_lock(self):
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.logged_calls(), ["capstan-sync --pull lock=held"])

    def test_exits_quietly_when_another_sync_holds_the_lock(self):
        self.hold_lock()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout + result.stderr, "")
        self.assertEqual(self.logged_calls(), [])


@needs_ansible
class StandaloneSyncScriptTest(SyncScriptFixture):
    """capstan: false — the script fast-forwards main and reruns link.py itself."""

    KEEL_YML = "defaults:\n  capstan: false\n"

    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "remote.git"
        git(self.tmp, "init", "--quiet", "--bare", "--initial-branch=main",
            str(self.remote))
        self.upstream = self.tmp / "upstream"
        git(self.tmp, "clone", "--quiet", str(self.remote), str(self.upstream))
        # The stub stands in for link.py and records its arguments.
        (self.upstream / "link.py").write_text(textwrap.dedent("""\
            import os, sys
            with open(os.environ["CALLS_LOG"], "a") as log:
                print("link.py", *sys.argv[1:], file=log)
            """))
        self.commit_upstream("Add link.py")
        git(self.tmp, "clone", "--quiet", str(self.remote), str(self.checkout))
        self.new_head = self.commit_upstream("Update instructions",
                                             ("AGENTS.md", "new"))

    def commit_upstream(self, message, change=None):
        if change:
            name, text = change
            (self.upstream / name).write_text(text)
        git(self.upstream, "add", "--all")
        git(self.upstream, "commit", "--quiet", "-m", message)
        git(self.upstream, "push", "--quiet", "origin", "main")
        return git(self.upstream, "rev-parse", "HEAD")

    def checkout_head(self):
        return git(self.checkout, "rev-parse", "HEAD")

    @unittest.skipUnless(SHELLCHECK, "shellcheck not installed")
    def test_rendered_script_passes_shellcheck(self):
        result = subprocess.run([SHELLCHECK, str(self.script)], capture_output=True,
                                text=True)
        self.assertEqual(result.returncode, 0, msg=result.stdout)

    def test_fast_forwards_clean_main_and_relinks(self):
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.checkout_head(), self.new_head)
        self.assertEqual(self.logged_calls(),
                         [f"link.py --home {self.home} --tools {ALL_TOOLS}"])

    def test_refuses_a_checkout_with_local_changes(self):
        before = self.checkout_head()
        edited = self.checkout / "link.py"
        edited.write_text(edited.read_text() + "# local work\n")
        (self.checkout / "notes.txt").write_text("untracked work\n")

        result = self.run_sync()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(self.checkout_head(), before)
        self.assertTrue(edited.read_text().endswith("# local work\n"))
        self.assertEqual((self.checkout / "notes.txt").read_text(), "untracked work\n")
        self.assertEqual(self.logged_calls(), [])

    def test_refuses_a_checkout_on_another_branch(self):
        git(self.checkout, "switch", "--quiet", "--create", "work")
        before = self.checkout_head()

        result = self.run_sync()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is on work, not main", result.stderr)
        self.assertEqual(git(self.checkout, "branch", "--show-current"), "work")
        self.assertEqual(self.checkout_head(), before)
        self.assertEqual(self.logged_calls(), [])

    def test_refuses_when_the_branch_changes_during_the_fetch(self):
        # A git wrapper that switches the checkout to another branch as soon
        # as the real fetch finishes, as an operator might mid-sync.
        wrapper_dir = self.tmp / "git-wrapper"
        wrapper_dir.mkdir()
        wrapper = wrapper_dir / "git"
        wrapper.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            {shutil.which("git")} "$@" || exit
            if [[ " $* " == *" fetch "* ]]; then
                {shutil.which("git")} -C {self.checkout} switch --quiet --create work
            fi
            """))
        wrapper.chmod(0o755)
        before = self.checkout_head()

        result = self.run_sync(path_prefix=wrapper_dir)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is on work, not main", result.stderr)
        self.assertEqual(git(self.checkout, "rev-parse", "work"), before)
        self.assertEqual(git(self.checkout, "rev-parse", "main"), before)
        self.assertEqual(self.logged_calls(), [])

    def test_exits_quietly_when_another_sync_holds_the_lock(self):
        before = self.checkout_head()
        self.hold_lock()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self.checkout_head(), before)
        self.assertEqual(self.logged_calls(), [])


@needs_ansible
class LinkToolSelectionTest(unittest.TestCase):
    def link_args(self, keel_yaml):
        with tempfile.TemporaryDirectory() as tmp:
            rendered = render(Path(tmp), Path(tmp) / "home", keel_yaml)
            script = rendered["keel-agentfiles-sync.sh"].read_text()
        return re.search(r"(?m)^readonly LINK_ARGS=\((.*)\)$", script).group(1)

    def test_maple_is_always_linked_and_providers_follow_their_toggles(self):
        args = self.link_args("defaults:\n  capstan: false\n  codex: false\n"
                              "  agy: false\n")
        self.assertRegex(args, r"--tools maple,claude$")
        self.assertNotIn("--capstan", args)

    def test_no_providers_still_links_maple(self):
        args = self.link_args("defaults:\n  capstan: false\n  claude: false\n"
                              "  codex: false\n  agy: false\n")
        self.assertRegex(args, r"--tools maple$")


@needs_ansible
class RenderedUnitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name) / "home"
        rendered = render(Path(tmp.name), cls.home)
        cls.service = rendered["keel-agentfiles-sync.service"].read_text()
        cls.timer = rendered["keel-agentfiles-sync.timer"].read_text()

    def test_timer_runs_hourly_after_boot_with_randomized_delay(self):
        for setting in ("OnBootSec=15m", "OnUnitActiveSec=1h",
                        "RandomizedDelaySec=5m", "Persistent=true",
                        "WantedBy=timers.target"):
            self.assertRegex(self.timer, r"(?m)^" + re.escape(setting) + r"$")

    def test_service_runs_the_installed_sync_script(self):
        script = self.home / ".local/libexec/keel-agentfiles-sync"
        self.assertRegex(self.service, r"(?m)^Type=oneshot$")
        self.assertRegex(self.service, r"(?m)^ExecStart=" + re.escape(str(script)) + "$")


@needs_ansible
class NodeGuidanceTest(unittest.TestCase):
    # Every value node.md.j2 may print; none of them is a secret.
    ALLOWED_VARIABLES = {
        "keel_node_name", "keel_exec_user", "keel_exec_home",
        "keel_agentfiles_dest", "keel_agentfiles_branch", "keel_agentfiles_tools",
        "keel_enable_agentfiles_pull_timer", "keel_enable_capstan",
        "keel_nix_max_jobs", "keel_nix_cores", "keel_cargo_jobs",
        "keel_enable_kache", "keel_kache_max_size", "keel_enable_kache_remote",
        "keel_kache_remote_prefix", "keel_kache_bucket", "keel_kache_region",
        "keel_enable_podman", "keel_enable_git_signing", "keel_enable_agy", "keel_enable_paseo",
        "keel_node_role",
    }

    def render_node_md(self, keel_yaml=None, extra_vars=None, omit_vars=()):
        with tempfile.TemporaryDirectory() as tmp:
            extra = fleet_hostvars(keel_yaml)
            if extra_vars:
                extra.update(extra_vars)
            for name in omit_vars:
                extra.pop(name, None)
            template = {
                "name": "Render node.md",
                "ansible.builtin.template": {
                    "src": str(ROLE_DIR / "templates/node.md.j2"),
                    "dest": f"{tmp}/node.md",
                },
            }
            result = run_playbook(local_play([template]), extra)
            self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
            return (Path(tmp) / "node.md").read_text()

    def test_records_the_nodes_user_paths_and_settings(self):
        text = self.render_node_md()
        self.assertIn("# This execution node: builder-1", text)
        self.assertIn("Tasks execute as\n  agent, home /home/agent", text)
        self.assertIn("Checkout root: /home/agent/projects", text)
        self.assertIn("/home/agent/projects/github.com/w3irdrobot/agentfiles", text)
        self.assertIn("maple, claude, codex, antigravity", text)
        self.assertIn("/srv/agent-data", text)
        self.assertIn("2 derivations at a time with 4\n  cores each", text)
        self.assertIn("Its local-only store is ~/.cache/kache\n  with a 50GiB budget", text)
        self.assertIn("through capstan-sync --pull", text)

    def test_antigravity_keyring_login_requires_both_roles(self):
        login = "env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY agy login"
        self.assertIn(login, self.render_node_md())
        for role in ("agy", "paseo"):
            with self.subTest(role=role):
                self.assertNotIn(login, self.render_node_md(f"defaults:\n  {role}: false\n"))

    def test_knowledge_base_is_disabled(self):
        self.assertRegex(self.render_node_md(), r"## Knowledge base\n\nDisabled\.")

    def test_records_the_nodes_fleet_role(self):
        primary = self.render_node_md()
        self.assertIn("Fleet role: primary.", " ".join(primary.split()))

        worker = self.render_node_md(extra_vars={"keel_node_role": "worker"})
        self.assertIn("Fleet role: worker.", " ".join(worker.split()))

    def test_fleet_role_defaults_to_primary_without_the_hostvar(self):
        # Standalone rendering, without fleet_config.py's hostvars.
        standalone = self.render_node_md(omit_vars=("keel_node_role",))
        self.assertIn("Fleet role: primary.", " ".join(standalone.split()))

    def test_follows_disabled_toggles(self):
        text = self.render_node_md("defaults:\n  kache: false\n  podman: false\n"
                                   "  agentfiles_pull_timer: false\n")
        self.assertIn("No Rust compiler cache is configured.", text)
        self.assertNotIn("Podman", text)
        self.assertIn("Nothing updates that checkout automatically.", text)

    def test_describes_shared_s3_kache_remote_when_active(self):
        text = self.render_node_md(
            "defaults:\n  kache_remote_prefix: 'team/artifacts'\n",
            extra_vars={
                "keel_kache_bucket": "personal-kache-12345",
                "keel_kache_region": "us-east-2",
            },
        )
        self.assertIn("Its local store is ~/.cache/kache", text)
        self.assertIn("50GiB budget", text)
        self.assertIn("s3://personal-kache-12345/team/artifacts", text)
        self.assertIn("in us-east-2", text)
        # Whitespace-normalized so the assertion survives line re-wrapping.
        self.assertIn(
            "authenticated via the node's EC2 instance profile",
            " ".join(text.split()),
        )
        self.assertNotIn("local-only", text)

    def test_keeps_local_only_kache_text_when_remote_disabled_or_unset(self):
        disabled = self.render_node_md(
            "defaults:\n  kache_remote: false\n",
            extra_vars={
                "keel_kache_bucket": "personal-kache-12345",
                "keel_kache_region": "us-east-2",
            },
        )
        self.assertIn("Its local-only store is ~/.cache/kache", disabled)
        self.assertNotIn("s3://", disabled)

        missing_region = self.render_node_md(
            extra_vars={"keel_kache_bucket": "personal-kache-12345"},
        )
        self.assertIn("Its local-only store is ~/.cache/kache", missing_region)
        self.assertNotIn("s3://", missing_region)

        # Standalone rendering without any of the new kache remote variables.
        standalone = self.render_node_md(
            omit_vars=(
                "keel_enable_kache_remote",
                "keel_kache_remote_prefix",
                "keel_kache_bucket",
                "keel_kache_region",
            ),
        )
        self.assertIn("Its local-only store is ~/.cache/kache", standalone)
        self.assertNotIn("s3://", standalone)

    def test_has_no_workstation_paths(self):
        text = self.render_node_md()
        self.assertNotIn("/home/w3irdrobot", text)
        self.assertNotIn("agent-node", text)

    def test_prints_only_non_secret_variables(self):
        source = (ROLE_DIR / "templates/node.md.j2").read_text()
        used = set(re.findall(r"\bkeel_\w+", source))
        self.assertLessEqual(used, self.ALLOWED_VARIABLES)


class TaskContractTest(unittest.TestCase):
    def test_node_md_never_replaces_operator_edits(self):
        task = task_named(load_tasks("main.yaml"), "Write the node guidance for agents")
        self.assertIs(task["ansible.builtin.template"]["force"], False)

    def test_existing_checkout_is_never_updated(self):
        task = task_named(load_tasks("main.yaml"), "Clone agentfiles")
        command = task["ansible.builtin.command"]
        self.assertEqual(command["argv"][:2], ["git", "clone"])
        self.assertEqual(command["creates"], "{{ keel_agentfiles_dest }}")

    def test_base_enables_lingering_independently_of_the_timer(self):
        tasks = yaml.safe_load((ANSIBLE_DIR / "roles/base/tasks/main.yaml").read_text())
        linger = task_named(tasks, "Enable lingering for the execution user")
        command = linger["ansible.builtin.command"]
        self.assertNotIn("when", linger)
        self.assertEqual(command["argv"], ["loginctl", "enable-linger", "{{ keel_exec_user }}"])
        self.assertEqual(command["creates"], "/var/lib/systemd/linger/{{ keel_exec_user }}")
        timer_tasks = load_tasks("sync_timer.yaml")
        self.assertFalse(any("loginctl" in str(task) for task in timer_tasks))

    def test_user_timer_tasks_reach_the_users_systemd_bus(self):
        enable = task_named(load_tasks("sync_timer.yaml"),
                            "Enable and start keel-agentfiles-sync.timer")
        disable = task_named(load_tasks("sync_timer_off.yaml"),
                             "Stop and disable keel-agentfiles-sync.timer")
        with open(ROLE_DIR / "vars/main.yaml") as handle:
            role_vars = yaml.safe_load(handle)
        self.assertEqual(role_vars["keel_exec_user_systemd_env"], {
            "XDG_RUNTIME_DIR": "{{ keel_exec_runtime_dir }}",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path={{ keel_exec_user_bus }}",
        })
        self.assertEqual(role_vars["keel_exec_user_bus"], "{{ keel_exec_runtime_dir }}/bus")
        for task in (enable, disable):
            self.assertEqual(task["ansible.builtin.systemd_service"]["scope"], "user")
            self.assertEqual(task["become_user"], "{{ keel_exec_user }}")
            self.assertEqual(task["environment"], "{{ keel_exec_user_systemd_env }}")

    def test_backends_tasks_gate_on_the_setting_and_own_the_file(self):
        tasks = load_tasks("main.yaml")
        directory = task_named(tasks, "Create ~/.config/capstan")
        write = task_named(tasks, "Write Capstan's backends.yaml")
        self.assertEqual(directory["ansible.builtin.file"], {
            "path": "{{ keel_exec_home }}/.config/capstan",
            "state": "directory",
            "owner": "{{ keel_exec_user }}",
            "group": "{{ keel_exec_user }}",
            "mode": "0700",
        })
        copy_args = write["ansible.builtin.copy"]
        self.assertEqual(
            {key: copy_args[key] for key in ("dest", "owner", "group", "mode")},
            {
                "dest": "{{ keel_exec_home }}/.config/capstan/backends.yaml",
                "owner": "{{ keel_exec_user }}",
                "group": "{{ keel_exec_user }}",
                "mode": "0644",
            },
        )
        self.assertIn("to_nice_yaml", copy_args["content"])
        for task in (directory, write):
            self.assertEqual(task["when"], "keel_capstan_backends is defined")


@needs_ansible
class CapstanBackendsFileTest(unittest.TestCase):
    """The role's backends.yaml tasks, run as the current user.

    The tasks name the execution user as owner, which doesn't exist on the
    test machine, so the run strips owner and group; the contract test in
    TaskContractTest pins them.
    """

    KEEL_YAML = (
        "defaults:\n"
        "  capstan_backends:\n"
        "    github.com/w3irdrobot/agentfiles:\n"
        "      backend: anytype\n"
        "      space: Personal\n"
    )
    EXPECTED_CONFIG = {
        "repos": {
            "github.com/w3irdrobot/agentfiles": {
                "backend": "anytype",
                "space": "Personal",
            }
        }
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        tasks = load_tasks("main.yaml")
        self.tasks = []
        for name in ("Create ~/.config/capstan", "Write Capstan's backends.yaml"):
            task = dict(task_named(tasks, name))
            module = next(key for key in task if key.startswith("ansible.builtin."))
            task[module].pop("owner", None)
            task[module].pop("group", None)
            self.tasks.append(task)

    def run_tasks(self, keel_yaml=None):
        extra_vars = fleet_hostvars(keel_yaml)
        extra_vars.update(keel_exec_home=str(self.home))
        result = run_playbook(local_play(self.tasks), extra_vars)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        return task_results(result)

    def backends_file(self):
        return self.home / ".config/capstan/backends.yaml"

    def load_written_backends(self):
        """Read the written file with the loader capstan-ticket uses, run
        with HOME at the fake node home so it finds the file itself."""
        script = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import fleet\n"
            "print(json.dumps(fleet.load_backends_config()))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "capstan/lib")],
            env=dict(os.environ, HOME=str(self.home)),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return json.loads(result.stdout)

    def test_writes_backends_yaml_capstan_ticket_reads_back(self):
        results = self.run_tasks(self.KEEL_YAML)

        self.assertTrue(results["Write Capstan's backends.yaml"]["changed"])
        self.assertEqual(self.load_written_backends(), self.EXPECTED_CONFIG)
        capstan_dir = self.home / ".config/capstan"
        self.assertEqual(stat.S_IMODE(capstan_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.backends_file().stat().st_mode), 0o644)

    def test_rerun_reports_no_change(self):
        self.run_tasks(self.KEEL_YAML)

        results = self.run_tasks(self.KEEL_YAML)

        self.assertFalse(results["Create ~/.config/capstan"]["changed"])
        self.assertFalse(results["Write Capstan's backends.yaml"]["changed"])

    def test_leaves_an_existing_file_alone_when_the_setting_is_absent(self):
        backends = self.backends_file()
        backends.parent.mkdir(parents=True)
        backends.write_text(
            "repos:\n"
            "  github.com/w3irdrobot/agentfiles:\n"
            "    backend: repo-files\n"
        )
        before = backends.read_bytes()

        results = self.run_tasks()

        for name in ("Create ~/.config/capstan", "Write Capstan's backends.yaml"):
            self.assertTrue(results[name]["skipped"])
        self.assertEqual(backends.read_bytes(), before)


@needs_ansible
class LinkTaskTest(unittest.TestCase):
    """The role's clone and link.py tasks, run as the current user.

    The tasks run with become removed, against this repository's real link.py
    and a temporary home.
    """

    TASK_NAMES = ("Check for an existing agentfiles checkout", "Clone agentfiles",
                  "Link shared instructions and skills")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        tasks = load_tasks("main.yaml")
        self.tasks = []
        for name in self.TASK_NAMES:
            task = dict(task_named(tasks, name))
            task.pop("become", None)
            task.pop("become_user", None)
            self.tasks.append(task)

    def run_tasks(self, dest, check_mode=False):
        extra_vars = fleet_hostvars()
        extra_vars.update(keel_exec_home=str(self.home), keel_agentfiles_dest=str(dest),
                          keel_agentfiles_repo=str(self.home / "no-such-remote"))
        result = run_playbook(local_play(self.tasks), extra_vars, check_mode)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        return task_results(result)

    def link_result(self, results):
        return results["Link shared instructions and skills"]

    def test_first_run_links_and_rerun_reports_no_change(self):
        first = self.link_result(self.run_tasks(ROOT))
        self.assertTrue(first["changed"])
        self.assertTrue((self.home / ".agents/AGENTS.md").is_symlink())

        rerun = self.run_tasks(ROOT)
        self.assertFalse(self.link_result(rerun)["changed"])
        self.assertFalse(rerun["Clone agentfiles"]["changed"])

    def test_check_run_reports_links_without_making_them(self):
        result = self.link_result(self.run_tasks(ROOT, check_mode=True))
        self.assertTrue(result["changed"])
        self.assertIn("--dry-run", result["cmd"])
        self.assertFalse(os.path.lexists(self.home / ".agents/AGENTS.md"))

    def test_check_run_on_a_fresh_node_skips_linking_until_cloned(self):
        missing = self.home / "projects/agentfiles"
        results = self.run_tasks(missing, check_mode=True)
        self.assertTrue(results["Clone agentfiles"]["changed"])
        self.assertTrue(self.link_result(results)["skipped"])
        self.assertFalse(missing.exists())


@needs_ansible
class LingerTaskTest(unittest.TestCase):
    def test_base_enables_lingering_even_with_the_pull_timer_off(self):
        tasks = yaml.safe_load((ANSIBLE_DIR / "roles/base/tasks/main.yaml").read_text())
        task = task_named(tasks, "Enable lingering for the execution user")
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            marker = scratch / EXEC_USER
            loginctl = scratch / "loginctl"
            loginctl.write_text(textwrap.dedent("""\
                #!/bin/sh
                [ "$1" = enable-linger ] && touch "$LINGER_DIR/$2"
                """))
            loginctl.chmod(0o755)
            command = task["ansible.builtin.command"]
            command["creates"] = command["creates"].replace("/var/lib/systemd/linger", tmp)
            task["environment"] = {
                "PATH": f"{tmp}:{os.environ['PATH']}",
                "LINGER_DIR": tmp,
            }
            play = local_play([task])
            extra = fleet_hostvars("defaults:\n  agentfiles_pull_timer: false\n")

            result = run_playbook(play, extra)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(task_results(result)[task["name"]]["changed"])
            self.assertTrue(marker.exists())

            result = run_playbook(play, extra)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(task_results(result)[task["name"]]["changed"])


@needs_ansible
class TimerWaitsForUserManagerTest(unittest.TestCase):
    """The timer task waits until the user manager and its units really exist.

    The enable task keeps the `when` the role ships. The unit and bus tasks
    are stubbed to report each scenario's outcome.
    """

    # (label, check mode, units changed, bus exists, timer task runs)
    SCENARIOS = [
        ("fresh node check run", True, True, False, False),
        ("timer newly turned on, check run", True, True, True, False),
        ("missing bus, check run", True, False, False, False),
        ("configured node check run", True, False, True, True),
        ("fresh node real run", False, True, True, True),
    ]

    def test_timer_start_waits_for_the_bus_and_units(self):
        enable = task_named(load_tasks("sync_timer.yaml"),
                            "Enable and start keel-agentfiles-sync.timer")
        for label, check_mode, units, bus, runs in self.SCENARIOS:
            with self.subTest(label):
                expected = "not (timer is skipped)" if runs else "timer is skipped"
                tasks = [
                    self.stub("keel_agentfiles_units", changed=units),
                    {"name": "Stub bus",
                     "ansible.builtin.set_fact": {
                         "keel_agentfiles_user_bus": {"stat": {"exists": bus}}}},
                    {"name": enable["name"],
                     "ansible.builtin.debug": {"msg": "timer task ran"},
                     "register": "timer",
                     "when": enable["when"]},
                    {"name": "Expect", "ansible.builtin.assert": {"that": expected}},
                ]
                result = run_playbook(local_play(tasks), fleet_hostvars(), check_mode)
                self.assertEqual(result.returncode, 0,
                                 msg=result.stdout + result.stderr)

    def stub(self, register, changed):
        return {"name": f"Stub {register}",
                "ansible.builtin.debug": {"msg": "stub"},
                "changed_when": changed,
                "register": register}


class CapstanSelfContractTest(unittest.TestCase):
    def test_main_imports_capstan_self_for_primary_with_paseo_tag(self):
        task = task_named(load_tasks("main.yaml"), "Tag the primary host for Capstan")
        self.assertEqual(task["ansible.builtin.import_tasks"], "capstan_self.yaml")
        self.assertEqual(task["tags"], ["paseo"])
        self.assertEqual(task["when"], [
            "keel_node_role | default('worker') == 'primary'",
            "keel_enable_capstan | bool",
            "keel_enable_paseo | default(true) | bool",
        ])


@needs_ansible
class CapstanSelfTaskTest(unittest.TestCase):
    """Run capstan_self.yaml locally with stubbed paseo.service state and binaries."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.checkout = self.home / "checkout"
        self.checkout.mkdir()
        self.calls = self.tmp / "calls.log"
        self.bus = self.tmp / "bus"
        self.bus.write_text("")

    def write_stubs(self, create_prereqs=False):
        local_bin = self.home / ".local/bin"
        local_bin.mkdir(parents=True, exist_ok=True)
        sync_bin = local_bin / "capstan-sync"
        sync_bin.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            echo "capstan-sync $* NIX_REMOTE=${{NIX_REMOTE:-}}" >> "{self.calls}"
            mkdir -p "{self.home}/.local/state/capstan/tools/bin" "{self.checkout}/capstan/paseo/node_modules"
            touch "{self.home}/.local/state/capstan/tools/bin/python3" "{self.home}/.local/state/capstan/tools/bin/node"
            """))
        sync_bin.chmod(0o755)
        host_add_bin = local_bin / "capstan-host-add"
        host_add_bin.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env bash
            echo "capstan-host-add $*" >> "{self.calls}"
            mkdir -p "{self.home}/.config/capstan"
            printf 'os: linux\\nmax_heavy: "2"\\n' > "{self.home}/.config/capstan/self.yaml"
            """))
        host_add_bin.chmod(0o755)
        if create_prereqs:
            (self.home / ".local/state/capstan/tools/bin").mkdir(parents=True, exist_ok=True)
            (self.home / ".local/state/capstan/tools/bin/python3").write_text("")
            (self.home / ".local/state/capstan/tools/bin/node").write_text("")
            (self.checkout / "capstan/paseo/node_modules").mkdir(parents=True, exist_ok=True)

    def adapt_tasks(self, tasks, paseo_active):
        adapted = []
        for task in tasks:
            entry = dict(task)
            if "block" in entry:
                entry["block"] = self.adapt_tasks(entry["block"], paseo_active)
                adapted.append(entry)
                continue
            entry.pop("become", None)
            entry.pop("become_user", None)
            if entry.get("name") == "Look up the execution user's UID for Capstan self-tagging":
                continue
            if entry.get("name") == "Read paseo.service's state before self-tagging":
                adapted.append({
                    "name": entry["name"],
                    "ansible.builtin.set_fact": {
                        "keel_capstan_paseo_state": {
                            "status": {"ActiveState": "active" if paseo_active else "inactive"},
                        },
                    },
                    "when": entry["when"],
                })
                continue
            if "ansible.builtin.file" in entry:
                file_args = dict(entry["ansible.builtin.file"])
                file_args.pop("owner", None)
                file_args.pop("group", None)
                entry["ansible.builtin.file"] = file_args
            adapted.append(entry)
        return adapted

    def run_self_tasks(self, paseo_active=True, check_mode=False):
        tasks = self.adapt_tasks(load_tasks("capstan_self.yaml"), paseo_active)
        extra = fleet_hostvars()
        extra.update(
            keel_exec_home=str(self.home),
            keel_agentfiles_dest=str(self.checkout),
            keel_exec_user_bus=str(self.bus),
            keel_exec_user_systemd_env={},
        )
        result = run_playbook(local_play(tasks), extra, check_mode=check_mode)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        return task_results(result)

    def logged_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_builds_tools_and_runs_host_add_when_paseo_is_active(self):
        self.write_stubs(create_prereqs=False)
        (self.home / ".paseo").mkdir()
        (self.home / ".paseo/paseo.pid").write_text('{"pid": 1}\n')

        results = self.run_self_tasks(paseo_active=True)

        self.assertTrue(results["Run capstan-host-add on this primary host"]["changed"])
        self.assertEqual(self.logged_calls(), [
            "capstan-sync  NIX_REMOTE=daemon",
            "capstan-host-add --self --yes",
        ])
        self.assertTrue((self.home / ".config/capstan/self.yaml").is_file())
        self.assertEqual(stat.S_IMODE((self.home / ".config/capstan").stat().st_mode), 0o700)

    def test_skips_capstan_sync_when_tools_and_deps_already_exist(self):
        self.write_stubs(create_prereqs=True)
        (self.home / ".paseo").mkdir()
        (self.home / ".paseo/paseo.pid").write_text('{"pid": 1}\n')

        self.run_self_tasks(paseo_active=True)

        self.assertEqual(self.logged_calls(), ["capstan-host-add --self --yes"])

    def test_skips_when_paseo_is_not_active(self):
        self.write_stubs(create_prereqs=False)

        self.run_self_tasks(paseo_active=False)

        self.assertEqual(self.logged_calls(), [])
        self.assertFalse((self.home / ".config/capstan/self.yaml").exists())

    def test_preserves_existing_self_yaml_without_running_commands(self):
        self.write_stubs(create_prereqs=False)
        self_yaml = self.home / ".config/capstan/self.yaml"
        self_yaml.parent.mkdir(parents=True)
        self_yaml.write_text("os: linux\nmax_heavy: '7'\n")

        results = self.run_self_tasks(paseo_active=True)

        self.assertEqual(self.logged_calls(), [])
        self.assertEqual(self_yaml.read_text(), "os: linux\nmax_heavy: '7'\n")
        self.assertTrue(results["Run capstan-host-add on this primary host"]["skipped"])

    def test_check_mode_reports_change_without_writing_or_running_commands(self):
        self.write_stubs(create_prereqs=False)

        results = self.run_self_tasks(paseo_active=True, check_mode=True)

        self.assertTrue(
            results["Report that a real run would tag this primary host for Capstan"]["changed"]
        )
        self.assertEqual(self.logged_calls(), [])
        self.assertFalse((self.home / ".config/capstan/self.yaml").exists())


if __name__ == "__main__":
    unittest.main()
