"""keel-configure: build the inventory and run the playbook on one node."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import create
import yaml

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

# The only secrets any role reads from the environment: the git role's gh
# token and the runtime role's cache credentials. Every other fleet secret
# (the state passphrase, the Proxmox token) is for keel's own commands and
# never reaches ansible-playbook, so a role cannot be handed a secret it
# never asked for.
ROLE_SECRETS = (
    fleet.GITHUB_TOKEN_SECRET,
    fleet.KACHE_S3_ACCESS_KEY_SECRET,
    fleet.KACHE_S3_SECRET_KEY_SECRET,
)

# How long keel-configure waits after the playbook for the node to answer
# SSH on its tailnet address before leaving the bootstrap rule alone (the
# node has just joined, so the peer list and sshd need a moment).
TAILNET_SSH_TIMEOUT_SECONDS = 120
TAILNET_SSH_POLL_SECONDS = 5
SSH_CONNECT_TIMEOUT_SECONDS = 15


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


def execution_user_default():
    """Return the execution user from the base role's defaults.

    keel-configure and keel-verify pass this one value to every role, so
    no role keeps a copy of its own.
    """
    path = ROLES_DIR / "base" / "defaults" / "main.yml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigureError(
            f"could not read {path}: {error.strerror or error}") from None
    except yaml.YAMLError as error:
        raise ConfigureError(f"{path}: invalid YAML: {error}") from None
    if not isinstance(data, dict):
        raise ConfigureError(f"{path}: expected a mapping at the top level")
    name = data.get("keel_execution_user")
    if not isinstance(name, str) or not name.strip():
        raise ConfigureError(
            f"{path}: keel_execution_user: missing or not a string")
    return name


def _secret_env(secrets):
    """Map secret names to KEEL_SECRET_* environment variables.

    The caller passes only ROLE_SECRETS; values never appear on argv.
    """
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


def tailnet_address(node_name):
    """The node's tailnet IPv4 address as seen from this machine, or None.

    The base role logs nodes in with --hostname <node name>, so the peer's
    HostName is the Keel node name. Any local tailscale problem (not
    installed, not logged in) also counts as "not found": without this
    machine on the tailnet, the node has no reachable tailnet address.

    Peers carry no freshness guarantee: a destroyed node's entry lingers
    offline. An online peer wins over an offline one, and when more than
    one online peer carries the node's name the ambiguity is fatal rather
    than silently picking one; the error names the matching peers and
    their addresses. An offline-only match counts as not found. Node names
    must be unique across every fleet sharing the tailnet for the lookup
    to be unambiguous.
    """
    try:
        tailscale = fleet_secrets.find_tool("tailscale")
    except fleet_secrets.SecretsError:
        return None
    result = subprocess.run(
        [tailscale, "status", "--json"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        return None
    try:
        status = json.loads(result.stdout)
    except ValueError:
        return None
    matches = []
    for peer in (status.get("Peer") or {}).values():
        hostname = str(peer.get("HostName") or "").lower()
        if hostname != node_name.lower():
            continue
        ipv4 = [address for address in (peer.get("TailscaleIPs") or [])
                if "." in address]
        if ipv4:
            matches.append((peer, ipv4[0]))

    online_matches = [(peer, address) for peer, address in matches
                      if peer.get("Online")]
    if len(online_matches) > 1:
        described = ", ".join(
            f"{peer.get('HostName')} "
            f"({peer.get('DNSName') or 'no DNS name'}): {address}"
            for peer, address in online_matches)
        raise ConfigureError(
            f"more than one online tailnet peer is named {node_name!r}: "
            f"{described}; remove the stale peer or rename the node")
    if online_matches:
        return online_matches[0][1]
    return None


def node_connection(node, *, command):
    """How to reach the node without unlocking secrets. Returns (host, user).

    Adopted machines use their file's address. Created nodes are reached
    over the tailnet (D-009); finding their bootstrap address requires
    the fleet's secrets. The command names itself in errors.
    """
    provider = node.get("provider")
    name = node.get("name")
    if provider == "adopt":
        adopt = node.get("adopt") or {}
        host = adopt.get("address")
        user = adopt.get("user") or "root"
        if not host:
            raise ConfigureError(
                f"node {name!r} has no adopt.address")
        return host, user
    if provider in fleet.CREATED_PROVIDERS:
        address = tailnet_address(name)
        if address is None:
            raise ConfigureError(
                f"node {name!r} is not on this tailnet; {command} reaches "
                "created nodes over the tailnet — run keel-configure first, "
                "and make sure this machine is logged in to the tailnet")
        return address, "root"
    raise ConfigureError(
        f"node {name!r} has provider {provider!r}: expected one of "
        f"{', '.join(fleet.PROVIDERS)}")


def created_node_connection(fleet_dir, node_name, provider, secrets, *,
                            tailnet_host=None):
    """(host, user, data_device, data_volume_id) for a node keel-create made.

    The node's tailnet address wins once it has joined (D-009): either the
    one the caller already resolved and passed as tailnet_host, or one looked
    up here. Otherwise the address comes from the fleet root's OpenTofu
    output. A node with no state entry was never created. A Proxmox node
    carries its attachment's stable by-id path as the data device; an AWS
    node carries its EBS volume ID, which the base role resolves to a
    device on the node, because Nitro guests have no stable device name.
    """
    passphrase = secrets.get(create.STATE_SECRET)
    if not passphrase:
        raise ConfigureError(
            f"the fleet's secrets have no {create.STATE_SECRET!r}; add it "
            "to fleet.yaml's secrets list and to the Bitwarden project")
    outputs = create.root_outputs(fleet_dir, passphrase)
    entry = (outputs.get(f"{provider}_nodes") or {}).get(node_name)
    if not isinstance(entry, dict):
        raise ConfigureError(
            f"no OpenTofu state entry for {node_name!r}; run keel-create first")
    host = tailnet_host or tailnet_address(node_name) or entry.get("address")
    if not isinstance(host, str) or not host:
        raise ConfigureError(
            f"the OpenTofu state entry for {node_name!r} has no address; "
            "run keel-create again")
    # Both cloud-init templates install the root key, and the base role
    # revokes the execution user's sudo grant. Older state names that
    # unprivileged user as admin_user, which is not what we log in as.
    user = "root"
    data_device = entry.get("data_device") or ""
    data_volume_id = entry.get("data_volume_id") or ""
    return host, user, data_device, data_volume_id


def inventory(node_name, host, user):
    connection = {
        "ansible_host": host,
        "ansible_user": user,
        "ansible_ssh_common_args": SSH_ARGS,
    }
    return {"all": {"hosts": {node_name: connection}}}


def ansible_playbook_env():
    """ansible-playbook's environment, minus operator settings that expose task output."""
    env = os.environ.copy()
    for setting in ("ANSIBLE_VERBOSITY", "ANSIBLE_DEBUG",
                    "ANSIBLE_LOG_PATH", "ANSIBLE_LOG_VERBOSITY"):
        env.pop(setting, None)
    env["ANSIBLE_CONFIG"] = str(ANSIBLE_CFG)
    return env


