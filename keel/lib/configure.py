"""keel-configure: build the inventory and run the playbook on one node."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import fleet
import fleet_secrets

# Every node runs the foundation roles and agentfiles. The agent-tool roles
# between them come from the node's tools list.
FOUNDATION_ROLES = ("base", "nix", "runtime", "git")
TOOL_ROLES = ("codex", "claude", "agy", "maple", "paseo")
FINAL_ROLES = ("agentfiles",)
ALWAYS_ROLES = FOUNDATION_ROLES + FINAL_ROLES
ROLE_ORDER = FOUNDATION_ROLES + TOOL_ROLES + FINAL_ROLES

ANSIBLE_DIR = Path(__file__).resolve().parent.parent / "ansible"
ROLES_DIR = ANSIBLE_DIR / "roles"
PLAYBOOK = ANSIBLE_DIR / "site.yml"
ANSIBLE_CFG = ANSIBLE_DIR / "ansible.cfg"

SSH_ARGS = "-o BatchMode=yes -o StrictHostKeyChecking=accept-new"
ROLE_NAME = re.compile(r"[a-z][a-z0-9-]*\Z")
# Matches roles/base/defaults/main.yml; verify.py reuses this constant.
DEFAULT_EXECUTION_USER = "w3irdrobot"


class ConfigureError(Exception):
    """A failure safe to show the user; never carries a secret."""


def select_roles(tools):
    """Return the roles the node runs, in the order site.yml applies them."""
    wanted = set(ALWAYS_ROLES) | set(tools or [])
    return [role for role in ROLE_ORDER if role in wanted]


def missing_roles(role_names):
    """The selected roles with no directory or tasks file under roles/."""
    missing = []
    for name in role_names:
        tasks = ROLES_DIR / name / "tasks" / "main.yml"
        if not tasks.is_file():
            missing.append(name)
    return missing


def _secret_env(secrets):
    """Map secret names to environment variables; values never on argv."""
    env = {}
    seen = {}
    for name, value in secrets.items():
        key = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
        key = f"KEEL_SECRET_{key}"
        if key in seen:
            raise fleet_secrets.SecretsError(
                f"secrets {seen[key]!r} and {name!r} map to the same "
                f"{key} environment variable")
        seen[key] = name
        env[key] = value
    return env


def node_connection(node, *, command="keel-configure"):
    """How to reach the node. Returns (host, user)."""
    provider = node.get("provider")
    if provider == "adopt":
        adopt = node.get("adopt") or {}
        host = adopt.get("address")
        user = adopt.get("user") or "root"
        if not host:
            raise ConfigureError(
                f"node {node.get('name')!r} has no adopt.address")
        return host, user
    raise ConfigureError(
        f"node {node.get('name')!r} has provider {provider!r}: addresses of "
        f"created nodes come from OpenTofu output, which {command} "
        "does not read yet (ticket 014); only provider 'adopt' is "
        "supported today")


def inventory(node_name, host, user):
    connection = {
        "ansible_host": host,
        "ansible_user": user,
        "ansible_ssh_common_args": SSH_ARGS,
    }
    return {"all": {"hosts": {node_name: connection}}}


def _run_playbook(ansible_playbook, inventory, extra_vars, secret_env):
    """Run site.yml and return ansible-playbook's exit status."""
    with tempfile.TemporaryDirectory(prefix="keel-configure-") as staging:
        inventory_path = Path(staging) / "inventory.json"
        vars_path = Path(staging) / "vars.json"
        inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
        vars_path.write_text(json.dumps(extra_vars), encoding="utf-8")
        os.chmod(inventory_path, 0o600)
        os.chmod(vars_path, 0o600)

        env = os.environ.copy()
        # Verbose Ansible output prints task arguments, including any
        # environment block; drop the operator's verbosity knobs so a
        # stray ANSIBLE_VERBOSITY in the shell cannot echo secrets into
        # the log. keel-configure never passes -v itself.
        env.pop("ANSIBLE_VERBOSITY", None)
        env.pop("ANSIBLE_DEBUG", None)
        env.update(secret_env)
        env["ANSIBLE_CONFIG"] = str(ANSIBLE_CFG)
        command = [
            ansible_playbook, str(PLAYBOOK),
            "-i", str(inventory_path),
            "-e", f"@{vars_path}",
        ]
        try:
            result = subprocess.run(command, cwd=PLAYBOOK.parent, env=env,
                                    check=False)
        except OSError as error:
            raise ConfigureError("could not run ansible-playbook: "
                                 f"{error.strerror or error}") from None
        return result.returncode


