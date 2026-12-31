"""keel verify against stub tofu, age, bws, tailscale, and ssh.

For root@ probes the stub ssh returns configurable probe records (since the
real root probe inspects host /etc and mount points), except the
authorized_keys probe, which runs for real against fake authorized_keys
files. For exec_user@ probes the stub ssh executes the actual Bash probe
script keel sends on stdin against a temporary fake node $HOME and stubbed
node binaries (plus real git), so the real user-side checks run end to end.
"""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import time
import tempfile
import textwrap
import threading
import unittest
import zlib

import yaml

from tests.pty_support import run_pty

ROOT = Path(__file__).resolve().parents[1]
KEEL = ROOT / "keel/bin/keel"
KEEL_GUI_ENV = ROOT / "keel/ansible/roles/gui/files/keel-gui-env"
KEEL_PLAYWRIGHT_VARS = ROOT / "keel/ansible/roles/playwright/vars/main.yaml"


def png_bytes(width, height):
    """A minimal all-black PNG, so the probe's IHDR size check reads a real
    header."""
    def chunk(tag, body):
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", zlib.crc32(tag + body)))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = b"".join(b"\x00" + bytes(3 * width) for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


# What the stub cua-driver writes for a screenshot: a real 1920x1080 PNG.
CUA_SCREENSHOT_PNG = base64.b64encode(png_bytes(1920, 1080)).decode()


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_JQ = real_tool("jq")
REAL_GIT = shutil.which("git")

NODES = {
    "personal-1": {
        "public_ip": "198.51.100.10",
        "admin_user": "root",
        "exec_user": "agent",
    },
    "personal-2": {
        "public_ip": "198.51.100.11",
        "admin_user": "root",
        "exec_user": "agent",
    },
}

# Real throwaway ed25519 public keys: `keel verify` validates every key file
# in keys/ with ssh-keygen, the same check `keel init` runs.
FLEET_KEY_A = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e/CRAz5WlDCD/V9Dsn6Vm"
    " fixture-a@example"
)
FLEET_KEY_B = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGR8iRDiPApHwnPHbHcqwgDkumS1eQMC10k9B/c+nYBt"
    " fixture-b@example"
)

DEFAULT_ROOT_LINES = [
    "OK\tbtrfs mounts (/srv/agent-data, /nix, projects, .cache, .cargo, .local/share/containers)",
    "OK\tdnf5-automatic.timer active (reboot = never)",
    "OK\tnix-daemon active, flakes enabled, agent is untrusted client (nix (Nix) 2.24.0)",
    "NOTE\treboot required: no",
    "DONE\tTailscale: Running (100.64.0.10)",
]

SIGNING_PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIverifytest keel-personal-1"
SIGNING_PRIVKEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET-PRIVATE-MATERIAL\n-----END OPENSSH PRIVATE KEY-----\n"

RECORD_CALL = """\
import json, os, sys
from pathlib import Path
scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
call = {
    "command": Path(sys.argv[0]).name,
    "args": sys.argv[1:],
    "has_encryption": "TF_ENCRYPTION" in os.environ,
    "has_bws_token": "BWS_ACCESS_TOKEN" in os.environ,
}
with open(scratch / "calls.jsonl", "a") as log:
    log.write(json.dumps(call) + "\\n")
"""


def python_wrapper(real_python):
    """Run the real fleet_config.py helper while recording secret isolation."""
    return textwrap.dedent(f"""\
        #!{real_python}
        import json, os, sys
        from pathlib import Path
        scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
        call = {{
            "command": "python3",
            "args": sys.argv[1:],
            "has_encryption": "TF_ENCRYPTION" in os.environ,
            "has_bws_token": "BWS_ACCESS_TOKEN" in os.environ,
        }}
        with open(scratch / "calls.jsonl", "a") as log:
            log.write(json.dumps(call) + "\\n")
        os.execv({str(real_python)!r}, [{str(real_python)!r}, *sys.argv[1:]])
        """)


STUBS = {
    "tofu": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["version"]:
            print("OpenTofu v0.0.0-stub")
        elif sys.argv[2:] == ["output", "-json"]:
            raw_outputs = scratch / "tofu-outputs.json"
            if raw_outputs.exists():
                sys.stdout.write(raw_outputs.read_text())
            else:
                nodes = scratch / "nodes.json"
                if not nodes.exists():
                    sys.exit("No outputs found")
                outputs = {"nodes": {"value": json.loads(nodes.read_text())}}
                bucket = scratch / "kache_bucket.json"
                if bucket.exists():
                    outputs["kache_bucket"] = {
                        "value": json.loads(bucket.read_text())
                    }
                sys.stdout.write(json.dumps(outputs))
        """),
    "age": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("age-0.0-stub")
        elif sys.argv[1] == "--decrypt":
            print("fixture token")
        """),
    "age-plugin-yubikey": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("age-plugin-yubikey-0.0-stub")
        """),
    "bws": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("bws-0.0-stub")
        else:
            print(json.dumps([{
                "key": "tofu_state_passphrase",
                "value": "fixture state passphrase",
            }]))
        """),
    "ansible-playbook": RECORD_CALL + textwrap.dedent("""\
        if sys.argv[1:] == ["--version"]:
            print("ansible-playbook 0.0.0-stub")
        """),
    "tailscale": RECORD_CALL + textwrap.dedent("""\
        status = scratch / "tailscale-status.json"
        if not status.exists():
            sys.exit(1)
        sys.stdout.write(status.read_text())
        """),
    "ssh": RECORD_CALL + textwrap.dedent("""\
        import re
        import subprocess
        args = sys.argv[1:]
        destination = next((arg for arg in args if "@" in arg), "")
        user, address = destination.split("@", 1)
        remote_cmd = " ".join(args[args.index(destination) + 1:])
        probe_script = sys.stdin.read()

        config = json.loads((scratch / "ssh-config.json").read_text())
        if destination in config.get("fail_destinations", []) or address in config.get("fail_addresses", []):
            sys.exit(255)

        if user == "root":
            if "authorized_keys" in remote_cmd:
                # The authorized_keys probe runs for real; point the two file
                # arguments at the fake files instead of /root and /home.
                remote_cmd = remote_cmd.replace(
                    "/root/.ssh/authorized_keys",
                    config["root_authorized_keys"],
                )
                remote_cmd = re.sub(
                    r"/home/[^']*\\.ssh/authorized_keys",
                    config["exec_authorized_keys"],
                    remote_cmd,
                )
                result = subprocess.run(
                    ["bash", "-c", remote_cmd],
                    input=probe_script,
                    env={"PATH": "/usr/bin:/bin"},
                    text=True,
                )
                sys.exit(result.returncode)

            root_by_addr = config.get("root_lines", {})
            lines = root_by_addr.get(address, config.get("default_root_lines", []))
            for line in lines:
                print(line)
            sys.exit(0)

        node_home = config["node_homes"].get(address, config["default_node_home"])
        node_bin = config["node_bins"].get(address, config["default_node_bin"])
        env = {
            "HOME": node_home,
            "PATH": f"{node_bin}:/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
            "SSH_CONNECTION": "198.51.100.1 12345 198.51.100.10 22",
            "SSH_CLIENT": "198.51.100.1 12345 22",
            "SSH_TTY": "/dev/pts/0",
            "XDG_RUNTIME_DIR": f"{node_home}/run",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={node_home}/run/bus",
        }
        result = subprocess.run(
            ["bash", "-c", remote_cmd],
            input=probe_script,
            env=env,
            text=True,
        )
        sys.exit(result.returncode)
        """),
}