def _run_playbook(ansible_playbook, inventory, extra_vars, secret_env):
    """Run site.yml and return ansible-playbook's exit status."""
    with tempfile.TemporaryDirectory(prefix="keel-configure-") as staging:
        inventory_path = Path(staging) / "inventory.json"
        vars_path = Path(staging) / "vars.json"
        inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
        vars_path.write_text(json.dumps(extra_vars), encoding="utf-8")
        os.chmod(inventory_path, 0o600)
        os.chmod(vars_path, 0o600)

        env = ansible_playbook_env()
        env.update(secret_env)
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


def _ssh_check(user, address):
    """Whether the node answers SSH on this tailnet address, batch mode.

    Uses the operator's own SSH setup, like the Ansible run does: the fleet
    keys in the node file are the operator's keys.
    """
    try:
        ssh = fleet_secrets.find_tool("ssh")
    except fleet_secrets.SecretsError:
        return False
    result = subprocess.run(
        [ssh,
         "-o", "BatchMode=yes",
         "-o", "StrictHostKeyChecking=accept-new",
         "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT_SECONDS}",
         f"{user}@{address}", "true"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return result.returncode == 0


def _wait_for_tailnet_ssh(node_name, user):
    """Wait for the node to answer SSH on its tailnet address.

    Returns the address, or None when it never answers within the timeout:
    the bootstrap rule must not close on anything short of a working
    tailnet connection (D-009).
    """
    deadline = time.monotonic() + TAILNET_SSH_TIMEOUT_SECONDS
    while True:
        address = tailnet_address(node_name)
        if address is not None and _ssh_check(user, address):
            return address
        if time.monotonic() >= deadline:
            return None
        time.sleep(TAILNET_SSH_POLL_SECONDS)


def _close_bootstrap(fleet_dir, node_name, nodes, user, secrets):
    """Close the node's bootstrap rule once it answers over the tailnet.

    The port 22 rule comes out only after SSH to the node's tailnet address
    works from this machine (D-009); otherwise it stays open and the run
    says so. The plan is shown and applied only on a confirmation. A
    declined apply puts the recorded bootstrap state back as it was and
    fails the run: the rule is still open, and the operator asked for
    exactly that, so the exit status must not read as success.
    """
    tofu_dir = Path(fleet_dir) / create.TOFU_DIR
    bootstrap = create.read_bootstrap(tofu_dir)
    if node_name not in bootstrap:
        return 0

    address = _wait_for_tailnet_ssh(node_name, user)
    if address is None:
        print(f"keel-configure: {node_name} does not answer over the tailnet "
              "yet (this machine must be logged in to the tailnet too); the "
              "bootstrap SSH rule stays open. Finish the node's Tailscale "
              "login and rerun keel-configure.", file=sys.stderr)
        return 1

    print(f"keel-configure: {node_name} answers over the tailnet at {address}; "
          "rendering the bootstrap rule off")
    closed = {name: cidr for name, cidr in bootstrap.items()
              if name != node_name}
    create.write_input(fleet_dir, closed)
    applied = create.plan_and_apply(
        tofu_dir, secrets[create.STATE_SECRET],
        proxmox_token=create.proxmox_token(nodes, secrets))
    if not applied:
        # bootstrap.json still says the rule is open — it was never touched —
        # so only the generated input has to go back to what it said.
        create.write_input(fleet_dir, bootstrap)
        print(f"keel-configure: {node_name}'s bootstrap SSH rule is still "
              f"open (port 22 to {bootstrap[node_name]}); rerun "
              "keel-configure and confirm the plan to close it",
              file=sys.stderr)
        return 1
    create.write_bootstrap(tofu_dir, closed)
    return 0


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
                        help="block device for the Btrfs data volume of an "
                             "adopted machine (for example /dev/sdb); "
                             "created nodes take theirs from OpenTofu, and "
                             "without one the data volume tasks are skipped")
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
        secrets = fleet_secrets.unlock(args.fleet_dir)
        role_secrets = {
            name: secrets[name] for name in ROLE_SECRETS if name in secrets}
        secret_env = _secret_env(role_secrets)
        ansible_playbook = fleet_secrets.find_tool("ansible-playbook")
    except fleet_secrets.SecretsError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1

    provider = node.get("provider")
    data_device = args.data_device or ""
    data_volume_id = ""
    if provider == "adopt":
        try:
            host, user = node_connection(node, command="keel-configure")
        except ConfigureError as error:
            print(f"keel-configure: {error}", file=sys.stderr)
            return 1
        if args.data_device is None:
            print("keel-configure: no --data-device given; the base role "
                  "will skip the data volume", file=sys.stderr)
    else:
        if args.data_device is not None:
            print("keel-configure: --data-device is for adopted machines; "
                  "created nodes take their data volume from OpenTofu",
                  file=sys.stderr)
            return 2
        try:
            host, user, data_device, data_volume_id = created_node_connection(
                args.fleet_dir, args.node, provider, secrets)
        except (ConfigureError, create.CreateError) as error:
            print(f"keel-configure: {error}", file=sys.stderr)
            return 1
        if not data_device and not data_volume_id:
            print("keel-configure: the OpenTofu state entry has no data "
                  "device; the base role will skip the data volume",
                  file=sys.stderr)

    node_git = node.get("git") or {}
    node_agentfiles = node.get("agentfiles") or {}
    fleet_secret_names = fleet_file.get("secrets") or []

    try:
        execution_user = execution_user_default()
    except ConfigureError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1

    extra_vars = {
        "keel_node_name": args.node,
        "keel_provider": provider,
        "keel_root_public_key": fleet_file["ssh_keys"]["root"],
        "keel_execution_public_key": fleet_file["ssh_keys"]["execution"],
        "keel_data_device": data_device,
        "keel_data_volume_id": data_volume_id,
        "keel_git_name": node_git.get("name", ""),
        "keel_git_email": node_git.get("email", ""),
        "keel_git_token_configured": fleet.GITHUB_TOKEN_SECRET in fleet_secret_names,
        "keel_roles": selected,
        "keel_tools": list(node.get("tools") or []),
        "keel_execution_user": execution_user,
        "keel_kache": node.get("kache") or {},
        "keel_agentfiles_revision": node_agentfiles.get("revision", "main"),
        "keel_agentfiles_pull_timer": node_agentfiles.get("pull_timer", False),
    }
    node_inventory = inventory(args.node, host, user)

    try:
        returncode = _run_playbook(ansible_playbook, node_inventory,
                                   extra_vars, secret_env)
    except ConfigureError as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1
    if returncode != 0:
        return returncode

    # The bootstrap rule closes only after the playbook logged the node
    # into the tailnet and the node answers there (D-009).
    if provider != "aws":
        return returncode
    try:
        return _close_bootstrap(args.fleet_dir, args.node, nodes, user,
                                secrets)
    except (ConfigureError, create.CreateError) as error:
        print(f"keel-configure: {error}", file=sys.stderr)
        return 1