def configure(argv):
    parser = argparse.ArgumentParser(
        prog="keel-configure",
        description="Apply Keel's roles to one node over SSH.")
    parser.add_argument("fleet_dir", type=Path,
                        help="the fleet directory (fleet.yaml and nodes/)")
    parser.add_argument("node", help="the node's name, matching its file")
    parser.add_argument("--role", metavar="NAME",
                        help="run only this role instead of the selection")
    parser.add_argument("--data-device", metavar="PATH",
                        help="block device for the Btrfs data volume "
                             "(for example /dev/sdb); without it the data "
                             "volume tasks are skipped")
    args = parser.parse_args(argv)

    if args.role is not None and not ROLE_NAME.fullmatch(args.role):
        print(f"keel-configure: invalid role name {args.role!r}",
              file=sys.stderr)
        return 2
    if args.data_device is not None and not args.data_device.startswith("/"):
        print("keel-configure: --data-device must be an absolute path",
              file=sys.stderr)
        return 2

    report = fleet.validate_fleet_dir(args.fleet_dir)
    if report.problems:
        for problem in report.problems:
            print(problem, file=sys.stderr)
        print(f"keel-configure: {len(report.problems)} problem(s) in "
              f"{args.fleet_dir}", file=sys.stderr)
        return 1
    try:
        fleet_file, nodes = fleet.load_fleet(args.fleet_dir)
    except ValueError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1

    node = nodes.get(args.node)
    if node is None:
        known = ", ".join(sorted(nodes)) or "none"
        print(f"keel-configure: no node named {args.node!r} in "
              f"{args.fleet_dir} (nodes: {known})", file=sys.stderr)
        return 1

    selected = select_roles(node.get("tools"))
    if args.role is not None:
        if args.role in selected:
            selected = [args.role]
        else:
            print(f"keel-configure: node {args.node!r} does not select "
                  f"role {args.role!r} (selected: {', '.join(selected)})",
                  file=sys.stderr)
            return 2

    missing = missing_roles(selected)
    if missing:
        for role in missing:
            print(f"keel-configure: role {role!r} has no directory at "
                  f"{ROLES_DIR / role}", file=sys.stderr)
        print("keel-configure: refusing to run; the node selects a role "
              "that does not exist yet", file=sys.stderr)
        return 1

    try:
        host, user = node_connection(node)
    except ConfigureError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1

    if args.data_device is None:
        print("keel-configure: no --data-device given; the base role will "
              "skip the data volume", file=sys.stderr)

    node_git = node.get("git") or {}
    fleet_secret_names = fleet_file.get("secrets") or []
    extra_vars = {
        "keel_node_name": args.node,
        "keel_provider": node.get("provider"),
        "keel_execution_user": DEFAULT_EXECUTION_USER,
        "keel_root_public_key": fleet_file["ssh_keys"]["root"],
        "keel_execution_public_key": fleet_file["ssh_keys"]["execution"],
        "keel_data_device": args.data_device or "",
        "keel_git_name": node_git.get("name", ""),
        "keel_git_email": node_git.get("email", ""),
        "keel_git_token_configured": fleet.GITHUB_TOKEN_SECRET in fleet_secret_names,
        "keel_roles": selected,
    }
    node_inventory = inventory(args.node, host, user)

    try:
        secrets = fleet_secrets.unlock(args.fleet_dir)
        secret_env = _secret_env(secrets)
        ansible_playbook = fleet_secrets.find_tool("ansible-playbook")
    except fleet_secrets.SecretsError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1

    try:
        return _run_playbook(ansible_playbook, node_inventory, extra_vars,
                             secret_env)
    except ConfigureError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1
