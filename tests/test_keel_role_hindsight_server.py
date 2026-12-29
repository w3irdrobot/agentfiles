"""Exercise the private env helper and the role with Tailscale and systemd stubbed."""

from concurrent.futures import ThreadPoolExecutor
import getpass
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests.test_keel_role_agents import (
    ROLES_DIR,
    changed_tasks,
    find_task,
    load_role_yaml,
    needs_ansible,
    role_play,
    run_playbook,
    ssh_exec_lines,
    task_results,
)

ROLE_DIR = ROLES_DIR / "hindsight_server"
HELPER = ROLE_DIR / "files/keel-hindsight-env"
FAKE_LLM_KEY = "fixture-llm-key"
TAILSCALE_IP = "100.70.1.5"
PRIVATE_FILES = ("db-password", "api-token", "db.env", "server.env")

SYSTEMCTL = textwrap.dedent("""\
    #!/bin/sh
    set -eu
    [ "$1" = --user ] && [ "$DBUS_SESSION_BUS_ADDRESS" = "unix:path=$XDG_RUNTIME_DIR/bus" ]
    echo "$*" >> "$HOME/systemctl.log"
    case "$2" in
        daemon-reload) ;;
        show)
            if [ "${4:-}" = --timestamp=us+utc ]; then
                if [ -f "$HOME/$3.active" ]; then
                    date -u -r "$HOME/$3.active" '+%a %F %T.%6N UTC'
                fi
                exit 0
            fi
            state=inactive
            if [ -f "$HOME/$3.active" ]; then state=active; fi
            printf 'LoadState=loaded\\nActiveState=%s\\n' "$state"
            ;;
        is-enabled)
            if [ -f "$HOME/$3.enabled" ]; then
                echo enabled
            else
                echo disabled
                exit 1
            fi
            ;;
        enable) touch "$HOME/$3.enabled" ;;
        disable) rm -f "$HOME/$3.enabled" ;;
        start|restart) touch "$HOME/$3.active" ;;
        stop)
            rm -f "$HOME/$3.active"
            if [ "$3" = keel-hindsight-network.service ]; then
                rm -f "$HOME/keel-hindsight-db.service.active" \
                    "$HOME/keel-hindsight.service.active"
            fi
            ;;
        *) exit 2 ;;
    esac
    """)

TAILSCALE = textwrap.dedent("""\
    #!/bin/sh
    [ "$*" = "ip -4" ] || exit 2
    if [ -f "$HOME/tailscale-ip" ]; then
        cat "$HOME/tailscale-ip"
    else
        exit 1
    fi
    """)

PODMAN = textwrap.dedent("""\
    #!/bin/sh
    set -eu
    case "$*" in
        'network ls --filter name=^keel-hindsight$ --format json')
            [ ! -f "$HOME/fail-network-list" ] || exit 1
            if [ -f "$HOME/legacy-network" ]; then
                echo '[{"name":"keel-hindsight","internal":false}]'
            elif [ -f "$HOME/keel-hindsight-db.service.active" ]; then
                echo '[{"name":"keel-hindsight","internal":true}]'
            else
                echo '[]'
            fi
            ;;
        'network rm keel-hindsight')
            echo "podman $*" >> "$HOME/systemctl.log"
            [ ! -f "$HOME/keel-hindsight-db.service.active" ]
            rm "$HOME/legacy-network"
            ;;
        'images --quiet --filter reference=ghcr.io/mapleprivacylabs/maple-proxy')
            if [ -f "$HOME/legacy-proxy-images" ]; then
                cat "$HOME/legacy-proxy-images"
            fi
            ;;
        'image rm --force '*)
            echo "podman $*" >> "$HOME/systemctl.log"
            rm -f "$HOME/legacy-proxy-images"
            ;;
        *) exit 2 ;;
    esac
    """)


