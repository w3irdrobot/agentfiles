"""Behavior tests for the keel Ansible `runtime` role.

Syntax-check, template rendering, and local role execution run through the real
pinned ansible-playbook when available via KEEL_TOOLS or PATH. Boundary,
ownership, defaults, and subuid/subgid command checks run everywhere.
"""

import getpass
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
import tomllib
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE_DIR = ROOT / "keel" / "ansible"
ROLE_DIR = ANSIBLE_DIR / "roles" / "runtime"
BUILD_LINK_HELPER = ANSIBLE_DIR / "roles" / "nix" / "files" / "keel-nix-build-link"
FLEET_CONFIG = ROOT / "keel" / "lib" / "fleet_config.py"
FIXTURE_INVENTORY = ROOT / "tests" / "fixtures" / "ansible_inventory.json"

NODE_NAME = "personal-1"
EXEC_USER = "agent"
NODE_TOOLS = ("rg", "just", "shellcheck", "shfmt", "jq")


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_ANSIBLE_PLAYBOOK = real_tool("ansible-playbook")
needs_ansible = unittest.skipUnless(
    REAL_ANSIBLE_PLAYBOOK, "ansible-playbook not available via KEEL_TOOLS or PATH"
)


def load_yaml(relative_path):
    with open(ROLE_DIR / relative_path) as handle:
        return yaml.safe_load(handle)


def file_mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def fleet_hostvars(keel_yaml=None):
    """Per-node hostvars produced by fleet_config.py, matching keel configure."""
    nodes = {
        NODE_NAME: {
            "public_ip": "198.51.100.10",
            "admin_user": "fedora",
            "exec_user": EXEC_USER,
        }
    }
    with tempfile.TemporaryDirectory() as fleet:
        if keel_yaml:
            (Path(fleet) / "keel.yaml").write_text(keel_yaml)
        result = subprocess.run(
            [sys.executable, str(FLEET_CONFIG), "--fleet", fleet],
            input=json.dumps(nodes),
            capture_output=True,
            text=True,
            check=True,
        )
    hostvars = json.loads(result.stdout)[NODE_NAME]
    hostvars.update(keel_node_name=NODE_NAME, keel_exec_user=EXEC_USER)
    return hostvars