def write_exec(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


@unittest.skipUnless(REAL_JQ and REAL_GIT, "jq and git required")
class VerifyTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scratch = self.root / "personal"
        self.scratch.mkdir()
        self.tools = self.scratch / "tools"
        self.bin_dir = self.scratch / "bin"
        (self.tools / "bin").mkdir(parents=True)
        self.bin_dir.mkdir()

        for name in ("tofu", "age", "age-plugin-yubikey", "bws", "ansible-playbook"):
            self.write_stub(self.tools / f"bin/{name}", name)
        (self.tools / "bin/jq").symlink_to(REAL_JQ)
        write_exec(self.tools / "bin/python3", python_wrapper(sys.executable))
        self.write_stub(self.bin_dir / "ssh", "ssh")
        self.write_stub(self.bin_dir / "tailscale", "tailscale")

        (self.scratch / "main.tf").write_text("# existing fleet\n")
        self.write_nodes(NODES)
        self.write_key("keys/root/alex.pub")
        self.write_key("keys/agent/alex.pub")

        state = self.scratch / ".local/state/keel"
        for file in (state / "tokens/personal.age", state / "identities/personal.txt"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture")

        self.node_home = self.root / "fake-node-home"
        self.node_bin = self.root / "fake-node-bin"
        self.setup_healthy_node(self.node_home, self.node_bin)

        # Fake authorized_keys matching the fleet's keys; the ssh stub points
        # the authorized_keys probe at these instead of /root and /home.
        self.root_authorized_keys = (
            self.root / "fake-root-home" / ".ssh" / "authorized_keys"
        )
        self.exec_authorized_keys = self.node_home / ".ssh" / "authorized_keys"
        for authorized_keys in (self.root_authorized_keys,
                                 self.exec_authorized_keys):
            authorized_keys.parent.mkdir(parents=True, exist_ok=True)
            authorized_keys.write_text(FLEET_KEY_A + "\n")

        self.ssh_config = {
            "default_root_lines": list(DEFAULT_ROOT_LINES),
            "root_lines": {},
            "fail_destinations": [],
            "fail_addresses": [],
            "default_node_home": str(self.node_home),
            "default_node_bin": str(self.node_bin),
            "node_homes": {},
            "node_bins": {},
            "root_authorized_keys": str(self.root_authorized_keys),
            "exec_authorized_keys": str(self.exec_authorized_keys),
        }
        self.save_ssh_config()

        self.write_local_tailscale([
            {"HostName": "personal-1", "TailscaleIPs": ["100.64.0.10"], "Online": True},
            {"HostName": "personal-2", "TailscaleIPs": ["100.64.0.11"], "Online": True},
        ])

        self.environment = {
            "HOME": str(self.scratch),
            "PATH": f"{self.bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "KEEL_TOOLS": str(self.tools),
            "KEEL_TEST_SCRATCH": str(self.scratch),
        }

    def write_stub(self, path, name):
        write_exec(path, f"#!{sys.executable}\n" + STUBS[name])

    def write_nodes(self, nodes):
        (self.scratch / "nodes.json").write_text(json.dumps(nodes))

    def write_kache_bucket(self, bucket):
        (self.scratch / "kache_bucket.json").write_text(json.dumps(bucket))

    def write_tofu_outputs(self, outputs):
        (self.scratch / "tofu-outputs.json").write_text(json.dumps(outputs))

    def write_key(self, relative_path, line=FLEET_KEY_A + "\n"):
        path = self.scratch / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(line)

    def write_local_tailscale(self, peers=(), backend_state="Running"):
        status = {
            "BackendState": backend_state,
            "Peer": {f"nodekey:{i}": peer for i, peer in enumerate(peers)},
        }
        (self.scratch / "tailscale-status.json").write_text(json.dumps(status))

    def save_ssh_config(self):
        (self.scratch / "ssh-config.json").write_text(json.dumps(self.ssh_config))

    def setup_healthy_node(self, home, bin_dir, git_name="Alex Example",
                           git_email="alex@example.com", signing=True,
                           logged_in=False):
        home.mkdir(parents=True, exist_ok=True)
        bin_dir.mkdir(parents=True, exist_ok=True)
        local_bin = home / ".local/bin"
        local_bin.mkdir(parents=True, exist_ok=True)

        for tool in ("rg", "just", "shellcheck", "shfmt"):
            write_exec(local_bin / tool, f"#!/bin/bash\necho '{tool} 1.0.0'\n")

        # The Maple checks parse real JSON, so jq must be the real binary;
        # the unlink lets a second setup call on the same home relink it.
        (local_bin / "jq").unlink(missing_ok=True)
        (local_bin / "jq").symlink_to(REAL_JQ)
        write_exec(bin_dir / "uname", "#!/bin/sh\necho x86_64\n")
        write_exec(local_bin / "maple-agent", textwrap.dedent("""\
            #!/bin/bash
            case "$*" in
              --version) echo 'maple-agent 0.0.30' ;;
              'remote status') cat "$HOME/maple-remote-status.json" ;;
              *) exit 1 ;;
            esac
            """))
        (home / "maple-remote-status.json").write_text(json.dumps({
            "enabled": False, "ready": False, "error": None, "peers": {},
        }))
        # The installed Maple version is 0.0.30, so an equal feed prints no
        # note. Removing the file makes the probe's fetch fail.
        (home / "maple-feed.json").write_text(json.dumps({
            "manifest": json.dumps({"version": "0.0.30"}),
            "signature": "fixture",
        }))
        write_exec(bin_dir / "curl", '#!/bin/bash\ncat "$HOME/maple-feed.json"\n')

        write_exec(local_bin / "paseo", "#!/bin/bash\n[[ \"$*\" == --version ]] && echo 0.21.5\n")
        write_exec(bin_dir / "tailscale", textwrap.dedent("""\
            #!/bin/bash
            [[ "$*" == "ip -4" ]] && printf '100.64.0.10\\nfd7a:115c:a1e0::a\\n'
            """))
        (home / ".paseo").mkdir(exist_ok=True)
        (home / ".paseo/config.json").write_text(json.dumps({
            "daemon": {"listen": "100.64.0.10:6767", "relay": {"enabled": False}},
            "agents": {"providers": self.default_paseo_providers(home)},
        }))

        write_exec(
            bin_dir / "podman",
            f"#!/bin/bash\necho '{home}/.local/share/containers/storage'\n",
        )
        write_exec(bin_dir / "podman-compose", "#!/bin/bash\necho '1.0.0'\n")
        write_exec(local_bin / "kache", textwrap.dedent("""\
            #!/bin/bash
            case "$*" in
              --version) echo 'kache 2.4.0' ;;
              'doctor --json')
                touch "$HOME/kache-doctor-called"
                if [[ -f "$HOME/kache-doctor-exit.txt" ]]; then
                  exit "$(cat "$HOME/kache-doctor-exit.txt")"
                fi
                cat "$HOME/kache-doctor.json"
                ;;
              *) exit 1 ;;
            esac
            """))

        (home / ".config/kache").mkdir(parents=True, exist_ok=True)
        (home / ".config/kache/config.toml").write_text(
            f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = true\n'
        )
        (home / ".cargo").mkdir(parents=True, exist_ok=True)
        (home / ".cargo/config.toml").write_text(
            f'[build]\njobs = 4\nrustc-wrapper = "{home}/.local/bin/kache"\n'
        )

        auth_rc = "0" if logged_in else "1"
        write_exec(
            bin_dir / "gh",
            "#!/bin/bash\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo 'gh version 2.60.0'; exit 0; fi\n"
            f"if [[ \"$1\" == \"auth\" && \"$2\" == \"status\" ]]; then exit {auth_rc}; fi\n"
            "exit 1\n",
        )
        write_exec(
            local_bin / "claude",
            "#!/bin/bash\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo '2.1.332 (Claude Code)'; exit 0; fi\n"
            f"if [[ \"$1\" == \"auth\" && \"$2\" == \"status\" ]]; then exit {auth_rc}; fi\n"
            "exit 1\n",
        )
        write_exec(
            local_bin / "codex",
            "#!/bin/bash\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo 'codex-cli 0.172.0'; exit 0; fi\n"
            f"if [[ \"$1\" == \"login\" && \"$2\" == \"status\" ]]; then exit {auth_rc}; fi\n"
            "exit 1\n",
        )
        write_exec(
            local_bin / "agy",
            "#!/bin/bash\n"
            "export AGY_CLI_DISABLE_AUTO_UPDATE=true\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo '1.5.30'; exit 0; fi\n"
            f'if [[ "$*" == "login --status" ]]; then exit {auth_rc}; fi\n'
            "exit 1\n",
        )
        write_exec(
            bin_dir / "systemctl",
            "#!/bin/bash\nexit 0\n",
        )
        write_exec(bin_dir / "gnome-keyring-daemon", "#!/bin/bash\nexit 0\n")
        write_exec(bin_dir / "secret-tool", "#!/bin/bash\nexit 0\n")
        write_exec(bin_dir / "vim", "#!/bin/bash\necho 'VIM - Vi IMproved 9.1'\n")
        write_exec(local_bin / "keel-keyring-unlock", "#!/bin/bash\nexit 0\n")
        keyring_locked = "false" if logged_in else "true"
        write_exec(
            bin_dir / "busctl",
            "#!/bin/bash\n"
            'if [[ "$*" == *"org.freedesktop.secrets"* && "$*" == *" Locked" ]]; then\n'
            f'  echo "b {keyring_locked}"\n'
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
        )
        dbus_override = (
            home / ".local/share/dbus-1/services/org.freedesktop.secrets.service"
        )
        dbus_override.parent.mkdir(parents=True, exist_ok=True)
        dbus_override.write_text(
            "[D-BUS Service]\n"
            "Name=org.freedesktop.secrets\n"
            "Exec=/usr/bin/gnome-keyring-daemon --start --foreground --components=secrets\n"
            "SystemdService=gnome-keyring-daemon.service\n"
        )
        wants_link = (
            home / ".config/systemd/user/default.target.wants/gnome-keyring-daemon.service"
        )
        wants_link.parent.mkdir(parents=True, exist_ok=True)
        wants_link.unlink(missing_ok=True)
        wants_link.symlink_to("/usr/lib/systemd/user/gnome-keyring-daemon.service")

        # Real git config using include.path, matching roles/git.
        git_dir = home / ".config/git"
        git_dir.mkdir(parents=True, exist_ok=True)
        (git_dir / "keel-credentials.gitconfig").write_text(
            '[credential "https://github.com"]\n'
            "\thelper =\n"
            "\thelper = !/usr/bin/gh auth git-credential\n"
        )
        git_env = {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(
            [REAL_GIT, "config", "--global", "include.path",
             "~/.config/git/keel-credentials.gitconfig"],
            env=git_env, check=True,
        )
        if git_name:
            subprocess.run(
                [REAL_GIT, "config", "--global", "user.name", git_name],
                env=git_env, check=True,
            )
        if git_email:
            subprocess.run(
                [REAL_GIT, "config", "--global", "user.email", git_email],
                env=git_env, check=True,
            )
        if signing:
            ssh_dir = home / ".ssh"
            ssh_dir.mkdir(parents=True, exist_ok=True)
            priv = ssh_dir / "id_ed25519_signing"
            pub = ssh_dir / "id_ed25519_signing.pub"
            priv.write_text(SIGNING_PRIVKEY)
            priv.chmod(0o600)
            pub.write_text(SIGNING_PUBKEY + "\n")
            pub.chmod(0o644)
            for key, value in (
                ("gpg.format", "ssh"),
                ("commit.gpgsign", "true"),
                ("user.signingkey", str(pub)),
            ):
                subprocess.run(
                    [REAL_GIT, "config", "--global", key, value],
                    env=git_env, check=True,
                )

        # agentfiles checkout, links, and node.md.
        checkout = home / "projects/github.com/w3irdrobot/agentfiles"
        (checkout / ".git").mkdir(parents=True, exist_ok=True)
        (checkout / "instructions").mkdir(parents=True, exist_ok=True)
        agents_md = checkout / "instructions/AGENTS.md"
        agents_md.write_text("# Shared instructions\n")
        for rel in (
            ".agents/AGENTS.md",
            ".claude/CLAUDE.md",
            ".codex/AGENTS.md",
            ".gemini/config/AGENTS.md",
        ):
            dest = home / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink() or dest.exists():
                dest.unlink()
            dest.symlink_to(agents_md)
        node_md = home / ".config/agent-config/node.md"
        node_md.parent.mkdir(parents=True, exist_ok=True)
        node_md.write_text("# This execution node\n")

        self_yaml = home / ".config/capstan/self.yaml"
        self_yaml.parent.mkdir(parents=True, exist_ok=True)
        self_yaml.write_text(
            "os: linux\n"
            "arch: x86_64\n"
            "max_heavy: '2'\n"
            f"checkout_root: {home}/projects\n"
        )

    def keel(self, *args):
        return subprocess.run(
            [str(KEEL), *args],
            env=self.environment,
            cwd=self.scratch,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    def run_pty(self, *args, input_bytes=b""):
        return run_pty(
            [KEEL, *args],
            cwd=self.scratch,
            env=self.environment,
            input_bytes=input_bytes,
        )

    def calls(self, command=None):
        log = self.scratch / "calls.jsonl"
        if not log.exists():
            return []
        entries = [json.loads(line) for line in log.read_text().splitlines() if line]
        if command is None:
            return entries
        return [entry for entry in entries if entry["command"] == command]

    def test_help_documents_verify_syntax(self):
        result = self.keel("verify", "--help")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("verify [--fleet <dir>] [--bootstrap] [node]", result.stdout)

    def test_verify_never_prompts_for_keel_yaml(self):
        returncode, output = self.run_pty("verify", "personal-1")

        self.assertEqual(returncode, 0, output)
        self.assertNotIn("Git name", output)
        self.assertFalse((self.scratch / "keel.yaml").exists())

    def test_healthy_node_with_pending_logins_exits_zero_and_prints_checklist(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              git_name: "Alex Example"
              git_email: "alex@example.com"
              git_signing: true
            """))

        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

        out = result.stdout
        self.assertIn("keel verify: personal-1 [primary] (100.64.0.10)", out)
        self.assertIn("[ok] btrfs mounts", out)
        self.assertIn("[ok] dnf5-automatic.timer active (reboot = never)", out)
        self.assertIn("[ok] nix-daemon active, flakes enabled, agent is untrusted client", out)
        self.assertIn("[ok] node-tools: rg, just, shellcheck, shfmt, jq", out)
        self.assertIn("[ok] vim: VIM - Vi IMproved 9.1", out)
        self.assertIn("[ok] podman rootless healthy", out)
        self.assertIn("[ok] kache configured (kache 2.4.0", out)
        self.assertIn("[ok] git/gh configured (Alex Example <alex@example.com>, gh helper, ssh signing enabled)", out)
        self.assertIn("[ok] claude: 2.1.332 (Claude Code)", out)
        self.assertIn("[ok] codex: codex-cli 0.172.0", out)
        self.assertIn("[ok] agy: 1.5.30 (auto-update disabled)", out)
        self.assertIn("[ok] maple-agent: 0.0.30", out)
        self.assertIn("[ok] maple-agent.service active", out)
        self.assertIn("[todo] Maple Agent: remote access not enabled", out)
        self.assertIn("run `maple-agent login`, then `maple-agent remote enable` and pair", out)
        self.assertIn("[ok] paseo: 0.21.5", out)
        self.assertIn("[ok] paseo.service active", out)
        self.assertIn("[ok] paseo: listening on 100.64.0.10:6767", out)
        self.assertIn("[ok] paseo providers: claude, codex, antigravity, maple", out)
        self.assertIn("[note] paseo relay: off", out)
        self.assertIn("[todo] Paseo: ssh to node and run `paseo daemon set-password`", out)
        self.assertIn("[ok] agentfiles checkout, links, node.md, keel-agentfiles-sync.timer active", out)
        self.assertIn("[note] reboot required: no", out)
        self.assertIn(
            "[ok] authorized_keys hold exactly the fleet's keys (root and agent)",
            out,
        )

        self.assertIn("Manual checklist for personal-1:", out)
        self.assertIn("[done] Tailscale: Running (100.64.0.10)", out)
        self.assertIn("[todo] GitHub CLI: run `gh auth login --with-token`", out)
        self.assertIn(SIGNING_PUBKEY, out)
        self.assertIn("[todo] Claude Code: ssh to node and run `claude auth login`", out)
        self.assertIn("[todo] Codex: ssh to node and run `codex login --device-auth`", out)
        self.assertIn(
            "[todo] Antigravity: ssh to node and run "
            "`env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY agy login`", out,
        )

        # Private signing key must never appear anywhere in output.
        self.assertNotIn("PRIVATE KEY", out + result.stderr)
        self.assertNotIn("SECRET-PRIVATE-MATERIAL", out + result.stderr)

        # Verify SSH options and fleet key separation.
        ssh_calls = self.calls("ssh")
        self.assertEqual(len(ssh_calls), 3)
        root_calls = [call["args"] for call in ssh_calls
                      if "root@100.64.0.10" in call["args"]]
        agent_calls = [call["args"] for call in ssh_calls
                       if "agent@100.64.0.10" in call["args"]]
        self.assertEqual(len(root_calls), 2)
        self.assertEqual(len(agent_calls), 1)
        for args in (*root_calls, *agent_calls):
            self.assertIn("BatchMode=yes", args)
            self.assertIn("ConnectTimeout=10", args)
            self.assertIn("StrictHostKeyChecking=accept-new", args)
            self.assertIn("IdentitiesOnly=yes", args)
        for args in root_calls:
            self.assertTrue(
                any(a.endswith("keys/root/alex.pub") for a in args), args
            )
        agent_args = agent_calls[0]
        self.assertTrue(any(a.endswith("keys/agent/alex.pub") for a in agent_args))

    def test_secrets_unset_before_fleet_config_and_ssh(self):
        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

        tofu_calls = self.calls("tofu")
        self.assertEqual(len(tofu_calls), 1)
        self.assertTrue(tofu_calls[0]["has_encryption"])

        for command in ("python3", "ssh"):
            calls = self.calls(command)
            self.assertGreater(len(calls), 0, f"expected {command} calls")
            for call in calls:
                self.assertFalse(call["has_encryption"], f"TF_ENCRYPTION leaked to {command}")
                self.assertFalse(call["has_bws_token"], f"BWS_ACCESS_TOKEN leaked to {command}")

    def test_provisioned_root_failure_exits_nonzero(self):
        self.ssh_config["default_root_lines"] = [
            "OK\tbtrfs mounts (/srv/agent-data, /nix, projects, .cache, .cargo, .local/share/containers)",
            "FAIL\tdnf5-automatic.timer: timer not active",
            "OK\tnix-daemon active, flakes enabled, agent is untrusted client (nix (Nix) 2.24.0)",
            "NOTE\treboot required: no",
            "DONE\tTailscale: Running (100.64.0.10)",
        ]
        self.save_ssh_config()

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] dnf5-automatic.timer: timer not active", result.stdout)

    def test_provisioned_exec_failure_exits_nonzero(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  git_signing: true\n")
        # Loosen signing key permissions and strip auto-update guard from agy wrapper.
        (self.node_home / ".ssh/id_ed25519_signing").chmod(0o644)
        write_exec(self.node_home / ".local/bin/agy", "#!/bin/bash\necho '1.5.30'\n")

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] git/gh:", result.stdout)
        self.assertIn("expected 600", result.stdout)
        self.assertIn("[fail] agy:", result.stdout)
        self.assertIn("AGY_CLI_DISABLE_AUTO_UPDATE=true missing", result.stdout)

    def test_instruction_link_with_missing_target_fails(self):
        checkout = self.node_home / "projects/github.com/w3irdrobot/agentfiles"
        (checkout / "instructions/AGENTS.md").unlink()

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] agentfiles:", result.stdout)
        self.assertIn("link invalid: ~/.agents/AGENTS.md", result.stdout)

    def test_kache_settings_only_in_comments_fail(self):
        home = self.node_home
        (home / ".config/kache/config.toml").write_text(
            f'[cache]\n# local_store = "{home}/.cache/kache"\n'
        )
        (home / ".cargo/config.toml").write_text(
            f'[build]\njobs = 4  # rustc-wrapper = "{home}/.local/bin/kache"\n'
        )

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] kache:", result.stdout)
        self.assertIn("missing local_store", result.stdout)
        self.assertIn("missing rustc-wrapper", result.stdout)

    def test_kache_settings_with_suffixed_paths_fail(self):
        home = self.node_home
        (home / ".config/kache/config.toml").write_text(
            f'[cache]\nlocal_store = "{home}/.cache/kache-old"\nlocal_only = true\n'
        )
        (home / ".cargo/config.toml").write_text(
            f'[build]\njobs = 4\nrustc-wrapper = "{home}/.local/bin/kache-old"\n'
        )

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] kache:", result.stdout)
        self.assertIn("missing local_store", result.stdout)
        self.assertIn("missing rustc-wrapper", result.stdout)

    def write_kache_remote_fixture(
        self,
        bucket="personal-kache-20261221",
        region="us-east-2",
        prefix="artifacts",
        home=None,
        doctor_checks=None,
    ):
        target_home = home or self.node_home
        self.write_kache_bucket({
            "name": bucket,
            "arn": f"arn:aws:s3:::{bucket}",
            "region": region,
        })
        (target_home / ".config/kache/config.toml").write_text(textwrap.dedent(f"""\
            [cache]
            local_store = "{target_home}/.cache/kache"
            local_only = false

            [cache.remote]
            type = "s3"
            bucket = "{bucket}"
            region = "{region}"
            prefix = "{prefix}"
            """))
        if doctor_checks is None:
            doctor_checks = [
                {
                    "label": "Link layout",
                    "pass": False,
                    "optional": False,
                    "detail": "unrelated local check",
                },
                {
                    "label": "Remote",
                    "pass": True,
                    "optional": False,
                    "detail": f"s3://{bucket}/{prefix}",
                },
                {
                    "label": "Remote access",
                    "pass": True,
                    "optional": False,
                    "detail": "ok",
                },
            ]
        (target_home / "kache-doctor.json").write_text(
            json.dumps({"schema_version": 1, "command": "doctor", "checks": doctor_checks})
        )

    def test_kache_remote_passes_with_matching_config_and_doctor(self):
        self.write_kache_remote_fixture()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[ok] kache configured (kache 2.4.0, ~/.cache/kache, "
            "s3://personal-kache-20261221/artifacts, ~/.cargo/config.toml)",
            result.stdout,
        )
        self.assertTrue((self.node_home / "kache-doctor-called").exists())
        tofu_calls = self.calls("tofu")
        self.assertEqual(len(tofu_calls), 1)
        self.assertEqual(tofu_calls[0]["args"], ["-chdir=.", "output", "-json"])

    def test_kache_remote_custom_prefix_matches_config_and_doctor(self):
        (self.scratch / "keel.yaml").write_text(
            'defaults:\n  kache_remote_prefix: "team/rust"\n'
        )
        self.write_kache_remote_fixture(prefix="team/rust")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[ok] kache configured (kache 2.4.0, ~/.cache/kache, "
            "s3://personal-kache-20261221/team/rust, ~/.cargo/config.toml)",
            result.stdout,
        )

    def test_kache_remote_doctor_access_failure_fails_verify(self):
        self.write_kache_remote_fixture(doctor_checks=[
            {"label": "Remote", "pass": True, "detail": "s3://personal-kache-20261221/artifacts"},
            {"label": "Remote access", "pass": False, "detail": "NoSuchBucket: bucket missing"},
        ])

        result = self.keel("verify", "personal-1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] kache:", result.stdout)
        self.assertIn("NoSuchBucket: bucket missing", result.stdout)

    def test_kache_remote_doctor_remote_mismatch_fails_verify(self):
        cases = (
            (
                "wrong_url",
                {"label": "Remote", "pass": True, "detail": "s3://other-bucket/artifacts"},
                "s3://other-bucket/artifacts",
            ),
            (
                "remote_failed",
                {"label": "Remote", "pass": False, "detail": "invalid remote config"},
                "kache doctor Remote failed: invalid remote config",
            ),
        )
        for label, remote_check, expected in cases:
            with self.subTest(case=label):
                self.write_kache_remote_fixture(doctor_checks=[
                    remote_check,
                    {"label": "Remote access", "pass": True, "detail": "ok"},
                ])

                result = self.keel("verify", "personal-1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("[fail] kache:", result.stdout)
                self.assertIn(expected, result.stdout)

    def test_kache_remote_doctor_exit_and_parse_errors_fail_verify(self):
        cases = (
            ("nonzero_exit", "1", None, "failed (exit 1)"),
            ("timeout", "124", None, "timed out"),
            ("bad_json", None, "not json", "invalid JSON"),
            ("missing_checks", None, json.dumps({"schema_version": 1}), "missing checks"),
            (
                "missing_access_check",
                None,
                json.dumps({"checks": [
                    {"label": "Remote", "pass": True, "detail": "s3://personal-kache-20261221/artifacts"},
                ]}),
                "missing Remote access check",
            ),
        )
        for label, exit_code, payload, expected in cases:
            with self.subTest(case=label):
                self.write_kache_remote_fixture()
                exit_file = self.node_home / "kache-doctor-exit.txt"
                if exit_code is not None:
                    exit_file.write_text(exit_code + "\n")
                else:
                    exit_file.unlink(missing_ok=True)
                if payload is not None:
                    (self.node_home / "kache-doctor.json").write_text(payload)

                result = self.keel("verify", "personal-1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("[fail] kache:", result.stdout)
                self.assertIn(expected, result.stdout)

    def test_kache_remote_config_drift_fails_verify(self):
        home = self.node_home
        cases = (
            (
                "local_only_true",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = true\n'
                '[cache.remote]\ntype = "s3"\nbucket = "personal-kache-20261221"\n'
                'region = "us-east-2"\nprefix = "artifacts"\n',
                "local_only must be false",
            ),
            (
                "missing_remote_table",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n',
                "missing [cache.remote]",
            ),
            (
                "wrong_bucket",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n'
                '[cache.remote]\ntype = "s3"\nbucket = "wrong-bucket"\n'
                'region = "us-east-2"\nprefix = "artifacts"\n',
                "[cache.remote].bucket mismatch",
            ),
            (
                "wrong_region",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n'
                '[cache.remote]\ntype = "s3"\nbucket = "personal-kache-20261221"\n'
                'region = "us-west-2"\nprefix = "artifacts"\n',
                "[cache.remote].region mismatch",
            ),
            (
                "wrong_prefix",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n'
                '[cache.remote]\ntype = "s3"\nbucket = "personal-kache-20261221"\n'
                'region = "us-east-2"\nprefix = "other"\n',
                "[cache.remote].prefix mismatch",
            ),
            (
                "wrong_type",
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n'
                '[cache.remote]\ntype = "gcs"\nbucket = "personal-kache-20261221"\n'
                'region = "us-east-2"\nprefix = "artifacts"\n',
                "[cache.remote].type must be s3",
            ),
            (
                "invalid_toml",
                "[cache\nnot valid toml",
                "not valid TOML",
            ),
        )
        for label, config_text, expected in cases:
            with self.subTest(case=label):
                self.write_kache_remote_fixture()
                (home / ".config/kache/config.toml").write_text(config_text)

                result = self.keel("verify", "personal-1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("[fail] kache:", result.stdout)
                self.assertIn(expected, result.stdout)

    def test_kache_local_only_skips_doctor_when_bucket_absent_or_null(self):
        for label, write_null in (("absent", False), ("null", True)):
            with self.subTest(case=label):
                (self.node_home / "kache-doctor-called").unlink(missing_ok=True)
                bucket_file = self.scratch / "kache_bucket.json"
                if write_null:
                    self.write_kache_bucket(None)
                else:
                    bucket_file.unlink(missing_ok=True)

                result = self.keel("verify", "personal-1")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(
                    "[ok] kache configured (kache 2.4.0, ~/.cache/kache, ~/.cargo/config.toml)",
                    result.stdout,
                )
                self.assertFalse((self.node_home / "kache-doctor-called").exists())

    def test_kache_remote_false_per_node_runs_local_only_without_doctor(self):
        self.write_kache_bucket({
            "name": "personal-kache-20261221",
            "arn": "arn:aws:s3:::personal-kache-20261221",
            "region": "us-east-2",
        })
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-1:
                kache_remote: false
            """))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[ok] kache configured (kache 2.4.0, ~/.cache/kache, ~/.cargo/config.toml)",
            result.stdout,
        )
        self.assertFalse((self.node_home / "kache-doctor-called").exists())

    def test_kache_local_only_with_stale_remote_config_fails_verify(self):
        home = self.node_home
        cases = (
            (
                "local_only_false_no_bucket",
                False,
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n',
                "local_only must be true",
            ),
            (
                "stale_remote_table_no_bucket",
                False,
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = true\n'
                '[cache.remote]\ntype = "s3"\nbucket = "stale"\nregion = "us-east-2"\nprefix = "artifacts"\n',
                "must not define [cache.remote]",
            ),
            (
                "stale_remote_table_with_kache_remote_false",
                True,
                f'[cache]\nlocal_store = "{home}/.cache/kache"\nlocal_only = false\n'
                '[cache.remote]\ntype = "s3"\nbucket = "personal-kache-20261221"\n'
                'region = "us-east-2"\nprefix = "artifacts"\n',
                "must not define [cache.remote]",
            ),
        )
        for label, with_bucket, config_text, expected in cases:
            with self.subTest(case=label):
                (self.node_home / "kache-doctor-called").unlink(missing_ok=True)
                bucket_file = self.scratch / "kache_bucket.json"
                keel_yaml = self.scratch / "keel.yaml"
                if with_bucket:
                    self.write_kache_bucket({
                        "name": "personal-kache-20261221",
                        "arn": "arn:aws:s3:::personal-kache-20261221",
                        "region": "us-east-2",
                    })
                    keel_yaml.write_text("defaults:\n  kache_remote: false\n")
                else:
                    bucket_file.unlink(missing_ok=True)
                    keel_yaml.unlink(missing_ok=True)
                (home / ".config/kache/config.toml").write_text(config_text)

                result = self.keel("verify", "personal-1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("[fail] kache:", result.stdout)
                self.assertIn(expected, result.stdout)
                self.assertFalse((self.node_home / "kache-doctor-called").exists())

    def test_malformed_kache_bucket_output_fails_verify_before_ssh(self):
        cases = (
            ("non_object", "personal-kache"),
            ("missing_region", {"name": "personal-kache"}),
            ("empty_name", {"name": "", "region": "us-east-2"}),
        )
        for label, bad_bucket in cases:
            with self.subTest(case=label):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)
                self.write_kache_bucket(bad_bucket)

                result = self.keel("verify", "personal-1")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("kache_bucket output", result.stderr)
                self.assertEqual(self.calls("python3"), [])
                self.assertEqual(self.calls("ssh"), [])

    def test_ssh_connection_failure_exits_nonzero(self):
        self.ssh_config["fail_addresses"] = ["100.64.0.10"]
        self.save_ssh_config()

        result = self.keel("verify", "personal-1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] ssh root@100.64.0.10 failed", result.stdout)

    def test_disabled_roles_in_keel_yaml_are_skipped(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              podman: false
              kache: false
              git_signing: false
              claude: false
              codex: false
              agy: false
              maple: false
              paseo: false
              agentfiles_pull_timer: false
            """))

        # Remove artifacts for every disabled component so an unskipped check would fail.
        for path in (
            self.node_bin / "podman",
            self.node_bin / "podman-compose",
            self.node_home / ".local/bin/kache",
            self.node_home / ".config/kache/config.toml",
            self.node_home / ".cargo/config.toml",
            self.node_home / ".ssh/id_ed25519_signing",
            self.node_home / ".ssh/id_ed25519_signing.pub",
            self.node_home / ".local/bin/claude",
            self.node_home / ".local/bin/codex",
            self.node_home / ".local/bin/agy",
            self.node_home / ".local/bin/maple-agent",
            self.node_home / ".local/bin/paseo",
            self.node_home / ".paseo/config.json",
            self.node_home / ".claude/CLAUDE.md",
            self.node_home / ".codex/AGENTS.md",
            self.node_home / ".gemini/config/AGENTS.md",
        ):
            path.unlink()
        write_exec(
            self.node_bin / "systemctl",
            "#!/bin/bash\n"
            'if [[ "$*" == *gnome-keyring-daemon.* ]]; then exit 0; fi\n'
            "exit 3\n",
        )

        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        out = result.stdout
        self.assertIn("[ok] node-tools:", out)
        self.assertIn("[ok] git/gh configured (gh helper)", out)
        self.assertIn("[ok] agentfiles checkout, links, node.md\n", out)
        for skipped in (
            "podman", "kache", "claude", "codex", "agy",
            "GitHub signing key", "Claude Code", "Codex", "Antigravity",
            "maple-agent", "Maple Agent", "paseo", "Paseo",
            "anytype", "Anytype", "keel-agentfiles-sync.timer",
        ):
            self.assertNotIn(skipped, out)

    def test_maple_has_no_build_on_aarch64(self):
        write_exec(self.node_bin / "uname", "#!/bin/sh\necho aarch64\n")
        (self.node_home / ".local/bin/maple-agent").unlink()
        providers = self.default_paseo_providers(self.node_home)
        providers["maple"] = {"enabled": False}
        self.write_paseo_config(
            {"listen": "100.64.0.10:6767", "relay": {"enabled": False}},
            providers=providers,
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[note] Maple Agent: no Linux build for aarch64", result.stdout)
        self.assertIn("[ok] paseo providers: claude, codex, antigravity", result.stdout)
        self.assertNotIn("maple-agent.service", result.stdout)
        self.assertNotIn("[todo] Maple Agent", result.stdout)

    def test_maple_requires_enabled_ready_and_a_peer(self):
        cases = (
            (False, True, 1, "object", "[todo] Maple Agent: remote access not enabled"),
            (True, False, 1, "object", "[todo] Maple Agent: remote access not ready"),
            (True, True, 0, "object", "[todo] Maple Agent: no paired peers"),
            (True, True, 1, "object", "[done] Maple Agent: remote access ready, 1 paired"),
            (True, True, 2, "object", "[done] Maple Agent: remote access ready, 2 paired"),
            (True, True, 0, "array", "[todo] Maple Agent: no paired peers"),
            (True, True, 2, "array", "[done] Maple Agent: remote access ready, 2 paired"),
        )
        status = self.node_home / "maple-remote-status.json"
        for enabled, ready, count, shape, expected in cases:
            with self.subTest(enabled=enabled, ready=ready, count=count, shape=shape):
                if shape == "object":
                    peers = {
                        f"private-peer-id-{i}": {
                            "name": f"private-peer-name-{i}",
                            "grant": f"private-peer-grant-{i}",
                            "controls_this_computer": True,
                            "can_connect": False,
                            "pending_confirmation": None,
                        }
                        for i in range(count)
                    }
                else:
                    peers = [{"name": "private-peer-name", "id": "private-peer-id"}] * count
                status.write_text(json.dumps({
                    "name": "personal-1",
                    "endpoint": "private-endpoint-id",
                    "enabled": enabled, "ready": ready, "error": "private error detail",
                    "peers": peers,
                }))
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertNotIn("private-peer", result.stdout + result.stderr)
                self.assertNotIn("private-endpoint", result.stdout + result.stderr)
                self.assertNotIn("private error", result.stdout + result.stderr)

    def test_maple_unexpected_peers_type_stays_on_the_checklist(self):
        status = self.node_home / "maple-remote-status.json"
        for peers in (None, "unexpected", 1):
            with self.subTest(peers=peers):
                status.write_text(json.dumps({
                    "enabled": True, "ready": True, "error": None, "peers": peers,
                }))
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("[todo] Maple Agent: paired peer status unavailable", result.stdout)

    def test_maple_unavailable_remote_status_stays_on_the_checklist(self):
        status = self.node_home / "maple-remote-status.json"
        for raw in (None, "unexpected output"):
            with self.subTest(raw=raw):
                if raw is None:
                    status.unlink()
                else:
                    status.write_text(raw)
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("[todo] Maple Agent: remote status unavailable", result.stdout)

    def test_maple_uses_receipt_when_cli_has_no_version_flag(self):
        write_exec(self.node_home / ".local/bin/maple-agent", "#!/bin/sh\nexit 1\n")
        receipt = self.node_home / ".local/share/maple-agent-installer/prod.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"version": "0.0.29"}))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] maple-agent: 0.0.29", result.stdout)

    def test_maple_reads_bundle_json_when_the_receipt_has_no_version(self):
        # Real receipts identify the install but carry no version; the
        # app's bundle.json beside it holds the version.
        write_exec(self.node_home / ".local/bin/maple-agent", "#!/bin/sh\nexit 1\n")
        receipt = self.node_home / ".local/share/maple-agent-installer/prod.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"profile": "prod"}))
        bundle = self.node_home / ".local/maple-agent.app/bundle.json"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(json.dumps({"version": "0.0.29"}))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] maple-agent: 0.0.29", result.stdout)

    def test_missing_maple_cli_and_inactive_service_fail_verify(self):
        (self.node_home / ".local/bin/maple-agent").unlink()
        # The stub fails only for maple-agent.service, so the probe reports
        # it inactive while the agentfiles timer stays healthy.
        write_exec(self.node_bin / "systemctl", '#!/bin/bash\n[[ "${*: -1}" != maple-agent.service ]]\n')

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] maple-agent: installed version unavailable", result.stdout)
        self.assertIn("[fail] maple-agent.service not active", result.stdout)
        self.assertNotIn("maple-agent login", result.stdout)

    def test_maple_service_inactive_with_remote_status_available_fails_verify(self):
        # The stub fails only for maple-agent.service; the status file is
        # present, so the CLI answers and the service failure is real.
        write_exec(self.node_bin / "systemctl", '#!/bin/bash\n[[ "${*: -1}" != maple-agent.service ]]\n')

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] maple-agent.service not active", result.stdout)
        self.assertNotIn("waits for login", result.stdout)
        # The status is still parsed and reported.
        self.assertIn("[todo] Maple Agent: remote access not enabled", result.stdout)

    def test_maple_service_inactive_with_remote_status_unavailable_is_a_todo(self):
        (self.node_home / "maple-remote-status.json").unlink()
        write_exec(self.node_bin / "systemctl", '#!/bin/bash\n[[ "${*: -1}" != maple-agent.service ]]\n')

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[todo] maple-agent.service: waits for login; "
            "ssh to node, run `maple-agent login`, then `maple-agent remote enable` and pair",
            result.stdout,
        )
        self.assertNotIn("[fail] maple-agent.service", result.stdout)
        # The login step is named once, not repeated by the remote check.
        self.assertEqual(result.stdout.count("maple-agent login"), 1)

    def write_maple_feed(self, version):
        (self.node_home / "maple-feed.json").write_text(json.dumps({
            "manifest": json.dumps({"version": version}),
            "signature": "fixture",
        }))

    def test_maple_notes_a_newer_feed_version(self):
        self.write_maple_feed("0.0.31")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[note] maple-agent: 0.0.31 available; "
            "run `keel configure --upgrade maple personal-1`",
            result.stdout,
        )

    def test_maple_does_not_note_an_equal_or_older_feed_version(self):
        for version in ("0.0.30", "0.0.29"):
            with self.subTest(version=version):
                self.write_maple_feed(version)

                result = self.keel("verify", "personal-1")

                self.assertEqual(result.returncode, 0,
                                 result.stdout + result.stderr)
                self.assertNotIn("available; run", result.stdout)

    def test_maple_feed_failure_is_a_note_never_a_failure(self):
        (self.node_home / "maple-feed.json").unlink()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[note] maple-agent: update feed unavailable", result.stdout)

    def test_maple_feed_timeout_is_a_note_never_a_failure(self):
        # A feed that never answers must not hang the probe: the fetch is
        # bounded, and a timeout reaches the same note as any other failure.
        # Without the bound, the stub serves the feed and the note is absent.
        write_exec(self.node_bin / "curl", textwrap.dedent("""\
            #!/bin/bash
            for arg in "$@"; do
              if [[ "$arg" == "--max-time" || "$arg" == --max-time=* ]]; then
                exit 28  # curl's operation-timeout exit code
              fi
            done
            cat "$HOME/maple-feed.json"
            """))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[note] maple-agent: update feed unavailable", result.stdout)

    def test_maple_notes_a_staged_upgrade(self):
        stage = self.node_home / ".local/share/keel/maple-staged"
        (stage / "maple-agent.app").mkdir(parents=True)
        (stage / "staged-version").write_text("0.0.31\n")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[note] maple-agent: 0.0.31 staged; restart maple-agent.service to apply",
            result.stdout,
        )

    def test_maple_ignores_an_incomplete_stage(self):
        stage = self.node_home / ".local/share/keel/maple-staged"
        (stage / "maple-agent.app").mkdir(parents=True)

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("staged;", result.stdout)

    def default_paseo_providers(self, home):
        disabled = {"enabled": False}
        return {
            "claude": {"command": [f"{home}/.local/bin/claude"]},
            "codex": {"command": [f"{home}/.local/bin/codex"], "enabled": True},
            "antigravity": {"enabled": True},
            "copilot": disabled,
            "opencode": disabled,
            "muse": disabled,
            "mistral-vibe": disabled,
            "pi": disabled,
            "omp": disabled,
            "maple": {
                "extends": "acp",
                "label": "Maple Work",
                "command": [f"{home}/.local/bin/maple-agent", "acp"],
            },
        }

    def write_paseo_config(self, daemon, providers=None):
        if providers is None:
            providers = self.default_paseo_providers(self.node_home)
        config = {"daemon": daemon, "agents": {"providers": providers}}
        (self.node_home / ".paseo/config.json").write_text(json.dumps(config))

    def test_paseo_password_is_done_without_printing_the_hash(self):
        sentinel = "$2b$12$sentinel-password-hash-do-not-print"
        self.write_paseo_config({"listen": "100.64.0.10:6767", "auth": {"password": sentinel}})

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[done] Paseo: password set", result.stdout)
        self.assertNotIn("[todo] Paseo", result.stdout)
        self.assertNotIn(sentinel, result.stdout + result.stderr)

    def test_paseo_empty_or_missing_password_stays_on_the_checklist(self):
        for auth in ({"password": ""}, {"password": None}, {}):
            with self.subTest(auth=auth):
                self.write_paseo_config({"listen": "100.64.0.10:6767", "auth": auth})
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("[todo] Paseo: ssh to node and run `paseo daemon set-password`",
                              result.stdout)

    def test_paseo_listen_on_another_address_fails_verify(self):
        self.write_paseo_config({"listen": "127.0.0.1:6767"})

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] paseo: daemon.listen is not 100.64.0.10:6767; run `keel configure`",
                      result.stdout)

    def test_paseo_without_a_tailscale_ip_fails_verify(self):
        write_exec(self.node_bin / "tailscale", "#!/bin/sh\nexit 1\n")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] paseo: Tailscale IPv4 unavailable", result.stdout)

    def test_missing_paseo_cli_and_inactive_service_fail_verify(self):
        (self.node_home / ".local/bin/paseo").unlink()
        write_exec(self.node_bin / "systemctl", '#!/bin/bash\n[[ "${*: -1}" != paseo.service ]]\n')

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] paseo: paseo --version failed", result.stdout)
        self.assertIn("[fail] paseo.service not active", result.stdout)

    def test_paseo_relay_note_reports_on_and_off(self):
        for enabled, label in ((True, "on"), (False, "off")):
            with self.subTest(enabled=enabled):
                self.write_paseo_config({
                    "listen": "100.64.0.10:6767",
                    "relay": {"enabled": enabled},
                })
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"[note] paseo relay: {label}", result.stdout)

    def test_paseo_fails_when_enabled_provider_command_is_missing_or_not_executable(self):
        (self.node_home / ".local/bin/codex").chmod(0o644)
        (self.node_home / ".local/bin/agy").unlink()
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              codex: false
              agy: false
            """))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] paseo providers: missing or not executable:", result.stdout)
        self.assertIn(f"codex ({self.node_home}/.local/bin/codex)", result.stdout)
        self.assertIn("antigravity (agy)", result.stdout)

    def test_paseo_ignores_disabled_providers_when_checking_commands(self):
        (self.node_home / ".local/bin/codex").unlink()
        (self.node_home / ".local/bin/maple-agent").unlink()
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              codex: false
              maple: false
            """))
        providers = self.default_paseo_providers(self.node_home)
        providers["codex"] = {"enabled": False}
        providers["maple"] = {"enabled": False}
        self.write_paseo_config(
            {"listen": "100.64.0.10:6767", "relay": {"enabled": False}},
            providers=providers,
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] paseo providers: claude, antigravity", result.stdout)

    def test_paseo_fails_when_providers_map_is_missing(self):
        (self.node_home / ".paseo/config.json").write_text(json.dumps({
            "daemon": {"listen": "100.64.0.10:6767", "relay": {"enabled": False}},
        }))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] paseo providers: agents.providers missing", result.stdout)

    def redirect_anytype_port(self, port):
        """Point the exec probe's 127.0.0.1:31012 TCP check at a test port."""
        write_exec(
            self.node_bin / "python3",
            textwrap.dedent(f"""\
                #!{sys.executable}
                import os, sys
                args = list(sys.argv[1:])
                if args and args[-1] == "31012":
                    args[-1] = {str(port)!r}
                os.execv({str(sys.executable)!r}, [{str(sys.executable)!r}, *args])
                """),
        )

    def use_runner_python3(self):
        """Point the exec probe's python3 at this runner's, which has the
        PyYAML the backends.yaml check reads the file with."""
        write_exec(
            self.node_bin / "python3",
            textwrap.dedent(f"""\
                #!{sys.executable}
                import os, sys
                os.execv({str(sys.executable)!r}, [{str(sys.executable)!r}, *sys.argv[1:]])
                """),
        )

    def start_tcp_listener(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        self.addCleanup(listener.close)
        return listener.getsockname()[1]

    def closed_tcp_port(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_anytype_is_skipped_by_default(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("anytype", result.stdout)
        self.assertNotIn("Anytype", result.stdout)

    def test_anytype_verify_checks_cli_service_port_and_todo_checklist(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        write_exec(
            self.node_home / ".local/bin/anytype",
            textwrap.dedent("""\
                #!/bin/bash
                if [[ "$1" == "--version" ]]; then
                    echo 'anytype-cli v0.5.4 (2026-11-17 21:14:00)'
                    echo 'https://github.com/anyproto/anytype-cli/releases/tag/v0.5.4'
                    exit 0
                fi
                exit 1
                """),
        )
        self.redirect_anytype_port(self.start_tcp_listener())

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] anytype: anytype-cli v0.5.4 (2026-11-17 21:14:00)", result.stdout)
        self.assertIn("[ok] anytype.service active", result.stdout)
        self.assertIn("[ok] anytype: listening on 127.0.0.1:31012", result.stdout)
        self.assertIn(
            "[todo] Anytype: log in with the node's bot account, join the Space, "
            "and write ~/.config/capstan/anytype.yaml "
            "(see \"Anytype bot setup\" in keel/README.md)",
            result.stdout,
        )

    def test_anytype_yaml_present_is_done_without_printing_contents(self):
        sentinel = "ANYTYPE-API-KEY-SENTINEL-DO-NOT-PRINT"
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        write_exec(
            self.node_home / ".local/bin/anytype",
            "#!/bin/bash\n[[ \"$1\" == \"--version\" ]] && echo 'anytype-cli v0.5.4'\n",
        )
        self.redirect_anytype_port(self.start_tcp_listener())
        anytype_yaml = self.node_home / ".config/capstan/anytype.yaml"
        anytype_yaml.parent.mkdir(parents=True, exist_ok=True)
        anytype_yaml.write_text(f"spaces:\n  Personal:\n    api_key: {sentinel}\n")
        anytype_yaml.chmod(0o600)

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[done] Anytype: ~/.config/capstan/anytype.yaml present", result.stdout)
        self.assertNotIn("[todo] Anytype", result.stdout)
        self.assertNotIn(sentinel, result.stdout + result.stderr)

    def test_anytype_missing_cli_inactive_service_and_closed_port_fail_verify(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        write_exec(
            self.node_bin / "systemctl",
            '#!/bin/bash\n[[ "${*: -1}" != anytype.service ]]\n',
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] anytype: anytype --version failed", result.stdout)
        self.assertIn("[fail] anytype.service not active", result.stdout)
        self.assertIn("[fail] anytype: not listening on 127.0.0.1:31012", result.stdout)

    def write_anytype_cli(self, body):
        write_exec(self.node_home / ".local/bin/anytype", body)

    def anytype_status_stub(self, status_body, exit_code):
        # Mirrors the real v0.5.4 `anytype --json auth status`: a JSON
        # envelope on stdout and a non-zero exit when no account is logged in.
        return textwrap.dedent(f"""\
            #!/bin/bash
            if [[ "$1" == "--version" ]]; then
                echo 'anytype-cli v0.5.4 (2026-11-17 21:14:00)'
                exit 0
            fi
            if [[ "$1" == "--json" && "$2" == "auth" && "$3" == "status" ]]; then
                cat <<'JSON'
            {status_body}
            JSON
                exit {exit_code}
            fi
            exit 1
            """)

    def test_anytype_port_closed_with_no_account_is_a_todo(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        # Real v0.5.4 shape for a fresh HOME, with a sentinel in place of
        # the account identifiers it prints.
        status = json.dumps({
            "schema_version": 1,
            "state": "needs_input",
            "result": {
                "account": {
                    "authenticated": False,
                    "observation": "configured",
                    "name": "SENTINEL-ACCOUNT-NAME",
                    "account_key": "SENTINEL-ACCOUNT-KEY",
                },
            },
        })
        self.write_anytype_cli(self.anytype_status_stub(status, 2))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            '[todo] Anytype: no account logged in; see "Anytype bot setup" in keel/README.md',
            result.stdout,
        )
        self.assertNotIn("[fail] anytype: not listening", result.stdout)
        self.assertNotIn("SENTINEL-ACCOUNT-NAME", result.stdout + result.stderr)
        self.assertNotIn("SENTINEL-ACCOUNT-KEY", result.stdout + result.stderr)

    def test_anytype_port_closed_with_logged_in_account_fails(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        status = json.dumps({
            "schema_version": 1,
            "state": "ready",
            "result": {
                "account": {
                    "authenticated": True,
                    "observation": "configured",
                    "name": "SENTINEL-ACCOUNT-NAME",
                    "account_key": "SENTINEL-ACCOUNT-KEY",
                },
            },
        })
        self.write_anytype_cli(self.anytype_status_stub(status, 0))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] anytype: not listening on 127.0.0.1:31012", result.stdout)
        self.assertNotIn("[todo] Anytype: no account logged in", result.stdout)
        self.assertNotIn("SENTINEL-ACCOUNT-NAME", result.stdout + result.stderr)
        self.assertNotIn("SENTINEL-ACCOUNT-KEY", result.stdout + result.stderr)

    def test_anytype_port_closed_with_non_json_status_fails(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        self.write_anytype_cli(self.anytype_status_stub("auth status unavailable", 2))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] anytype: not listening on 127.0.0.1:31012", result.stdout)
        self.assertNotIn("[todo] Anytype: no account logged in", result.stdout)

    def test_anytype_port_closed_with_crashed_status_fails(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        status = json.dumps({"result": {"account": {"authenticated": False}}})
        self.write_anytype_cli(self.anytype_status_stub(status, 139))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] anytype: not listening on 127.0.0.1:31012", result.stdout)
        self.assertNotIn("[todo] Anytype: no account logged in", result.stdout)

    def test_anytype_auth_status_timeout_fails_verify(self):
        (self.scratch / "keel.yaml").write_text("defaults:\n  anytype: true\n")
        self.redirect_anytype_port(self.closed_tcp_port())
        # Keep the real timeout behavior, with a shorter wait for the test.
        write_exec(self.node_bin / "timeout", '#!/bin/bash\nshift\nexec /usr/bin/timeout 0.2 "$@"\n')
        self.write_anytype_cli(textwrap.dedent("""\
            #!/bin/bash
            if [[ "$1" == "--version" ]]; then
                echo 'anytype-cli v0.5.4 (2026-11-17 21:14:00)'
                exit 0
            fi
            if [[ "$1" == "--json" && "$2" == "auth" && "$3" == "status" ]]; then
                echo '{"result":{"account":{"authenticated":false}}}'
                exec sleep 60
            fi
            exit 1
            """))

        start = time.monotonic()
        result = self.keel("verify", "personal-1")
        elapsed = time.monotonic() - start

        self.assertLess(elapsed, 10, "verify should bound the auth status probe")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] anytype: not listening on 127.0.0.1:31012", result.stdout)
        self.assertNotIn("[todo] Anytype: no account logged in", result.stdout)

    def test_capstan_backends_check_is_skipped_when_the_setting_is_absent(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("capstan backends.yaml", result.stdout)

    def write_capstan_backends(self, repos):
        """Set capstan_backends in keel.yaml and write a matching node file."""
        (self.scratch / "keel.yaml").write_text(
            "defaults:\n  capstan_backends:\n"
            + "".join(f"    {repo}:\n      backend: anytype\n" for repo in repos)
        )
        backends = self.node_home / ".config/capstan/backends.yaml"
        backends.parent.mkdir(parents=True, exist_ok=True)
        backends.write_text(
            "repos:\n"
            + "".join(f"  {repo}:\n    backend: anytype\n" for repo in repos)
        )
        return backends

    def test_capstan_backends_ok_when_the_file_lists_the_same_repositories(self):
        self.use_runner_python3()
        for repos, expected in (
            (["github.com/w3irdrobot/agentfiles"], "1 repository"),
            (
                ["github.com/w3irdrobot/agentfiles", "github.com/w3irdrobot/other"],
                "2 repositories",
            ),
        ):
            with self.subTest(repos=len(repos)):
                self.write_capstan_backends(repos)

                result = self.keel("verify", "personal-1")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"[ok] capstan backends.yaml: {expected}", result.stdout)

    def test_capstan_backends_missing_file_fails_verify(self):
        (self.scratch / "keel.yaml").write_text(
            "defaults:\n"
            "  capstan_backends:\n"
            "    github.com/w3irdrobot/agentfiles:\n"
            "      backend: anytype\n"
            "      space: Personal\n"
        )
        self.use_runner_python3()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] capstan backends.yaml: ~/.config/capstan/backends.yaml missing; "
            "run `keel configure`",
            result.stdout,
        )

    def test_capstan_backends_different_repositories_fail_verify(self):
        self.use_runner_python3()
        self.write_capstan_backends(["github.com/w3irdrobot/agentfiles"])
        (self.node_home / ".config/capstan/backends.yaml").write_text(
            "repos:\n"
            "  github.com/w3irdrobot/other-repo:\n"
            "    backend: anytype\n"
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] capstan backends.yaml: repositories do not match keel.yaml; "
            "run `keel configure`",
            result.stdout,
        )

    def test_reboot_required_prints_note_without_failing(self):
        self.ssh_config["default_root_lines"] = [
            "OK\tbtrfs mounts (/srv/agent-data, /nix, projects, .cache, .cargo, .local/share/containers)",
            "OK\tdnf5-automatic.timer active (reboot = never)",
            "OK\tnix-daemon active, flakes enabled, agent is untrusted client (nix (Nix) 2.24.0)",
            "NOTE\treboot required: yes",
            "DONE\tTailscale: Running (100.64.0.10)",
        ]
        self.save_ssh_config()

        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("[note] reboot required: yes", result.stdout)

    def test_bootstrap_forces_public_ip_over_tailscale(self):
        result = self.keel("verify", "--bootstrap", "personal-1")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("keel verify: personal-1 [primary] (198.51.100.10)", result.stdout)
        ssh_calls = self.calls("ssh")
        self.assertEqual(len(ssh_calls), 3)
        self.assertIn("root@198.51.100.10", ssh_calls[0]["args"])
        self.assertIn("root@198.51.100.10", ssh_calls[1]["args"])
        self.assertIn("agent@198.51.100.10", ssh_calls[2]["args"])

    def test_omitting_node_verifies_all_nodes_in_sorted_order(self):
        result = self.keel("verify")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        pos1 = result.stdout.find("keel verify: personal-1 [primary] (100.64.0.10)")
        pos2 = result.stdout.find("keel verify: personal-2 [worker] (100.64.0.11)")
        self.assertGreaterEqual(pos1, 0)
        self.assertGreater(pos2, pos1)

    def test_role_override_changes_the_verify_header(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-2:
                role: primary
            """))

        result = self.keel("verify")

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("keel verify: personal-1 [worker] (100.64.0.10)", result.stdout)
        self.assertIn("keel verify: personal-2 [primary] (100.64.0.11)", result.stdout)

    def test_a_fleet_without_a_primary_fails_verify_before_ssh(self):
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            nodes:
              personal-1:
                role: worker
            """))

        result = self.keel("verify")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("set role: primary on one node", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    def test_unknown_node_fails_before_ssh(self):
        result = self.keel("verify", "missing-node")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no node named missing-node", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    def test_fleet_option_and_authenticated_checklist_items(self):
        self.setup_healthy_node(self.node_home, self.node_bin, logged_in=True)
        result = subprocess.run(
            [str(KEEL), "verify", "--fleet", str(self.scratch), "personal-1"],
            env=self.environment,
            cwd=self.root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("[done] GitHub CLI: authenticated", result.stdout)
        self.assertIn("[done] Claude Code: authenticated", result.stdout)
        self.assertIn("[done] Codex: authenticated", result.stdout)
        self.assertIn("[done] Antigravity: authenticated", result.stdout)

    def test_agy_file_login_only_counts_when_paseo_is_disabled(self):
        write_exec(
            self.node_home / ".local/bin/agy",
            "#!/bin/bash\n"
            "export AGY_CLI_DISABLE_AUTO_UPDATE=true\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo '1.5.30'; exit 0; fi\n"
            '[[ "$*" == "login --status" ]] || exit 1\n'
            '[[ -v SSH_CONNECTION || -v SSH_CLIENT || -v SSH_TTY ]]\n',
        )
        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[todo] Antigravity:", result.stdout)

        (self.scratch / "keel.yaml").write_text("defaults:\n  paseo: false\n")
        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[done] Antigravity: authenticated", result.stdout)

    def test_agy_login_status_timeout_falls_back_to_todo(self):
        write_exec(self.node_bin / "timeout", '#!/bin/bash\nshift\nexec /usr/bin/timeout 0.2 "$@"\n')
        write_exec(
            self.node_home / ".local/bin/agy",
            "#!/bin/bash\n"
            "export AGY_CLI_DISABLE_AUTO_UPDATE=true\n"
            "if [[ \"$1\" == \"--version\" ]]; then echo '1.5.30'; exit 0; fi\n"
            'if [[ "$*" == "login --status" ]]; then exec sleep 60; fi\n'
            "exit 1\n",
        )

        start = time.monotonic()
        result = self.keel("verify", "personal-1")
        elapsed = time.monotonic() - start

        self.assertLess(elapsed, 10, "verify should bound the agy login status probe")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] agy: 1.5.30 (auto-update disabled)", result.stdout)
        self.assertIn(
            "[todo] Antigravity: ssh to node and run "
            "`env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY agy login` to complete interactive sign-in",
            result.stdout,
        )

    def test_capstan_self_yaml_checked_on_primary_only(self):
        result = self.keel("verify", "personal-1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] capstan self.yaml: os=linux, arch=x86_64, max_heavy=2", result.stdout)

        (self.node_home / ".config/capstan/self.yaml").unlink()

        primary = self.keel("verify", "personal-1")
        self.assertEqual(primary.returncode, 1, primary.stdout + primary.stderr)
        self.assertIn(
            "[fail] capstan self.yaml: ~/.config/capstan/self.yaml missing; run `keel configure`",
            primary.stdout,
        )

        worker = self.keel("verify", "personal-2")
        self.assertEqual(worker.returncode, 0, worker.stdout + worker.stderr)
        self.assertNotIn("capstan self.yaml", worker.stdout)

    def test_capstan_self_yaml_skipped_when_capstan_or_paseo_disabled(self):
        (self.node_home / ".config/capstan/self.yaml").unlink()
        for keel_yaml in ("defaults:\n  capstan: false\n", "defaults:\n  paseo: false\n"):
            with self.subTest(keel_yaml=keel_yaml):
                (self.scratch / "keel.yaml").write_text(keel_yaml)
                result = self.keel("verify", "personal-1")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("capstan self.yaml", result.stdout)

    def test_capstan_self_yaml_invalid_tags_fail_verify(self):
        (self.node_home / ".config/capstan/self.yaml").write_text(
            "os: windows\nmax_heavy: lots\n"
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] capstan self.yaml:", result.stdout)
        self.assertIn("os must be one of linux, macos", result.stdout)
        self.assertIn("max_heavy must be a whole number", result.stdout)

    def test_rejects_extra_args_after_double_dash(self):
        result = self.keel("verify", "--", "--extra")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("takes no arguments after --", result.stderr)

    def test_extra_key_on_the_node_fails_verify(self):
        self.root_authorized_keys.write_text(
            FLEET_KEY_A + "\n"
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIhandaddedkey hand-added@example\n"
        )

        result = self.keel("verify", "personal-1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] authorized_keys:", result.stdout)
        self.assertIn("does not hold exactly the fleet's keys", result.stdout)

    def test_missing_key_on_the_node_fails_verify(self):
        self.exec_authorized_keys.write_text("")

        result = self.keel("verify", "personal-1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] authorized_keys:", result.stdout)
        self.assertIn("does not hold exactly the fleet's keys", result.stdout)

    def test_missing_authorized_keys_file_fails_verify(self):
        self.exec_authorized_keys.unlink()

        result = self.keel("verify", "personal-1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[fail] authorized_keys:", result.stdout)
        self.assertIn("is missing or unreadable", result.stdout)

    def test_key_match_ignores_comments_and_order(self):
        self.write_key("keys/root/zulu.pub", FLEET_KEY_B + "\n")
        self.write_key("keys/agent/zulu.pub", FLEET_KEY_B + "\n")
        # Both files hold the same two keys as the fleet, in the opposite
        # order and with unrelated comments.
        reversed_keys = "".join(
            f"ssh-ed25519 {key.split()[1]} node-{index}@example\n"
            for index, key in enumerate((FLEET_KEY_B, FLEET_KEY_A))
        )
        self.root_authorized_keys.write_text(reversed_keys)
        self.exec_authorized_keys.write_text(reversed_keys)

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn(
            "[ok] authorized_keys hold exactly the fleet's keys (root and agent)",
            result.stdout,
        )

    def test_key_file_without_a_trailing_newline_keeps_verify_accurate(self):
        # A newline-less .pub that sorts first must not merge into the next
        # key: the node holds both root keys as separate lines, and verify
        # still matches them.
        self.write_key("keys/root/aaron.pub", FLEET_KEY_B)
        self.root_authorized_keys.write_text(
            FLEET_KEY_B + "\n" + FLEET_KEY_A + "\n"
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn(
            "[ok] authorized_keys hold exactly the fleet's keys (root and agent)",
            result.stdout,
        )

    def test_invalid_fleet_key_file_fails_verify_before_ssh(self):
        self.write_key("keys/root/alex.pub", "not a key\n")

        result = self.keel("verify", "personal-1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not an OpenSSH public key", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    def install_gui_node(self):
        """A desktop that answers only with keel-gui-env's environment, so the
        checks pass only when the probe evaluates it."""
        (self.scratch / "keel.yaml").write_text("defaults:\n  gui: true\n")
        shutil.copy(KEEL_GUI_ENV, self.node_home / ".local/bin/keel-gui-env")
        write_exec(self.node_bin / "xdpyinfo", textwrap.dedent("""\
            #!/bin/bash
            [[ "$DISPLAY" == :1 && "$*" == "-display :1" ]] || exit 1
            echo 'name of display:    :1'
            echo '  dimensions:    1920x1080 pixels (508x286 millimeters)'
            """))
        write_exec(self.node_bin / "vulkaninfo", textwrap.dedent("""\
            #!/bin/bash
            [[ "$DISPLAY" == :1 && "$*" == --summary ]] || exit 1
            cat <<'SUMMARY'
            Devices:
            ========
            GPU0:
            \tdeviceType         = PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU
            \tdeviceName         = Example iGPU
            GPU1:
            \tdeviceType         = PHYSICAL_DEVICE_TYPE_CPU
            \tdeviceName         = llvmpipe (LLVM 22.1.8, 256 bits)
            SUMMARY
            """))
        write_exec(self.node_bin / "busctl", textwrap.dedent("""\
            #!/bin/bash
            session_bus="unix:path=/run/user/$(id -u)/bus"
            a11y_bus="unix:path=/run/user/$(id -u)/at-spi/bus"
            case "$1" in
              --user)
                [[ "$DBUS_SESSION_BUS_ADDRESS" == "$session_bus" && "$*" == *" GetAddress" ]] || exit 1
                echo "s \\"$a11y_bus\\""
                ;;
              --address=*)
                [[ "$1" == "--address=$a11y_bus" && "$*" == *" org.a11y.atspi.Registry "*" Ping" ]]
                ;;
              *) exit 1 ;;
            esac
            """))
        # The pinned cua-driver: --version for the report line, and one real
        # PNG through `call get_desktop_state` for the screenshot check.
        cua_stub = (
            '#!/bin/bash\n'
            'if [[ "$1 $2" == "call get_desktop_state" ]]; then\n'
            '  [[ "$3" == --screenshot-out-file && "$5" == "{}" && "$DISPLAY" == :1 ]] || exit 1\n'
            f"  echo '{CUA_SCREENSHOT_PNG}' | base64 -d > \"$4\"\n"
            "  echo '\"content\":[]'\n"
            '  exit 0\n'
            'fi\n'
            "case \"$*\" in\n"
            "  --version) echo 'cua-driver 0.76.7' ;;\n"
            '  *) exit 1 ;;\n'
            'esac\n'
        )
        write_exec(self.node_home / ".local/bin/cua-driver", cua_stub)
        # RPM Fusion's ffmpeg answering `ffmpeg -hide_banner -encoders`.
        write_exec(
            self.node_bin / "ffmpeg",
            '#!/bin/bash\n'
            '[[ "$1 $2" == "-hide_banner -encoders" ]] || exit 1\n'
            "echo ' V....D libx264 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10'\n",
        )

    def test_gui_is_skipped_by_default(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("gui", result.stdout)

    def test_gui_verify_checks_services_display_vulkan_accessibility_and_cua(self):
        self.install_gui_node()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for line in (
            "[ok] keel-gui-display.service active",
            "[ok] keel-gui-session.service active",
            "[ok] keel-gui-cua.service active",
            "[ok] gui: display :1 is 1920x1080",
            "[ok] gui: Vulkan CPU device llvmpipe (LLVM 22.1.8, 256 bits)",
            "[ok] gui: AT-SPI registry answering on the session bus",
            "[ok] gui: cua-driver 0.76.7",
            "[ok] gui: cua-driver screenshot is 1920x1080",
            "[ok] gui: ffmpeg has the libx264 encoder",
        ):
            self.assertIn(line, result.stdout)

    def test_gui_inactive_services_fail_verify(self):
        self.install_gui_node()
        write_exec(
            self.node_bin / "systemctl",
            '#!/bin/bash\n[[ "${*: -1}" != keel-gui-* ]]\n',
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] keel-gui-display.service not active", result.stdout)
        self.assertIn("[fail] keel-gui-session.service not active", result.stdout)
        self.assertIn("[fail] keel-gui-cua.service not active", result.stdout)

    def test_gui_wrong_display_size_fails_verify(self):
        self.install_gui_node()
        write_exec(
            self.node_bin / "xdpyinfo",
            "#!/bin/bash\necho '  dimensions:    1024x768 pixels (271x203 millimeters)'\n",
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] gui: display :1 is 1024x768, not 1920x1080", result.stdout)

    def test_gui_unreachable_display_fails_verify(self):
        self.install_gui_node()
        write_exec(self.node_bin / "xdpyinfo", "#!/bin/bash\nexit 1\n")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] gui: display :1 not answering", result.stdout)

    def test_gui_without_a_cpu_vulkan_device_fails_verify(self):
        self.install_gui_node()
        write_exec(self.node_bin / "vulkaninfo", textwrap.dedent("""\
            #!/bin/bash
            printf '\\tdeviceType = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU\\n'
            printf '\\tdeviceName = Example GPU\\n'
            """))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] gui: vulkaninfo lists no CPU (lavapipe) device", result.stdout)

    def test_gui_silent_accessibility_registry_fails_verify(self):
        self.install_gui_node()
        write_exec(self.node_bin / "busctl", "#!/bin/bash\nexit 1\n")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] gui: AT-SPI registry not answering on the session bus",
            result.stdout,
        )

    def test_gui_without_keel_gui_env_fails_verify(self):
        self.install_gui_node()
        (self.node_home / ".local/bin/keel-gui-env").unlink()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] gui: keel-gui-env missing or failed; run `keel configure`",
            result.stdout,
        )

    def test_gui_without_cua_driver_fails_verify(self):
        self.install_gui_node()
        (self.node_home / ".local/bin/cua-driver").unlink()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] gui: cua-driver missing; run `keel configure`",
            result.stdout,
        )

    def test_gui_failed_cua_screenshot_fails_verify(self):
        self.install_gui_node()
        write_exec(
            self.node_home / ".local/bin/cua-driver",
            '#!/bin/bash\n'
            "case \"$*\" in\n"
            "  --version) echo 'cua-driver 0.76.7' ;;\n"
            '  *) exit 1 ;;\n'
            'esac\n',
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] gui: cua-driver screenshot failed; run `cua-driver doctor`",
            result.stdout,
        )

    def test_gui_ffmpeg_without_libx264_fails_verify(self):
        self.install_gui_node()
        write_exec(
            self.node_bin / "ffmpeg",
            '#!/bin/bash\n'
            '[[ "$1 $2" == "-hide_banner -encoders" ]] || exit 1\n'
            "echo ' V....D libopenjpeg JPEG 2000'\n",
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] gui: ffmpeg lacks libx264; cua-driver recording needs "
            "RPM Fusion's ffmpeg; run `keel configure`",
            result.stdout,
        )

    def install_playwright_node(self, missing=()):
        """A node with `playwright: true` whose rpm answers for every package
        in the role's list except the named ones."""
        (self.scratch / "keel.yaml").write_text("defaults:\n  playwright: true\n")
        cases = "".join(f"  {name}) exit 1 ;;\n" for name in missing)
        write_exec(self.node_bin / "rpm", textwrap.dedent(f"""\
            #!/bin/bash
            [[ "$1" == -q ]] || exit 2
            case "$2" in
            {cases}esac
            exit 0
            """))

    def playwright_packages(self):
        return yaml.safe_load(KEEL_PLAYWRIGHT_VARS.read_text())[
            "keel_playwright_packages"
        ]

    def test_playwright_is_skipped_by_default(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("playwright", result.stdout)

    def test_playwright_all_packages_installed_passes_verify(self):
        self.install_playwright_node()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            f"[ok] playwright: all {len(self.playwright_packages())} "
            "browser runtime packages installed",
            result.stdout,
        )

    def test_playwright_missing_packages_fail_verify(self):
        self.install_playwright_node(missing=("gtk4", "nss"))

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        # The missing names come out in the role's list order.
        self.assertIn(
            "[fail] playwright: missing nss, gtk4; run `keel configure`",
            result.stdout,
        )

    HINDSIGHT_TOKEN = "fixture-hindsight-api-token"
    HINDSIGHT_URL = "http://100.64.0.10:8888"
    MAPLE_PROXY_URL = "http://127.0.0.1:8889"

    def hindsight_version(self):
        package = ROOT / "keel/ansible/roles/hindsight_client/files/hindsight/package.json"
        return json.loads(package.read_text())["dependencies"][
            "@vectorize-io/hindsight-coding-agents"]

    def start_hindsight_server(self, health=200, proxy_health=200, banks=200):
        """Answer the probe's requests through an HTTP proxy, so the fixed
        primary URL reaches this test without a hook in verify.sh."""
        requests = []
        proxy_health_url = f"{self.MAPLE_PROXY_URL}/health"

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                if self.path == proxy_health_url:
                    code = proxy_health
                elif self.path.endswith("/health"):
                    code = health
                else:
                    code = banks
                self.send_response(code)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        proxy = f"http://127.0.0.1:{server.server_address[1]}"
        write_exec(
            self.node_bin / "python3",
            textwrap.dedent(f"""\
                #!{sys.executable}
                import os, sys
                os.environ["http_proxy"] = {proxy!r}
                os.execv({str(sys.executable)!r}, [{str(sys.executable)!r}, *sys.argv[1:]])
                """),
        )
        return requests

    def install_hindsight_node(self, *, custom_mcp_name=False):
        (self.scratch / "keel.yaml").write_text("defaults:\n  hindsight: true\n")
        home = self.node_home
        version = self.hindsight_version()
        write_exec(home / ".local/bin/node", "#!/bin/bash\nexit 0\n")
        package = home / (
            f".local/share/hindsight/versions/{version}/node_modules/"
            "@vectorize-io/hindsight-coding-agents/package.json")
        package.parent.mkdir(parents=True)
        package.write_text(json.dumps({"version": version}))
        write_exec(
            home / ".local/bin/hindsight-coding-agents",
            f"#!/bin/sh\nexec node {home}/.local/share/hindsight/versions/{version}/x.js\n",
        )
        # Captured from the pinned installer by fixtures/generate_hindsight_wiring.py.
        wiring = json.loads((ROOT / "tests/fixtures/hindsight_wiring.json").read_text())
        files = wiring["default"]
        if custom_mcp_name:
            files.update(wiring["custom"])
        config = json.loads(files.pop(".hindsight/coding-agent.json"))
        config.update({
            "apiToken": self.HINDSIGHT_TOKEN,
            "autoUpdate": False,
            "optInOnly": True,
        })
        self.write_coding_agent_config(config)
        for relative, content in files.items():
            (home / relative).parent.mkdir(parents=True, exist_ok=True)
            (home / relative).write_text(content.replace("FIXTURE_HOME", str(home)))
        (home / ".claude/skills/hindsight-coding-agent").mkdir(parents=True)
        state = home / ".local/state/keel/hindsight"
        state.mkdir(parents=True)
        for name in ("db-password", "api-token", "db.env", "server.env"):
            (state / name).write_text("secret\n")
            (state / name).chmod(0o600)

    def write_coding_agent_config(self, config, mode=0o600):
        path = self.node_home / ".hindsight/coding-agent.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config))
        path.chmod(mode)

    def assert_token_never_leaves_the_node(self, result):
        self.assertNotIn(self.HINDSIGHT_TOKEN, result.stdout + result.stderr)
        for call in self.calls("ssh"):
            self.assertNotIn(self.HINDSIGHT_TOKEN, json.dumps(call["args"]))

    def test_hindsight_is_skipped_by_default(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("hindsight", result.stdout)

    def test_hindsight_primary_checks_server_and_client(self):
        self.install_hindsight_node()
        requests = self.start_hindsight_server()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for line in (
            "[ok] hindsight server: keel-hindsight-db, keel-hindsight-maple-proxy, keel-hindsight active",
            "[ok] hindsight server: state files are 0600",
            f"[ok] hindsight server: {self.HINDSIGHT_URL}/health returned 200",
            f"[ok] hindsight server: {self.MAPLE_PROXY_URL}/health returned 200",
            "[ok] hindsight client: node has node:sqlite",
            f"[ok] hindsight client: hindsight-coding-agents {self.hindsight_version()}",
            f"[ok] hindsight client: coding-agent.json -> {self.HINDSIGHT_URL}",
            "[ok] hindsight client: authenticated GET /v1/default/banks returned 200",
            "[ok] hindsight client: harnesses wired: claude-code, codex, antigravity-cli",
        ):
            self.assertIn(line, result.stdout)
        self.assertEqual(requests, [
            (f"{self.HINDSIGHT_URL}/health", None),
            (f"{self.MAPLE_PROXY_URL}/health", None),
            (f"{self.HINDSIGHT_URL}/v1/default/banks", f"Bearer {self.HINDSIGHT_TOKEN}"),
        ])
        self.assert_token_never_leaves_the_node(result)

    def test_hindsight_primary_skips_maple_proxy_checks_when_disabled(self):
        self.install_hindsight_node()
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              hindsight: true
              hindsight_maple_proxy: false
            """))
        requests = self.start_hindsight_server()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[ok] hindsight server: keel-hindsight-db, keel-hindsight active",
            result.stdout,
        )
        self.assertNotIn("keel-hindsight-maple-proxy", result.stdout)
        self.assertNotIn(self.MAPLE_PROXY_URL, result.stdout)
        self.assertEqual(requests, [
            (f"{self.HINDSIGHT_URL}/health", None),
            (f"{self.HINDSIGHT_URL}/v1/default/banks", f"Bearer {self.HINDSIGHT_TOKEN}"),
        ])

    def test_hindsight_worker_checks_only_the_client_against_the_primary(self):
        self.install_hindsight_node()
        (self.scratch / "keel.yaml").write_text(textwrap.dedent("""\
            defaults:
              hindsight: true
              agy: false
            """))
        requests = self.start_hindsight_server()

        result = self.keel("verify", "personal-2")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("hindsight server", result.stdout)
        self.assertIn("[ok] hindsight client: harnesses wired: claude-code, codex", result.stdout)
        self.assertEqual(requests, [
            (f"{self.HINDSIGHT_URL}/v1/default/banks", f"Bearer {self.HINDSIGHT_TOKEN}"),
        ])
        self.assert_token_never_leaves_the_node(result)

    def test_hindsight_server_failures_fail_verify(self):
        self.install_hindsight_node()
        self.start_hindsight_server(health=503, proxy_health=502)
        write_exec(self.node_bin / "systemctl", textwrap.dedent("""\
            #!/bin/bash
            [[ "$*" != *keel-hindsight.service* ]]
            """))
        (self.node_home / ".local/state/keel/hindsight/server.env").chmod(0o644)
        (self.node_home / ".local/state/keel/hindsight/api-token").unlink()

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for line in (
            "[fail] hindsight server: not active: keel-hindsight.service",
            "[fail] hindsight server: missing or not 0600 in ~/.local/state/keel/hindsight: api-token, server.env",
            f"[fail] hindsight server: {self.HINDSIGHT_URL}/health returned 503",
            f"[fail] hindsight server: {self.MAPLE_PROXY_URL}/health returned 502",
        ):
            self.assertIn(line, result.stdout)

    def test_hindsight_client_failures_fail_verify(self):
        self.install_hindsight_node()
        self.start_hindsight_server(banks=401)
        (self.node_home / ".codex/config.toml").write_text("")
        (self.node_home / ".local/bin/node").unlink()

        result = self.keel("verify", "personal-2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for line in (
            "[fail] hindsight client: ~/.local/bin/node is missing or lacks node:sqlite; run `keel configure`",
            "[fail] hindsight client: authenticated GET /v1/default/banks returned 401",
            "[fail] hindsight client: harnesses not wired: codex; run `keel configure`",
        ):
            self.assertIn(line, result.stdout)
        self.assert_token_never_leaves_the_node(result)

    def test_hindsight_claude_hooks_and_skill_without_mcp_fail_verify(self):
        self.install_hindsight_node()
        self.start_hindsight_server()
        (self.node_home / ".claude.json").unlink()

        result = self.keel("verify", "personal-2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] hindsight client: harnesses not wired: claude-code", result.stdout)

    def test_hindsight_codex_custom_mcp_name_passes_verify(self):
        self.install_hindsight_node(custom_mcp_name=True)
        self.start_hindsight_server()

        result = self.keel("verify", "personal-2")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[ok] hindsight client: harnesses wired: claude-code, codex", result.stdout)

    def test_hindsight_client_config_drift_fails_without_a_request(self):
        self.install_hindsight_node()
        requests = self.start_hindsight_server()
        self.write_coding_agent_config({
            "serverMode": "cloud",
            "apiUrl": "http://100.64.0.99:8888",
            "autoUpdate": True,
        }, mode=0o644)
        package = next((self.node_home / ".local/share/hindsight/versions").glob(
            "*/node_modules/@vectorize-io/hindsight-coding-agents/package.json"))
        package.write_text(json.dumps({"version": "0.0.1"}))

        result = self.keel("verify", "personal-2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] hindsight client: coding-agent.json: mode is 0644, not 0600; "
            'serverMode is not "self-hosted"; apiUrl is not http://100.64.0.10:8888; '
            "autoUpdate is not false; apiToken is missing; run `keel configure`",
            result.stdout,
        )
        self.assertIn(
            f"[fail] hindsight client: hindsight-coding-agents {self.hindsight_version()} "
            "is not installed and linked; run `keel configure`",
            result.stdout,
        )
        self.assertEqual(requests, [])

    def test_hindsight_worker_without_a_primary_peer_fails(self):
        self.install_hindsight_node()
        self.write_local_tailscale([
            {"HostName": "personal-2", "TailscaleIPs": ["100.64.0.11"], "Online": True},
        ])
        self.ssh_config["node_homes"] = {"198.51.100.11": str(self.node_home)}
        self.save_ssh_config()

        result = self.keel("verify", "--bootstrap", "personal-2")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] hindsight: the primary's Tailscale IPv4 is unavailable", result.stdout)

    def test_keyring_verify_reports_ok_on_healthy_node(self):
        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "[ok] keyring: gnome-keyring-daemon active, secret-tool and keel-keyring-unlock installed",
            result.stdout,
        )
        self.assertIn(
            "[todo] Keyring: locked; ssh to node and run `keel-keyring-unlock`",
            result.stdout,
        )

    def test_keyring_verify_checklist_reports_unlocked_and_uninitialized(self):
        write_exec(
            self.node_bin / "busctl",
            "#!/bin/bash\n"
            '[[ "$*" == *"org.freedesktop.secrets /org/freedesktop/secrets/aliases/default org.freedesktop.Secret.Collection Locked" ]] && echo "b false"\n',
        )
        unlocked = self.keel("verify", "personal-1")
        self.assertEqual(unlocked.returncode, 0, unlocked.stdout + unlocked.stderr)
        self.assertIn("[done] Keyring: unlocked", unlocked.stdout)
        self.assertNotIn("[todo] Keyring:", unlocked.stdout)

        write_exec(self.node_bin / "busctl", "#!/bin/bash\nexit 1\n")
        uninitialized = self.keel("verify", "personal-1")
        self.assertEqual(
            uninitialized.returncode, 0, uninitialized.stdout + uninitialized.stderr
        )
        self.assertIn(
            "[todo] Keyring: locked or not initialized; ssh to node and run `keel-keyring-unlock`",
            uninitialized.stdout,
        )

    def test_keyring_verify_reports_missing_override_wants_and_inactive_service(self):
        (
            self.node_home
            / ".local/share/dbus-1/services/org.freedesktop.secrets.service"
        ).unlink()
        (
            self.node_home
            / ".config/systemd/user/default.target.wants/gnome-keyring-daemon.service"
        ).unlink()
        write_exec(
            self.node_bin / "systemctl",
            "#!/bin/bash\n"
            'if [[ "$*" == *gnome-keyring-daemon.service* ]]; then exit 3; fi\n'
            "exit 0\n",
        )
        write_exec(
            self.node_bin / "busctl",
            "#!/bin/bash\n"
            'touch "$HOME/busctl-called"\n'
            "exit 1\n",
        )

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            "[fail] keyring: org.freedesktop.secrets D-Bus systemd override missing; "
            "default.target.wants/gnome-keyring-daemon.service link missing; "
            "gnome-keyring-daemon.service not active; run `keel configure`",
            result.stdout,
        )
        self.assertFalse((self.node_home / "busctl-called").exists())

    def test_broken_vim_fails_verify(self):
        write_exec(self.node_bin / "vim", "#!/bin/bash\nexit 1\n")

        result = self.keel("verify", "personal-1")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[fail] vim: vim --version failed; run `keel configure`", result.stdout)


if __name__ == "__main__":
    unittest.main()