def read_env(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


class HindsightEnvTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name) / "hindsight"

    def run_helper(
        self, *, check=False, key=FAKE_LLM_KEY, proxy=True, proxy_port=None, base_url=""
    ):
        env = dict(
            os.environ,
            KEEL_HINDSIGHT_LLM_PROVIDER="openai",
            KEEL_HINDSIGHT_LLM_MODEL="deepseek-v4-1-flash-1214",
            KEEL_HINDSIGHT_MAPLE_PROXY="1" if proxy else "0",
            KEEL_HINDSIGHT_LLM_BASE_URL=base_url,
        )
        if proxy_port is not None:
            env["KEEL_HINDSIGHT_MAPLE_PROXY_PORT"] = str(proxy_port)
        else:
            env.pop("KEEL_HINDSIGHT_MAPLE_PROXY_PORT", None)
        command = [sys.executable, "-I", str(HELPER), "--state-dir", str(self.state)]
        if check:
            command.append("--check")
        result = subprocess.run(command, env=env, input=key, capture_output=True, text=True)
        if key:
            self.assertFalse(key in result.stdout + result.stderr, "LLM key leaked")
        for name in ("db-password", "api-token"):
            path = self.state / name
            if path.is_file():
                self.assertFalse(
                    path.read_text().strip() in result.stdout + result.stderr,
                    f"{name} leaked",
                )
        return result

    def assert_helper_status(self, expected, **kwargs):
        result = self.run_helper(**kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{expected}\n")
        self.assertEqual(result.stderr, "")

    def test_first_run_creates_private_credentials_and_rerun_preserves_them(self):
        self.assert_helper_status("CHANGED:db,server")
        self.assertEqual({path.name for path in self.state.iterdir()}, set(PRIVATE_FILES))
        for name in PRIVATE_FILES:
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)

        before = {name: (self.state / name).read_bytes() for name in PRIVATE_FILES}
        db = read_env(self.state / "db.env")
        server = read_env(self.state / "server.env")
        for name in ("db-password", "api-token"):
            self.assertTrue(
                len(before[name].strip()) == 64
                and all(byte in b"0123456789abcdef" for byte in before[name].strip()),
                f"invalid generated {name}",
            )
        password = before["db-password"].decode().strip()
        token = before["api-token"].decode().strip()
        self.assertEqual(db["POSTGRES_USER"], "hindsight")
        self.assertEqual(db["POSTGRES_DB"], "hindsight")
        self.assertEqual(db["POSTGRES_PASSWORD"], password)
        self.assertEqual(
            server["HINDSIGHT_API_DATABASE_URL"],
            f"postgresql://hindsight:{password}@keel-hindsight-db:5432/hindsight",
        )
        self.assertEqual(server["HINDSIGHT_API_TENANT_EXTENSION"],
                         "hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension")
        self.assertEqual(server["HINDSIGHT_API_TENANT_API_KEY"], token)
        self.assertEqual(server["HINDSIGHT_API_LLM_API_KEY"], FAKE_LLM_KEY)
        self.assertEqual(server["HINDSIGHT_API_LLM_BASE_URL"],
                         "http://keel-hindsight-maple-proxy:8889/v1")
        self.assert_helper_status("UNCHANGED")
        self.assert_helper_status("UNCHANGED", check=True)
        for name, content in before.items():
            self.assertEqual((self.state / name).read_bytes(), content, f"{name} changed")

    def test_custom_proxy_port_updates_server_url_and_invalid_port_fails(self):
        self.assert_helper_status("CHANGED:db,server", proxy_port=18889)
        self.assertEqual(
            read_env(self.state / "server.env")["HINDSIGHT_API_LLM_BASE_URL"],
            "http://keel-hindsight-maple-proxy:18889/v1",
        )
        for bad_port in ("0", "65536", "not-a-port"):
            with self.subTest(bad_port=bad_port):
                result = self.run_helper(proxy_port=bad_port)
                self.assertNotEqual(result.returncode, 0)

    def test_check_without_a_key_creates_nothing(self):
        self.assert_helper_status("CHANGED:db,server", check=True, key="")
        self.assertFalse(self.state.exists())

    def test_concurrent_first_runs_keep_one_set_of_credentials(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.run_helper)
            second = pool.submit(self.run_helper)
        results = [first.result(), second.result()]
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual([result.stdout for result in results],
                              ["CHANGED:db,server\n", "UNCHANGED\n"])

    def test_existing_secret_modes_are_repaired_without_replacing_secrets(self):
        self.assert_helper_status("CHANGED:db,server")
        token = self.state / "api-token"
        previous = token.stat()
        token.chmod(0o644)
        self.assert_helper_status("CHANGED", check=True)
        self.assertEqual(stat.S_IMODE(token.stat().st_mode), 0o644)
        self.assert_helper_status("CHANGED")
        self.assertEqual(stat.S_IMODE(token.stat().st_mode), 0o600)
        self.assertEqual(token.stat().st_ino, previous.st_ino)
        self.assertEqual(token.stat().st_mtime_ns, previous.st_mtime_ns)

    def test_missing_key_fails_before_generating_credentials(self):
        result = self.run_helper(key="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the LLM API key is required on stdin", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(self.state.exists())

    def test_multiline_key_cannot_add_environment_settings(self):
        result = self.run_helper(key=f"{FAKE_LLM_KEY}\nUNEXPECTED_SETTING=true")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(FAKE_LLM_KEY, result.stdout + result.stderr)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_proxy_disabled_can_use_a_custom_url_or_the_providers_default(self):
        self.assert_helper_status("CHANGED:db,server", proxy=False)
        server_env = self.state / "server.env"
        self.assertNotIn("HINDSIGHT_API_LLM_BASE_URL", read_env(server_env))

        base_url = "https://llm.example.org/v1"
        self.assert_helper_status("CHANGED:server", proxy=False, base_url=base_url)
        self.assertEqual(read_env(server_env)["HINDSIGHT_API_LLM_BASE_URL"], base_url)


def redirect_helper_copy(tasks):
    """Run as the test user, installing the real helper into scratch."""
    for task in tasks:
        if "block" in task:
            redirect_helper_copy(task["block"])
        copy = task.get("ansible.builtin.copy")
        if copy and copy["src"] == HELPER.name:
            copy["src"] = str(HELPER)
            del copy["owner"]
            del copy["group"]


@needs_ansible
class HindsightServerRoleTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.state = self.home / ".local/state/keel/hindsight"
        self.quadlets = self.home / ".config/containers/systemd"
        self.systemd_user = self.home / ".config/systemd/user"
        self.containers_conf_d = self.home / ".config/containers/containers.conf.d"
        self.maple_binary = self.home / ".local/bin/maple-agent"
        self.runtime = self.home / "run"
        self.runtime.mkdir()
        self.helper = self.home / HELPER.name
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name, script in (("systemctl", SYSTEMCTL), ("tailscale", TAILSCALE),
                             ("podman", PODMAN)):
            path = self.bin / name
            path.write_text(script)
            path.chmod(0o755)

    def install_maple_binary(self, *, executable=True):
        self.maple_binary.parent.mkdir(parents=True, exist_ok=True)
        self.maple_binary.write_text("#!/bin/sh\nexit 0\n")
        self.maple_binary.chmod(0o755 if executable else 0o644)

    def run_role(self, *, check=False, key=FAKE_LLM_KEY, expected_rc=0, **overrides):
        play = role_play("hindsight_server", drop_tasks=("Ensure /usr/local/libexec exists",))
        redirect_helper_copy(play["tasks"])
        variables = {
            "role_path": str(ROLE_DIR),
            "keel_exec_user": getpass.getuser(),
            "keel_enable_hindsight": True,
            "keel_node_role": "primary",
            "keel_hindsight_maple_binary": str(self.maple_binary),
            "keel_hindsight_state_dir": str(self.state),
            "keel_hindsight_quadlet_dir": str(self.quadlets),
            "keel_hindsight_systemd_user_dir": str(self.systemd_user),
            "keel_hindsight_containers_conf_dir": str(self.containers_conf_d),
            "keel_hindsight_runtime_dir": str(self.runtime),
            "keel_hindsight_env_helper": str(self.helper),
        }
        variables.update(overrides)
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "KEEL_HINDSIGHT_LLM_API_KEY": key,
            "ANSIBLE_DIFF_ALWAYS": "true",
        }
        result = run_playbook([play], variables, check_mode=check, env_overrides=env)
        if key:
            self.assertFalse(key in result.stdout + result.stderr, "LLM key leaked")
        token = self.state / "api-token"
        if token.exists():
            self.assertFalse(token.read_text().strip() in result.stdout + result.stderr,
                             "Hindsight API token leaked")
        self.assertEqual(result.returncode, expected_rc, result.stdout + result.stderr)
        return result

    def prepare_node(self, *, with_maple=True):
        (self.home / "tailscale-ip").write_text(f"{TAILSCALE_IP}\n")
        (self.runtime / "bus").touch()
        if with_maple:
            self.install_maple_binary()

    def service_actions(self):
        log = self.home / "systemctl.log"
        if not log.exists():
            return []
        return [line for line in log.read_text().splitlines()
                if not line.startswith(("--user show ", "--user is-enabled "))]

    def clear_service_log(self):
        (self.home / "systemctl.log").unlink(missing_ok=True)

    def test_enabled_primary_renders_and_starts_the_pinned_stack(self):
        self.prepare_node()
        self.run_role()
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.quadlets.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(self.helper.stat().st_mode), 0o755)
        self.assertEqual({unit.name for unit in self.quadlets.iterdir()}, {
            "keel-hindsight.network", "keel-hindsight-egress.network",
            "keel-hindsight-pgdata.volume",
            "keel-hindsight-cache.volume", "keel-hindsight-db.container",
            "keel-hindsight.container",
        })
        internal = (self.quadlets / "keel-hindsight.network").read_text()
        egress = (self.quadlets / "keel-hindsight-egress.network").read_text()
        db = (self.quadlets / "keel-hindsight-db.container").read_text()
        api = (self.quadlets / "keel-hindsight.container").read_text()
        proxy_unit = (self.systemd_user / "keel-hindsight-maple-proxy.service").read_text()
        pasta_conf = (self.containers_conf_d / "50-keel-hindsight.conf").read_text()
        self.assertIn("Image=docker.io/pgvector/pgvector:pg18@sha256:"
                      "63e9cea029fb69c2afb405eadc3e39e40d0619028d7745d203c04fd3352d3f2d", db)
        self.assertIn("Image=ghcr.io/vectorize-io/hindsight-api:1.4.1@sha256:"
                      "1725126377c91ae634eb2cdac6056f9344402780e89bbbc1b05b9df11b2b70fc", api)
        self.assertIn("Volume=keel-hindsight-pgdata.volume:/var/lib/postgresql\n", db)
        self.assertIn("HealthCmd=pg_isready -U hindsight -d hindsight -h 127.0.0.1\n", db)
        self.assertIn("Volume=keel-hindsight-cache.volume:/home/hindsight/.cache\n", api)
        self.assertNotIn("PublishPort", db)
        self.assertIn(f"PublishPort={TAILSCALE_IP}:8888:8888\n", api)
        self.assertEqual(api.count("PublishPort="), 1)
        self.assertIn("AddHost=keel-hindsight-maple-proxy:169.254.1.3\n", api)
        self.assertIn("Environment=HINDSIGHT_ENABLE_CP=false\n", api)
        self.assertIn("PodmanArgs=--shm-size=1g\n", api)
        self.assertIn("StopTimeout=60\n", api)
        self.assertIn("TimeoutStopSec=75\n", api)
        self.assertIn("NetworkName=keel-hindsight\n", internal)
        self.assertIn("Internal=true\n", internal)
        self.assertIn("NetworkName=keel-hindsight-egress\n", egress)
        self.assertIn("Driver=bridge\n", egress)
        self.assertNotIn("Internal=true", egress)
        self.assertEqual([line for line in db.splitlines() if line.startswith("Network=")],
                         ["Network=keel-hindsight.network"])
        self.assertIn("ContainerName=keel-hindsight-db\n", db)
        self.assertEqual([line for line in api.splitlines() if line.startswith("Network=")], [
            "Network=keel-hindsight-egress.network",
            "Network=keel-hindsight.network",
        ])
        self.assertIn(
            "ExecStart=%h/.local/bin/maple-agent proxy --host 127.0.0.1 --port 8889\n",
            proxy_unit,
        )
        self.assertIn("After=maple-agent.service\n", proxy_unit)
        self.assertIn("UMask=0077\n", proxy_unit)
        proxy_directives = "\n".join(
            line for line in proxy_unit.splitlines() if not line.startswith("#")
        )
        for forbidden in ("--api-key", "MAPLE_API_KEY", "--cors", "MAPLE_ENABLE_CORS",
                          "PartOf=", "Requires=maple-agent", "keel-activate-maple-agent"):
            self.assertNotIn(forbidden, proxy_directives)
        self.assertIn(
            'pasta_options = ["--map-gw", "--map-host-loopback", "169.254.1.3", {append = true}]\n',
            pasta_conf,
        )
        for unit in (db, proxy_unit, api):
            self.assertIn("WantedBy=default.target\n", unit)
        for dependency in ("After", "Requires"):
            self.assertIn(f"{dependency}=keel-hindsight-db.service\n", api)
            self.assertIn(f"{dependency}=keel-hindsight-maple-proxy.service\n", api)
        self.assertEqual(self.service_actions(), [
            "--user daemon-reload",
            "--user start keel-hindsight-db.service",
            "--user enable keel-hindsight-maple-proxy.service",
            "--user start keel-hindsight-maple-proxy.service",
            "--user start keel-hindsight.service",
        ])
        self.clear_service_log()
        self.assertEqual(changed_tasks(self.run_role()), [])
        self.assertEqual(self.service_actions(), [])

    def test_missing_or_non_executable_maple_agent_fails_clearly(self):
        self.prepare_node(with_maple=False)
        missing = self.run_role(expected_rc=2)
        self.assertIn("Maple Agent is missing or not executable", missing.stdout)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.quadlets.exists())
        self.assertFalse(self.systemd_user.exists())

        self.install_maple_binary(executable=False)
        non_exec = self.run_role(expected_rc=2)
        self.assertIn("Maple Agent is missing or not executable", non_exec.stdout)

        check_disabled_maple = self.run_role(
            check=True, key="", expected_rc=2, keel_enable_maple=False
        )
        self.assertIn("Maple Agent is missing or not executable", check_disabled_maple.stdout)

    def test_restoring_egress_quadlet_restarts_only_api(self):
        self.prepare_node()
        self.run_role()
        self.clear_service_log()
        (self.quadlets / "keel-hindsight-egress.network").unlink()

        self.run_role()

        self.assertEqual(self.service_actions(), [
            "--user daemon-reload",
            "--user restart keel-hindsight.service",
        ])

    def test_legacy_bridge_is_replaced_even_if_quadlets_are_already_rendered(self):
        self.prepare_node()
        self.run_role()
        self.clear_service_log()
        legacy = self.home / "legacy-network"
        legacy.touch()
        (self.home / "keel-hindsight-network.service.active").touch()

        self.run_role()

        self.assertFalse(legacy.exists())
        self.assertEqual(self.service_actions(), [
            "--user daemon-reload",
            "--user stop keel-hindsight-network.service",
            "podman network rm keel-hindsight",
            "--user start keel-hindsight-db.service",
            "--user start keel-hindsight.service",
        ])

    def test_migrating_from_legacy_proxy_container_removes_quadlet_and_image(self):
        self.prepare_node()
        self.quadlets.mkdir(parents=True)
        legacy_quadlet = self.quadlets / "keel-hindsight-maple-proxy.container"
        legacy_quadlet.write_text("[Container]\nImage=ghcr.io/mapleprivacylabs/maple-proxy:0.6.4\n")
        legacy_images = self.home / "legacy-proxy-images"
        legacy_images.write_text("deadbeef1234\ndeadbeef1234\n")
        for service in (
            "keel-hindsight-network.service",
            "keel-hindsight-db.service",
            "keel-hindsight-maple-proxy.service",
            "keel-hindsight.service",
        ):
            (self.home / f"{service}.active").touch()

        preview = self.run_role(check=True)
        self.assertIn("Remove the legacy Maple Proxy Quadlet", changed_tasks(preview))
        self.assertIn("Report that a real run would remove legacy Maple Proxy images",
                      changed_tasks(preview))
        self.assertTrue(legacy_quadlet.exists())
        self.assertTrue(legacy_images.exists())
        self.assertEqual(self.service_actions(), [])

        self.run_role()
        self.assertFalse(legacy_quadlet.exists())
        self.assertFalse(legacy_images.exists())
        self.assertTrue((self.systemd_user / "keel-hindsight-maple-proxy.service").exists())
        self.assertTrue((self.containers_conf_d / "50-keel-hindsight.conf").exists())
        self.assertEqual(self.service_actions(), [
            "--user stop keel-hindsight-maple-proxy.service",
            "--user daemon-reload",
            "podman image rm --force deadbeef1234",
            "--user daemon-reload",
            "--user stop keel-hindsight-network.service",
            "--user start keel-hindsight-db.service",
            "--user enable keel-hindsight-maple-proxy.service",
            "--user start keel-hindsight-maple-proxy.service",
            "--user start keel-hindsight.service",
        ])

        self.clear_service_log()
        self.assertEqual(changed_tasks(self.run_role()), [])
        self.assertEqual(self.service_actions(), [])

    def test_key_change_restarts_only_api_and_repeat_run_is_idempotent(self):
        self.prepare_node()
        self.run_role()
        self.clear_service_log()
        new_key = "fixture-replacement-llm-key"
        preview = self.run_role(check=True, key=new_key)
        self.assertIn("Apply the Hindsight API service", changed_tasks(preview))
        self.assertEqual(self.service_actions(), [])
        self.assertEqual(
            read_env(self.state / "server.env")["HINDSIGHT_API_LLM_API_KEY"],
            FAKE_LLM_KEY,
        )
        self.run_role(key=new_key)
        self.assertEqual(self.service_actions(), ["--user restart keel-hindsight.service"])
        self.clear_service_log()
        self.assertEqual(changed_tasks(self.run_role(key=new_key)), [])
        self.assertEqual(self.service_actions(), [])

    def test_retry_restarts_api_when_previous_run_stopped_after_writing_env(self):
        self.prepare_node()
        self.run_role()
        self.clear_service_log()
        failure = self.home / "fail-network-list"
        failure.touch()
        new_key = "fixture-replacement-llm-key"

        self.run_role(key=new_key, expected_rc=2)
        self.assertTrue(
            read_env(self.state / "server.env")["HINDSIGHT_API_LLM_API_KEY"] == new_key
        )
        self.assertEqual(self.service_actions(), [])
        failure.unlink()

        self.run_role(key=new_key)
        self.assertEqual(self.service_actions(), ["--user restart keel-hindsight.service"])

    def test_disabling_proxy_stops_disables_and_removes_it_and_updates_api(self):
        self.prepare_node()
        self.run_role()
        (self.home / "keel-hindsight-network.service.active").touch()
        self.clear_service_log()
        self.maple_binary.unlink()

        self.run_role(keel_enable_hindsight_maple_proxy=False)
        self.assertFalse((self.systemd_user / "keel-hindsight-maple-proxy.service").exists())
        self.assertFalse((self.containers_conf_d / "50-keel-hindsight.conf").exists())
        api = (self.quadlets / "keel-hindsight.container").read_text()
        self.assertNotIn("keel-hindsight-maple-proxy.service", api)
        self.assertNotIn("AddHost=keel-hindsight-maple-proxy", api)
        self.assertNotIn("HINDSIGHT_API_LLM_BASE_URL", read_env(self.state / "server.env"))
        self.assertEqual(self.service_actions(), [
            "--user disable keel-hindsight-maple-proxy.service",
            "--user stop keel-hindsight-maple-proxy.service",
            "--user daemon-reload",
            "--user stop keel-hindsight-network.service",
            "--user start keel-hindsight-db.service",
            "--user start keel-hindsight.service",
        ])

        self.clear_service_log()
        self.assertEqual(changed_tasks(self.run_role(keel_enable_hindsight_maple_proxy=False)), [])
        self.assertEqual(self.service_actions(), [])

    def test_real_run_waits_for_tailscale_without_configuring_anything(self):
        result = self.run_role(key="")
        self.assertIn("Tailscale has no IPv4", result.stdout)
        self.assertEqual(changed_tasks(result), [])
        self.assertFalse(self.state.exists())
        self.assertFalse(self.quadlets.exists())
        self.assertFalse(self.helper.exists())
        self.assertEqual(self.service_actions(), [])

    def test_fresh_check_mode_previews_changes_without_a_key_or_user_bus(self):
        result = self.run_role(check=True, key="")
        changes = changed_tasks(result)
        self.assertIn("Preview private Hindsight environment files", changes)
        self.assertIn("Render the Podman pasta loopback drop-in", changes)
        self.assertIn("Render the Maple Proxy user service", changes)
        self.assertIn("Render Hindsight Quadlets", changes)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.quadlets.exists())
        self.assertFalse(self.systemd_user.exists())
        self.assertFalse(self.containers_conf_d.exists())
        self.assertFalse(self.helper.exists())
        self.assertEqual(self.service_actions(), [])

    def test_worker_and_disabled_primary_do_not_probe_or_configure_hindsight(self):
        for settings in ({"keel_node_role": "worker"}, {"keel_enable_hindsight": False}):
            with self.subTest(settings=settings):
                result = self.run_role(key="", **settings)
                tasks = dict(task_results(result))
                self.assertTrue(tasks["Read the node's Tailscale IPv4"]["skipped"])
                self.assertEqual(changed_tasks(result), [])


@needs_ansible
class HindsightServerSecretArgvTest(unittest.TestCase):
    """Ansible renders environment: into the SSH command line, which any
    local user can read with ps (D-116)."""

    def test_llm_key_stays_out_of_ssh_command_lines(self):
        tasks = [find_task(load_role_yaml("hindsight_server", "tasks/main.yaml"),
                           "Prepare Hindsight's private environment files")]
        variables = {
            **load_role_yaml("hindsight_server", "defaults/main.yaml"),
            **load_role_yaml("hindsight_server", "vars/main.yaml"),
            "role_path": str(ROLE_DIR),
            "keel_exec_user": "keel",
        }
        for check in (False, True):
            with self.subTest(check=check):
                lines = ssh_exec_lines(tasks, variables, check_mode=check,
                                       env_overrides={"KEEL_HINDSIGHT_LLM_API_KEY": FAKE_LLM_KEY})
                self.assertTrue(lines, "no SSH command was logged")
                self.assertFalse([line for line in lines if FAKE_LLM_KEY in line])


if __name__ == "__main__":
    unittest.main()