def render_template(name, variables):
    """Render a runtime role template with the pinned ansible-playbook."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "rendered"
        playbook = Path(tmp) / "render.yaml"
        vars_file = Path(tmp) / "vars.json"
        vars_file.write_text(json.dumps(variables))
        play = {
            "hosts": "localhost",
            "gather_facts": False,
            "vars_files": [str(ROLE_DIR / "defaults" / "main.yaml")],
            "tasks": [
                {
                    "ansible.builtin.template": {
                        "src": str(ROLE_DIR / "templates" / name),
                        "dest": str(out),
                    }
                }
            ],
        }
        playbook.write_text(yaml.safe_dump([play]))
        env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
        result = subprocess.run(
            [
                str(REAL_ANSIBLE_PLAYBOOK),
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"@{vars_file}",
                str(playbook),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"rendering {name} failed:\n{result.stdout}\n{result.stderr}"
            )
        return out.read_text()


def rewrite_paths(value, replacements):
    if isinstance(value, str):
        for old, new in replacements.items():
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [rewrite_paths(item, replacements) for item in value]
    if isinstance(value, dict):
        return {key: rewrite_paths(item, replacements) for key, item in value.items()}
    return value


def adapt_tasks(tasks, replacements, *, dnf_changed):
    """Inline imported task files and rewrite system paths for local runs."""
    adapted = []
    for raw_task in tasks:
        task = rewrite_paths(raw_task, replacements)
        task.pop("become", None)
        task.pop("become_user", None)

        if "ansible.builtin.import_tasks" in task:
            imported = load_yaml(f"tasks/{task['ansible.builtin.import_tasks']}")
            child_tasks = adapt_tasks(imported, replacements, dnf_changed=dnf_changed)
            import_when = task.get("when")
            if import_when is not None:
                adapted.append(
                    {
                        "name": task["name"],
                        "when": import_when,
                        "block": child_tasks,
                    }
                )
            else:
                adapted.extend(child_tasks)
            continue

        if "block" in task:
            task["block"] = adapt_tasks(
                task["block"], replacements, dnf_changed=dnf_changed
            )
            adapted.append(task)
            continue

        if "ansible.builtin.dnf" in task:
            adapted.append(
                {
                    "name": task["name"],
                    "ansible.builtin.debug": {"msg": "dnf stub"},
                    "changed_when": dnf_changed,
                }
            )
            continue

        template_args = task.get("ansible.builtin.template")
        if isinstance(template_args, dict) and "src" in template_args:
            template_args["src"] = str(ROLE_DIR / "templates" / template_args["src"])

        adapted.append(task)
    return adapted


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


def write_executable(path, content):
    path.write_text(textwrap.dedent(content))
    path.chmod(0o755)
    return path


class RuntimeRoleContractTest(unittest.TestCase):
    def test_defaults_define_expected_runtime_variables(self):
        defaults = load_yaml("defaults/main.yaml")
        self.assertEqual(
            defaults,
            {
                "keel_enable_podman": True,
                "keel_enable_kache": True,
                "keel_kache_max_size": "50GiB",
                "keel_enable_kache_remote": True,
                "keel_kache_remote_prefix": "artifacts",
                "keel_kache_bucket": "",
                "keel_kache_region": "",
                "keel_cargo_jobs": 4,
                "keel_node_tools_binaries": list(NODE_TOOLS),
            },
        )

    def test_podman_installs_only_rootless_packages_and_never_mentions_docker(self):
        podman_text = (ROLE_DIR / "tasks" / "podman.yaml").read_text()
        self.assertNotIn("docker", podman_text.lower())

        tasks = load_yaml("tasks/podman.yaml")
        dnf_tasks = [t for t in tasks if "ansible.builtin.dnf" in t]
        self.assertEqual(len(dnf_tasks), 1)
        self.assertEqual(
            dnf_tasks[0]["ansible.builtin.dnf"]["name"],
            ["podman", "podman-compose"],
        )

        # No privileged daemon service or group management.
        for task in tasks:
            self.assertNotIn("ansible.builtin.systemd_service", task)
            self.assertNotIn("ansible.builtin.systemd", task)
            self.assertNotIn("ansible.builtin.service", task)
            self.assertNotIn("ansible.builtin.group", task)

    def test_directories_under_exec_home_own_every_parent_before_children(self):
        main_tasks = load_yaml("tasks/main.yaml")
        kache_tasks = load_yaml("tasks/kache.yaml")

        def collect_dir_specs(tasks):
            specs = []
            for task in tasks:
                if "block" in task:
                    specs.extend(collect_dir_specs(task["block"]))
                    continue
                file_args = task.get("ansible.builtin.file")
                if not isinstance(file_args, dict):
                    continue
                if file_args.get("state") != "directory":
                    continue
                paths = task["loop"] if "loop" in task else [file_args["path"]]
                for path in paths:
                    specs.append(
                        (
                            path,
                            file_args.get("owner"),
                            file_args.get("group"),
                            file_args.get("mode"),
                        )
                    )
            return specs

        exec_user = "{{ keel_exec_user }}"
        home_prefix = f"/home/{exec_user}"
        all_specs = collect_dir_specs(main_tasks) + collect_dir_specs(kache_tasks)
        seen = set()
        for path, owner, group, _mode in all_specs:
            self.assertEqual(owner, exec_user, msg=path)
            self.assertEqual(group, exec_user, msg=path)
            if path.startswith(home_prefix + "/"):
                parent = str(Path(path).parent)
                if parent != home_prefix:
                    self.assertIn(
                        parent,
                        seen,
                        msg=f"{path} is created before its parent {parent}",
                    )
            seen.add(path)

        modes = {path: mode for path, _o, _g, mode in all_specs}
        self.assertEqual(modes[f"{home_prefix}/.local/bin"], "0755")
        self.assertEqual(modes[f"{home_prefix}/.cache/kache"], "0700")
        self.assertEqual(modes[f"{home_prefix}/.config/kache"], "0700")

    def test_nix_store_symlinks_set_follow_false_and_force_true(self):
        def collect_link_tasks(tasks):
            links = []
            for task in tasks:
                if "block" in task:
                    links.extend(collect_link_tasks(task["block"]))
                    continue
                file_args = task.get("ansible.builtin.file")
                if isinstance(file_args, dict) and file_args.get("state") == "link":
                    links.append((task["name"], file_args))
            return links

        main_links = collect_link_tasks(load_yaml("tasks/main.yaml"))
        kache_links = collect_link_tasks(load_yaml("tasks/kache.yaml"))
        link_tasks = main_links + kache_links
        self.assertEqual(len(link_tasks), 2)
        for name, file_args in link_tasks:
            self.assertIs(file_args.get("follow"), False, msg=name)
            self.assertIs(file_args.get("force"), True, msg=name)

    def test_kache_daemon_stop_runs_as_exec_user_without_systemd_service(self):
        kache_tasks = load_yaml("tasks/kache.yaml")
        kache_block = kache_tasks[0]["block"]
        for task in kache_block:
            self.assertNotIn("ansible.builtin.systemd_service", task)
            self.assertNotIn("ansible.builtin.systemd", task)
            self.assertNotIn("ansible.builtin.service", task)

        stop_task = next(
            task
            for task in kache_block
            if task["name"]
            == "Stop running Kache daemon after config or binary change"
        )
        self.assertIs(stop_task["become"], True)
        self.assertEqual(stop_task["become_user"], "{{ keel_exec_user }}")
        self.assertIs(stop_task["changed_when"], False)
        self.assertEqual(
            stop_task["ansible.builtin.command"]["argv"],
            ["/home/{{ keel_exec_user }}/.local/bin/kache", "daemon", "stop"],
        )
        self.assertEqual(
            stop_task["environment"],
            {
                "HOME": "/home/{{ keel_exec_user }}",
                "KACHE_CONFIG": "/home/{{ keel_exec_user }}/.config/kache/config.toml",
            },
        )

    def test_subid_grep_command_matches_only_exact_user_prefix(self):
        tasks = load_yaml("tasks/podman.yaml")
        check_task_name = (
            "Check whether the exec user has a subordinate UID range"
        )
        check_task = next(t for t in tasks if t["name"] == check_task_name)
        argv = check_task["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[:2], ["grep", "-q"])
        self.assertEqual(argv[3], "/etc/subuid")

        pattern = f"^{EXEC_USER}:"
        with tempfile.TemporaryDirectory() as tmp:
            subuid = Path(tmp) / "subuid"

            # Missing file -> non-zero.
            missing = subprocess.run(
                ["grep", "-q", pattern, str(subuid)], capture_output=True
            )
            self.assertNotEqual(missing.returncode, 0)

            # Other users whose names contain or extend EXEC_USER -> non-zero.
            subuid.write_text(
                "fedora:100000:65536\nmyagent:165536:65536\nagent2:231072:65536\n"
            )
            unrelated = subprocess.run(
                ["grep", "-q", pattern, str(subuid)], capture_output=True
            )
            self.assertNotEqual(unrelated.returncode, 0)

            # Exact user entry -> zero.
            subuid.write_text(subuid.read_text() + f"{EXEC_USER}:100000:65536\n")
            present = subprocess.run(
                ["grep", "-q", pattern, str(subuid)], capture_output=True
            )
            self.assertEqual(present.returncode, 0)


@needs_ansible
class RuntimeSyntaxCheckTest(unittest.TestCase):
    def test_runtime_role_passes_syntax_check(self):
        play = [
            {
                "name": "Syntax check runtime role",
                "hosts": "all",
                "become": True,
                "roles": [{"role": "runtime", "tags": ["runtime"]}],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "runtime-syntax.yaml"
            playbook.write_text(yaml.safe_dump(play))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            result = subprocess.run(
                [
                    str(REAL_ANSIBLE_PLAYBOOK),
                    "-i",
                    str(FIXTURE_INVENTORY),
                    "--syntax-check",
                    str(playbook),
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


@needs_ansible
class RenderedTomlTemplatesTest(unittest.TestCase):
    def test_kache_config_renders_valid_local_only_toml_with_cleanup_disabled(self):
        rendered = render_template("kache-config.toml.j2", fleet_hostvars())
        parsed = tomllib.loads(rendered)
        self.assertEqual(
            parsed,
            {
                "cache": {
                    "local_store": f"/home/{EXEC_USER}/.cache/kache",
                    "local_only": True,
                    "local_max_size": "50GiB",
                    "auto_gc": True,
                    "auto_clean_outdated_units": False,
                    "auto_clean_orphaned_targets": False,
                    "auto_clean_idle_targets_days": 0,
                    "auto_clean_unused_units_days": 0,
                    "auto_clean_superseded_executables": 0,
                    "auto_recover_targets": False,
                    "auto_share_target_files": False,
                    "scheduler": False,
                    "seed_new_targets": True,
                    "seed_incremental": False,
                    "build_script_omit_checkout_mtime": False,
                }
            },
        )

    def test_kache_config_honors_kache_max_size_override(self):
        hostvars = fleet_hostvars("defaults:\n  kache_max_size: '80GiB'\n")
        parsed = tomllib.loads(render_template("kache-config.toml.j2", hostvars))
        self.assertEqual(parsed["cache"]["local_max_size"], "80GiB")

    def test_kache_config_renders_s3_remote_when_bucket_and_region_are_set(self):
        hostvars = fleet_hostvars(
            "defaults:\n  kache_remote_prefix: 'team/rust-artifacts'\n"
        )
        hostvars.update(
            keel_kache_bucket="personal-kache-12345",
            keel_kache_region="us-east-2",
        )
        parsed = tomllib.loads(render_template("kache-config.toml.j2", hostvars))

        self.assertIs(parsed["cache"]["local_only"], False)
        self.assertIs(parsed["cache"]["auto_clean_outdated_units"], False)
        self.assertIs(parsed["cache"]["seed_new_targets"], True)
        self.assertEqual(
            parsed["cache"]["remote"],
            {
                "type": "s3",
                "bucket": "personal-kache-12345",
                "region": "us-east-2",
                "prefix": "team/rust-artifacts",
            },
        )

    def test_kache_config_falls_back_to_local_only_when_remote_disabled_or_incomplete(
        self,
    ):
        cases = (
            (
                "kache_remote disabled",
                "defaults:\n  kache_remote: false\n",
                {
                    "keel_kache_bucket": "personal-kache-12345",
                    "keel_kache_region": "us-east-2",
                },
            ),
            (
                "missing region",
                None,
                {
                    "keel_kache_bucket": "personal-kache-12345",
                    "keel_kache_region": "",
                },
            ),
            (
                "missing bucket",
                None,
                {
                    "keel_kache_bucket": "",
                    "keel_kache_region": "us-east-2",
                },
            ),
        )
        for label, keel_yaml, overrides in cases:
            with self.subTest(label):
                hostvars = fleet_hostvars(keel_yaml)
                hostvars.update(overrides)
                parsed = tomllib.loads(
                    render_template("kache-config.toml.j2", hostvars)
                )

                self.assertIs(parsed["cache"]["local_only"], True)
                self.assertNotIn("remote", parsed["cache"])

    def test_cargo_config_includes_kache_wrapper_and_env_when_kache_enabled(self):
        rendered = render_template("cargo-config.toml.j2", fleet_hostvars())
        parsed = tomllib.loads(rendered)
        self.assertEqual(
            parsed,
            {
                "build": {
                    "jobs": 4,
                    "rustc-wrapper": f"/home/{EXEC_USER}/.local/bin/kache",
                },
                "env": {
                    "KACHE_CONFIG": {
                        "value": f"/home/{EXEC_USER}/.config/kache/config.toml",
                        "force": False,
                    }
                },
            },
        )

    def test_cargo_config_sets_only_jobs_when_kache_disabled(self):
        hostvars = fleet_hostvars("defaults:\n  kache: false\n  cargo_jobs: 2\n")
        rendered = render_template("cargo-config.toml.j2", hostvars)
        parsed = tomllib.loads(rendered)
        self.assertEqual(parsed, {"build": {"jobs": 2}})


@needs_ansible
class RuntimeRoleExecutionTest(unittest.TestCase):
    """Run the runtime role's real tasks locally against stubbed system tools."""

    def make_sandbox(self, tmp):
        home = tmp / "home"
        home.mkdir()
        state_keel = home / ".local" / "state" / "keel"
        flake_dir = state_keel / "flake"
        flake_dir.mkdir(parents=True)
        (flake_dir / "flake.nix").write_text("{}\n")

        # Fake Nix store outputs for the stub nix command to point out-links at.
        store = tmp / "nix-store"
        node_tools_store = store / "keel-node-tools"
        node_tools_bin = node_tools_store / "bin"
        node_tools_bin.mkdir(parents=True)
        for tool in NODE_TOOLS:
            write_executable(node_tools_bin / tool, "#!/bin/sh\nexit 0\n")
        calls = tmp / "calls.log"
        kache_stub = (
            "#!/bin/sh\n"
            f'echo "kache $* KACHE_CONFIG=${{KACHE_CONFIG:-}}" >> "{calls}"\n'
            "exit 0\n"
        )
        kache_store = store / "keel-kache-v1"
        kache_bin = kache_store / "bin"
        kache_bin.mkdir(parents=True)
        write_executable(kache_bin / "kache", kache_stub)

        kache_store_v2 = store / "keel-kache-v2"
        kache_bin_v2 = kache_store_v2 / "bin"
        kache_bin_v2.mkdir(parents=True)
        write_executable(kache_bin_v2 / "kache", kache_stub)

        kache_target = tmp / "kache-target"
        kache_target.write_text(str(kache_store))

        etc = tmp / "etc"
        etc.mkdir()
        subuid = etc / "subuid"
        subgid = etc / "subgid"
        stub_bin = tmp / "bin"
        stub_bin.mkdir()

        write_executable(
            stub_bin / "nix",
            f"""\
            #!/bin/bash
            set -euo pipefail
            attr="${{2#*#}}"
            out_link=""
            shift 2
            while [[ $# -gt 0 ]]; do
              case "$1" in
                --out-link) out_link="$2"; shift 2 ;;
                *) shift ;;
              esac
            done
            echo "nix build $attr" >> "{calls}"
            case "$attr" in
              keel-node-tools) ln -sfn "{node_tools_store}" "$out_link" ;;
              keel-kache) ln -sfn "$(cat "{kache_target}")" "$out_link" ;;
              *) echo "unexpected attr: $attr" >&2; exit 2 ;;
            esac
            """,
        )

        write_executable(
            stub_bin / "usermod",
            f"""\
            #!/bin/bash
            set -euo pipefail
            flag="$1"
            range="$2"
            user="$3"
            start="${{range%-*}}"
            end="${{range#*-}}"
            count="$((end - start + 1))"
            echo "usermod $flag $range $user" >> "{calls}"
            case "$flag" in
              --add-subuids) echo "$user:$start:$count" >> "{subuid}" ;;
              --add-subgids) echo "$user:$start:$count" >> "{subgid}" ;;
              *) echo "unexpected usermod flag: $flag" >&2; exit 2 ;;
            esac
            """,
        )

        write_executable(
            stub_bin / "podman",
            f"""\
            #!/bin/bash
            set -euo pipefail
            echo "podman $*" >> "{calls}"
            """,
        )

        return {
            "home": home,
            "subuid": subuid,
            "subgid": subgid,
            "calls": calls,
            "stub_bin": stub_bin,
            "kache_target": kache_target,
            "kache_store_v2": kache_store_v2,
        }

    def run_role(
        self,
        sandbox,
        *,
        dnf_changed,
        check_mode=False,
        enable_podman=True,
        enable_kache=True,
        extra_vars=None,
        helper_path=BUILD_LINK_HELPER,
    ):
        exec_user = getpass.getuser()
        replacements = {
            "/home/{{ keel_exec_user }}": str(sandbox["home"]),
            "/usr/local/libexec/keel-nix-build-link": str(helper_path),
            "/etc/subuid": str(sandbox["subuid"]),
            "/etc/subgid": str(sandbox["subgid"]),
        }
        defaults = load_yaml("defaults/main.yaml")
        tasks = load_yaml("tasks/main.yaml")
        role_vars = dict(defaults)
        role_vars.update(
            {
                "keel_exec_user": exec_user,
                "keel_enable_podman": enable_podman,
                "keel_enable_kache": enable_kache,
            }
        )
        if extra_vars:
            role_vars.update(extra_vars)
        play = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": role_vars,
                "tasks": adapt_tasks(tasks, replacements, dnf_changed=dnf_changed),
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            playbook = Path(tmp) / "runtime-role.yaml"
            playbook.write_text(yaml.safe_dump(play))
            command = [
                str(REAL_ANSIBLE_PLAYBOOK),
                "-i",
                "localhost,",
                "-c",
                "local",
            ]
            if check_mode:
                command.extend(["--check", "--diff"])
            command.append(str(playbook))
            env = dict(os.environ, ANSIBLE_CONFIG=str(ANSIBLE_DIR / "ansible.cfg"))
            env["PATH"] = f"{sandbox['stub_bin']}{os.pathsep}{env['PATH']}"
            result = subprocess.run(
                command, cwd=ROOT, env=env, capture_output=True, text=True
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        counts = parse_recap_counts(result.stdout)
        self.assertEqual(counts["failed"], 0, msg=result.stdout + result.stderr)
        return counts

    def logged_calls(self, sandbox):
        if not sandbox["calls"].exists():
            return []
        return sandbox["calls"].read_text().splitlines()

    def test_fresh_node_check_mode_succeeds_without_running_nix_usermod_or_podman(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            home.mkdir()
            etc = tmp_path / "etc"
            etc.mkdir()

            # Fail loudly if any task runs nix, usermod, podman, or the build helper.
            fail_bin = tmp_path / "fail-bin"
            fail_bin.mkdir()
            for tool in ("nix", "usermod", "podman"):
                write_executable(
                    fail_bin / tool,
                    f"#!/bin/sh\necho 'unexpected {tool} call' >&2\nexit 99\n",
                )

            sandbox = {
                "home": home,
                "subuid": etc / "subuid",
                "subgid": etc / "subgid",
                "calls": tmp_path / "calls.log",
                "stub_bin": fail_bin,
            }
            self.run_role(
                sandbox,
                dnf_changed=True,
                check_mode=True,
                helper_path=tmp_path / "missing-keel-nix-build-link",
            )

            self.assertFalse((home / ".local" / "bin").exists())
            self.assertFalse((home / ".config" / "kache" / "config.toml").exists())
            self.assertFalse((home / ".cargo" / "config.toml").exists())
            self.assertFalse(sandbox["subuid"].exists())
            self.assertFalse(sandbox["subgid"].exists())

    def test_full_run_and_rerun_idempotency_and_configured_check_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))
            home = sandbox["home"]
            user = getpass.getuser()

            # Seed unrelated subid entries to confirm exact prefix matching.
            sandbox["subuid"].write_text(
                f"other:100000:65536\n{user}2:165536:65536\n"
            )
            sandbox["subgid"].write_text(
                f"other:100000:65536\npre{user}:165536:65536\n"
            )

            first = self.run_role(sandbox, dnf_changed=True)
            self.assertGreater(first["changed"], 0)

            for tool in NODE_TOOLS:
                link = home / ".local" / "bin" / tool
                self.assertTrue(link.is_symlink(), msg=tool)
                self.assertEqual(
                    os.readlink(link),
                    str(
                        home
                        / ".local"
                        / "state"
                        / "keel"
                        / "node-tools"
                        / "bin"
                        / tool
                    ),
                )

            kache_link = home / ".local" / "bin" / "kache"
            self.assertTrue(kache_link.is_symlink())
            self.assertEqual(
                os.readlink(kache_link),
                str(home / ".local" / "state" / "keel" / "kache" / "bin" / "kache"),
            )

            self.assertEqual(file_mode(home / ".local" / "bin"), 0o755)
            self.assertEqual(file_mode(home / ".cache" / "kache"), 0o700)
            self.assertEqual(file_mode(home / ".config" / "kache"), 0o700)
            self.assertEqual(
                file_mode(home / ".config" / "kache" / "config.toml"), 0o600
            )
            self.assertEqual(file_mode(home / ".cargo" / "config.toml"), 0o644)

            kache_toml = tomllib.loads(
                (home / ".config" / "kache" / "config.toml").read_text()
            )
            self.assertEqual(
                kache_toml["cache"]["local_store"], f"/home/{user}/.cache/kache"
            )
            self.assertTrue(kache_toml["cache"]["local_only"])

            cargo_toml = tomllib.loads((home / ".cargo" / "config.toml").read_text())
            self.assertEqual(cargo_toml["build"]["jobs"], 4)
            self.assertEqual(
                cargo_toml["build"]["rustc-wrapper"], f"/home/{user}/.local/bin/kache"
            )

            self.assertIn(
                f"{user}:100000:65536", sandbox["subuid"].read_text().splitlines()
            )
            self.assertIn(
                f"{user}:100000:65536", sandbox["subgid"].read_text().splitlines()
            )
            self.assertEqual(
                self.logged_calls(sandbox),
                [
                    "nix build keel-node-tools",
                    f"usermod --add-subuids 100000-165535 {user}",
                    f"usermod --add-subgids 100000-165535 {user}",
                    "podman system migrate",
                    "nix build keel-kache",
                    (
                        "kache daemon stop "
                        f"KACHE_CONFIG={home / '.config' / 'kache' / 'config.toml'}"
                    ),
                ],
            )

            # Clear call log and rerun: Nix build helper reports UNCHANGED,
            # subids already exist, podman migrate skips, and total changes == 0.
            sandbox["calls"].unlink()
            subuid_before = sandbox["subuid"].read_text()
            subgid_before = sandbox["subgid"].read_text()

            rerun = self.run_role(sandbox, dnf_changed=False)
            self.assertEqual(rerun["changed"], 0)
            self.assertEqual(sandbox["subuid"].read_text(), subuid_before)
            self.assertEqual(sandbox["subgid"].read_text(), subgid_before)
            self.assertEqual(
                self.logged_calls(sandbox),
                ["nix build keel-node-tools", "nix build keel-kache"],
            )

            # Configured check mode also reports 0 changes and runs no mutations.
            sandbox["calls"].unlink()
            check = self.run_role(sandbox, dnf_changed=False, check_mode=True)
            self.assertEqual(check["changed"], 0)
            self.assertEqual(self.logged_calls(sandbox), [])

    def test_partial_subid_state_allocates_only_missing_file_and_migrates(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))
            user = getpass.getuser()
            sandbox["subuid"].write_text(f"{user}:165536:65536\n")
            sandbox["subgid"].write_text("")

            self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=True,
                enable_kache=False,
            )

            self.assertEqual(sandbox["subuid"].read_text(), f"{user}:165536:65536\n")
            self.assertEqual(sandbox["subgid"].read_text(), f"{user}:100000:65536\n")
            self.assertEqual(
                self.logged_calls(sandbox),
                [
                    "nix build keel-node-tools",
                    f"usermod --add-subgids 100000-165535 {user}",
                    "podman system migrate",
                ],
            )

    def test_disabling_podman_and_kache_installs_only_node_tools_and_cargo_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))
            home = sandbox["home"]

            self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=False,
                enable_kache=False,
            )

            self.assertEqual(self.logged_calls(sandbox), ["nix build keel-node-tools"])
            self.assertFalse((home / ".local" / "bin" / "kache").exists())
            self.assertFalse((home / ".cache" / "kache").exists())
            self.assertFalse((home / ".config" / "kache").exists())
            self.assertFalse(sandbox["subuid"].exists())
            self.assertFalse(sandbox["subgid"].exists())

            cargo_toml = tomllib.loads((home / ".cargo" / "config.toml").read_text())
            self.assertEqual(cargo_toml, {"build": {"jobs": 4}})

            rerun = self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=False,
                enable_kache=False,
            )
            self.assertEqual(rerun["changed"], 0)

    def test_kache_daemon_stop_runs_on_config_or_binary_change_and_skips_in_check_mode(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = self.make_sandbox(Path(tmp))
            home = sandbox["home"]
            kache_config = home / ".config" / "kache" / "config.toml"
            expected_stop = f"kache daemon stop KACHE_CONFIG={kache_config}"

            self.run_role(sandbox, dnf_changed=False, enable_podman=False)
            sandbox["calls"].unlink()

            remote_vars = {
                "keel_kache_bucket": "personal-kache-12345",
                "keel_kache_region": "us-east-2",
                "keel_kache_remote_prefix": "team/artifacts",
            }

            # Check mode previews the config diff without stopping the daemon.
            check = self.run_role(
                sandbox,
                dnf_changed=False,
                check_mode=True,
                enable_podman=False,
                extra_vars=remote_vars,
            )
            self.assertGreater(check["changed"], 0)
            self.assertEqual(self.logged_calls(sandbox), [])
            self.assertIs(
                tomllib.loads(kache_config.read_text())["cache"]["local_only"],
                True,
            )

            # Config-only change stops the running daemon.
            config_update = self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=False,
                extra_vars=remote_vars,
            )
            self.assertGreater(config_update["changed"], 0)
            parsed = tomllib.loads(kache_config.read_text())
            self.assertIs(parsed["cache"]["local_only"], False)
            self.assertEqual(
                parsed["cache"]["remote"],
                {
                    "type": "s3",
                    "bucket": "personal-kache-12345",
                    "region": "us-east-2",
                    "prefix": "team/artifacts",
                },
            )
            self.assertEqual(
                self.logged_calls(sandbox),
                [
                    "nix build keel-node-tools",
                    "nix build keel-kache",
                    expected_stop,
                ],
            )

            # Idempotent rerun reports 0 changes and leaves the daemon alone.
            sandbox["calls"].unlink()
            rerun = self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=False,
                extra_vars=remote_vars,
            )
            self.assertEqual(rerun["changed"], 0)
            self.assertEqual(
                self.logged_calls(sandbox),
                ["nix build keel-node-tools", "nix build keel-kache"],
            )

            # Binary-only change stops the running daemon.
            sandbox["calls"].unlink()
            sandbox["kache_target"].write_text(str(sandbox["kache_store_v2"]))
            binary_update = self.run_role(
                sandbox,
                dnf_changed=False,
                enable_podman=False,
                extra_vars=remote_vars,
            )
            self.assertGreater(binary_update["changed"], 0)
            self.assertEqual(
                self.logged_calls(sandbox),
                [
                    "nix build keel-node-tools",
                    "nix build keel-kache",
                    expected_stop,
                ],
            )


if __name__ == "__main__":
    unittest.main()
