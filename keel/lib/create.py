"""keel-create: turn node files into OpenTofu input, plan, and apply.

The fleet's OpenTofu root is generated once and its input is regenerated on
every run, so the node files stay the source of truth. The state passphrase
reaches OpenTofu through the environment only, and no secret is ever a
module input, an argument, or a file in the fleet directory.
"""

import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

import fleet
import fleet_secrets
import yaml

TOFU_DIR = "tofu"
INPUT_FILE = "nodes.auto.tfvars.json"
BOOTSTRAP_FILE = "bootstrap.json"
PLAN_FILE = "keel.tfplan"
ROOT_FILE = "main.tf"

# The fleet's state passphrase is the Bitwarden secret with this name.
STATE_SECRET = "state-passphrase"
# OpenTofu reads TF_VAR_<name> for var.<name>; the variable is declared in
# the generated root and has no default, so tofu refuses to run without it.
PASSPHRASE_VARIABLE = "TF_VAR_state_passphrase"
PROXMOX_TOKEN_VARIABLE = "PROXMOX_VE_API_TOKEN"

# An agentfiles checkout to take the tofu modules from as local paths,
# instead of pinning the origin revision. For trying keel out; tests use it.
CHECKOUT_VARIABLE = "KEEL_MODULE_CHECKOUT"
# The operator's public address, for the bootstrap rule's single CIDR.
PUBLIC_IP_VARIABLE = "KEEL_PUBLIC_IP"
IP_URL = "https://checkip.amazonaws.com"
IP_TIMEOUT_SECONDS = 10
# Prefix length that makes a CIDR cover exactly one address.
IPV4_HOST_PREFIX = 32

ROOT_TEMPLATE = Path(__file__).resolve().parents[1] / "tofu" / "root-template"
MODULE_PATHS = {
    "aws_network": "keel/tofu/modules/aws-network",
    "aws_node": "keel/tofu/modules/aws-node",
    "proxmox_node": "keel/tofu/modules/proxmox-node",
}


class CreateError(Exception):
    """A failure safe to show; never carries a secret value."""


def _read_mapping(path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise CreateError(f"{path}: invalid YAML") from None
    except OSError as error:
        raise CreateError(f"{path}: {error.strerror or 'cannot read'}") from None
    if not isinstance(data, dict):
        raise CreateError(f"{path}: expected a mapping at the top level")
    return data


def _read_node_files(fleet_dir):
    """The fleet's node files, keyed by name."""
    nodes_dir = Path(fleet_dir) / "nodes"
    return {
        path.stem: _read_mapping(path)
        for path in sorted(nodes_dir.iterdir())
        if path.suffix in (".yaml", ".yml") and path.is_file()
    }


def _provider_nodes(nodes, provider):
    return {name: node for name, node in nodes.items()
            if node.get("provider") == provider}


def render_fleet_input(fleet_dir, bootstrap_cidrs):
    """Render the inputs for providers in the fleet. Omit adopted machines."""
    fleet_file = Path(fleet_dir) / "fleet.yaml"
    fleet_data = _read_mapping(fleet_file)
    ssh_keys = fleet_data.get("ssh_keys")
    if not isinstance(ssh_keys, dict):
        raise CreateError(f"{fleet_file}: ssh_keys: missing")

    nodes = _read_node_files(fleet_dir)
    aws_nodes = _provider_nodes(nodes, "aws")
    proxmox_nodes = _provider_nodes(nodes, "proxmox")

    values = {
        "fleet_name": fleet_secrets.fleet_name(fleet_dir),
        "ssh_root_key": ssh_keys["root"],
        "ssh_execution_key": ssh_keys["execution"],
    }
    if aws_nodes:
        region, rendered = _render_aws_nodes(aws_nodes)
        values.update(
            aws_region=region,
            aws_nodes=rendered,
            bootstrap_cidrs={name: cidr for name, cidr in sorted(bootstrap_cidrs.items())
                             if name in aws_nodes},
        )
    if proxmox_nodes:
        values.update(
            proxmox_endpoint=fleet_data["proxmox"]["endpoint"],
            proxmox_nodes={name: node["proxmox"] for name, node in proxmox_nodes.items()},
        )
    return values


def _render_aws_nodes(aws_nodes):
    regions = {node["aws"]["region"] for node in aws_nodes.values()}
    if len(regions) > 1:
        listing = ", ".join(sorted(regions))
        raise CreateError(f"aws nodes span several regions ({listing}); "
                          "one region per fleet for now")

    rendered = {}
    for name, node in sorted(aws_nodes.items()):
        aws = node["aws"]
        entry = {
            "instance_type": aws["instance_type"],
            "root_gb": aws["root_gb"],
            "data_gb": aws["data_gb"],
        }
        kache = node.get("kache")
        if isinstance(kache, dict) and kache.get("bucket"):
            entry["kache_bucket"] = kache["bucket"]
        rendered[name] = entry

    return next(iter(regions)), rendered


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def write_input(fleet_dir, bootstrap_cidrs):
    """Write nodes.auto.tfvars.json from the fleet files and bootstrap CIDRs."""
    values = render_fleet_input(fleet_dir, bootstrap_cidrs)
    _write_json(Path(fleet_dir) / TOFU_DIR / INPUT_FILE, values)


def read_bootstrap(tofu_dir):
    """The saved bootstrap CIDRs, node name to CIDR; {} before the first run."""
    path = Path(tofu_dir) / BOOTSTRAP_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise CreateError(f"{path}: {error.strerror or 'cannot read'}") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise CreateError(f"{path}: invalid JSON; delete it and rerun") from None
    # JSON object keys are always strings, so only the values need checking.
    maps_to_strings = isinstance(data, dict) and all(
        isinstance(cidr, str) for cidr in data.values())
    if not maps_to_strings:
        raise CreateError(f"{path}: expected node names mapped to CIDR strings")
    return data


def write_bootstrap(tofu_dir, bootstrap):
    """Save the bootstrap CIDRs, node name to CIDR."""
    _write_json(Path(tofu_dir) / BOOTSTRAP_FILE, bootstrap)


def _git(repo, *arguments):
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        raise CreateError(f"could not run git in {repo}")
    return result.stdout.decode("utf-8", "replace").strip()


def _https_url(url):
    """An https URL for the origin, from an https or GitHub SSH remote."""
    if url.startswith("https://"):
        return url
    ssh_prefix = "git@github.com:"
    if url.startswith(ssh_prefix):
        return "https://github.com/" + url[len(ssh_prefix):]
    raise CreateError(f"cannot turn origin {url!r} into an https URL")


def _origin_contains(repo, revision):
    """Whether origin has any ref containing this revision.

    `git branch --remotes --contains` exits 0 with empty output when no
    remote has the commit, and lists every remote's refs, so the origin
    filter and the empty check both matter here.
    """
    contained = _git(repo, "branch", "--remotes", "--contains", revision,
                     "--list", "origin/*")
    return bool(contained)


def module_sources():
    """Where the fleet root's modules come from.

    Normally the agentfiles origin, pinned to the pushed revision of this
    checkout, so the generated root keeps working on any machine. With
    KEEL_MODULE_CHECKOUT set, local paths from that checkout instead, for
    trying keel out before anything is pushed.
    """
    checkout = os.environ.get(CHECKOUT_VARIABLE)
    if checkout:
        root = Path(checkout).expanduser()
        return {
            name: str(root / path) for name, path in MODULE_PATHS.items()
        }

    repo = Path(__file__).resolve().parents[2]
    revision = _git(repo, "rev-parse", "HEAD")
    if not _origin_contains(repo, revision):
        raise CreateError(
            f"origin has no ref containing this checkout ({repo}); push "
            "before creating a fleet root, because keel-create pins its "
            "module sources to the origin revision")
    url = _https_url(_git(repo, "remote", "get-url", "origin"))
    return {
        name: f"git::{url}//{path}?ref={revision}"
        for name, path in MODULE_PATHS.items()
    }


def write_root(fleet_dir):
    """Generate the fleet root and add missing files for providers in use.

    Existing files keep their pinned module sources and state addresses.
    """
    tofu_dir = Path(fleet_dir) / TOFU_DIR
    main = tofu_dir / ROOT_FILE
    files = []
    if not main.is_file():
        files.extend((".gitignore", "variables.tf", ROOT_FILE))

    nodes = _read_node_files(fleet_dir)
    # Roots generated before the AWS provider moved into aws.tf declare it
    # inline in main.tf; adding aws.tf on top would declare it twice.
    legacy_aws = main.is_file() and 'provider "aws" {' in main.read_text(encoding="utf-8")
    if _provider_nodes(nodes, "aws") and not legacy_aws:
        files.append("aws.tf")
    if _provider_nodes(nodes, "proxmox"):
        files.extend(("proxmox_override.tf", "proxmox.tf"))

    missing = [name for name in files if not (tofu_dir / name).exists()]
    if not missing:
        return False

    sources = module_sources()
    tofu_dir.mkdir(parents=True, exist_ok=True)
    for name in missing:
        text = (ROOT_TEMPLATE / name).read_text(encoding="utf-8")
        for module, source in sources.items():
            text = text.replace(f"__KEEL_{module.upper()}_SOURCE__", source)
        (tofu_dir / name).write_text(text, encoding="utf-8")
    return True


def _run_tofu(tofu, arguments, tofu_dir, env):
    """Run tofu in the fleet root, showing its output live."""
    result = subprocess.run(
        [tofu, *arguments], cwd=str(tofu_dir), env=env, check=False)
    if result.returncode != 0:
        raise CreateError(
            f"tofu {arguments[0]} failed (exit status {result.returncode})")


def _checked_address(text, source):
    """The public IPv4 address in text; the bootstrap rule needs IPv4."""
    try:
        return ipaddress.IPv4Address(text.strip())
    except ValueError:
        raise CreateError(
            f"{source} is not an IPv4 address; the bootstrap rule that "
            "opens SSH during setup needs an IPv4 address") from None


def public_ip():
    """The operator's public IPv4 address, for the bootstrap rule's CIDR."""
    configured = os.environ.get(PUBLIC_IP_VARIABLE)
    if configured:
        return _checked_address(configured, PUBLIC_IP_VARIABLE)
    try:
        with urllib.request.urlopen(IP_URL, timeout=IP_TIMEOUT_SECONDS) as response:
            text = response.read().decode("ascii", "strict")
    except (OSError, UnicodeDecodeError):
        raise CreateError(
            f"could not detect this machine's public IP from {IP_URL}; set "
            f"{PUBLIC_IP_VARIABLE} to skip the lookup") from None
    return _checked_address(text, IP_URL)


def _bootstrap_cidr(address):
    """The host-only CIDR the bootstrap rule allows."""
    return f"{address}/{IPV4_HOST_PREFIX}"


def confirm(question):
    """Ask a yes/no question; only a clear yes counts."""
    try:
        answer = input(f"{question} [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")


def _check_creatable(nodes, node_name, nodes_dir):
    node = nodes.get(node_name)
    if node is None:
        raise CreateError(f"no node file for {node_name!r} in {nodes_dir}")
    provider = node.get("provider")
    if provider == "adopt":
        raise CreateError(f"{node_name} is an adopted machine; adopted "
                          "machines are never created (run keel-configure)")
    return provider


def _open_bootstrap(tofu_dir, nodes, node_name, address, *, created, reopen):
    """Return the bootstrap CIDRs with this node opened to address.

    A node that already exists in OpenTofu output keeps the entry it has:
    once keel-configure has closed the port, a later keel-create run must
    not reopen it (D-009); --reopen-ssh is the deliberate way back in.
    Entries for nodes that are no longer aws nodes in the fleet are dropped.
    The caller records the result only once the plan is applied.
    """
    aws_names = _provider_nodes(nodes, "aws").keys()
    bootstrap = {name: cidr for name, cidr in read_bootstrap(tofu_dir).items()
                 if name in aws_names}
    if reopen or node_name not in created:
        bootstrap[node_name] = _bootstrap_cidr(address)
    return bootstrap


# tofu colors its error output even into a pipe.
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def _last_stderr_line(stderr):
    """The last line of tofu's error output that carries real text.

    tofu frames its errors in box-drawing characters; lines made of nothing
    else are decoration, not detail.
    """
    lines = [ANSI_ESCAPE.sub("", line).strip()
             for line in stderr.decode("utf-8", "replace").splitlines()]
    for line in reversed(lines):
        text = line.strip("╷╵│─ ")
        if text:
            return text
    return None


def _output_values(payload):
    """Unwrap `tofu output -json`: name → {value, sensitive, type} map."""
    if not isinstance(payload, dict):
        raise CreateError("tofu output -json did not emit a JSON object")
    values = {}
    for name, wrapper in payload.items():
        if not isinstance(wrapper, dict) or "value" not in wrapper:
            raise CreateError(f"unexpected tofu output entry for {name!r}")
        values[name] = wrapper["value"]
    return values


def root_outputs(fleet_dir, passphrase):
    """The fleet root's output values, read with the real tofu.

    The state is encrypted (D-004), so the passphrase travels the same way
    as everywhere else in keel-create: the environment, never argv or a
    file. `tofu output` reads the state without init, and a root no apply
    has touched has no outputs yet, so {} means "nothing created so far".
    """
    tofu_dir = Path(fleet_dir) / TOFU_DIR
    if not (tofu_dir / ROOT_FILE).is_file():
        raise CreateError(f"{tofu_dir}: no fleet root; run keel-create first")
    tofu = fleet_secrets.find_tool("tofu")
    env = os.environ.copy()
    env[PASSPHRASE_VARIABLE] = passphrase
    result = subprocess.run(
        [tofu, "output", "-json"], cwd=str(tofu_dir), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        detail = _last_stderr_line(result.stderr)
        message = f"tofu output failed in {tofu_dir}"
        raise CreateError(f"{message}: {detail}" if detail else message)
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        raise CreateError("tofu output -json did not emit JSON") from None
    return _output_values(payload)


def proxmox_token(nodes, secrets):
    """The Proxmox API token when the fleet has Proxmox nodes, else None.

    Planning the fleet root refreshes every node in it, so the token is
    needed whenever the root manages Proxmox VMs, whichever node the run
    is about.
    """
    if not _provider_nodes(nodes, "proxmox"):
        return None
    token = secrets.get(fleet.PROXMOX_TOKEN_SECRET)
    if not token:
        raise CreateError(
            f"the fleet's Bitwarden project has no {fleet.PROXMOX_TOKEN_SECRET!r}")
    return token


def plan_and_apply(tofu_dir, passphrase, *, proxmox_token=None):
    """Plan the fleet root and apply that plan if the operator agrees.

    Returns whether the plan was applied; declining applies nothing.
    """
    tofu = fleet_secrets.find_tool("tofu")
    env = os.environ.copy()
    # Credentials go only in the environment, never argv or a file.
    env[PASSPHRASE_VARIABLE] = passphrase
    if proxmox_token is not None:
        env[PROXMOX_TOKEN_VARIABLE] = proxmox_token
    _run_tofu(tofu, ["init", "-input=false"], tofu_dir, env)
    _run_tofu(tofu, ["plan", "-input=false", f"-out={PLAN_FILE}"], tofu_dir, env)

    plan = tofu_dir / PLAN_FILE
    if not confirm("Apply this plan?"):
        plan.unlink(missing_ok=True)
        print("nothing applied")
        return False
    _run_tofu(tofu, ["apply", PLAN_FILE], tofu_dir, env)
    plan.unlink(missing_ok=True)
    return True


def create(fleet_dir, node_name, *, reopen_ssh=False):
    """Plan and apply the fleet's root, creating one node.

    Returns 0 on success (including a declined apply) and 1 when the fleet
    doesn't validate. Operational failures raise CreateError or the secrets
    library's own errors, which the command line reports.
    """
    fleet_dir = Path(fleet_dir)
    report = fleet.validate_fleet_dir(fleet_dir)
    if report.problems:
        for problem in report.problems:
            print(problem, file=sys.stderr)
        print(f"keel-create: {len(report.problems)} problem(s) in {fleet_dir}",
              file=sys.stderr)
        return 1

    nodes = _read_node_files(fleet_dir)
    provider = _check_creatable(nodes, node_name, fleet_dir / "nodes")
    if reopen_ssh and provider != "aws":
        raise CreateError("--reopen-ssh reopens the bootstrap SSH rule; "
                          "only aws nodes have one")

    tofu_dir = fleet_dir / TOFU_DIR
    if write_root(fleet_dir):
        print(f"wrote the fleet root in {tofu_dir}")

    address = public_ip() if provider == "aws" else None
    secrets = fleet_secrets.unlock(fleet_dir)
    if STATE_SECRET not in secrets:
        raise CreateError(
            f"the fleet's secrets have no {STATE_SECRET!r}; add it to "
            "fleet.yaml's secrets list and to the Bitwarden project")

    # Nodes the last apply created. A node already in output must not get
    # its bootstrap rule reopened; --reopen-ssh says otherwise.
    outputs = root_outputs(fleet_dir, secrets[STATE_SECRET])
    created = outputs.get(f"{provider}_nodes") or {}

    # A Proxmox-only run needs neither the public IP nor AWS bootstrap state.
    previous_bootstrap = read_bootstrap(tofu_dir)
    bootstrap = {}
    if provider == "aws":
        bootstrap = _open_bootstrap(tofu_dir, nodes, node_name, address,
                                    created=created, reopen=reopen_ssh)
    elif _provider_nodes(nodes, "aws"):
        bootstrap = read_bootstrap(tofu_dir)

    write_input(fleet_dir, bootstrap)
    try:
        applied = plan_and_apply(tofu_dir, secrets[STATE_SECRET],
                                 proxmox_token=proxmox_token(nodes, secrets))
    except CreateError:
        # Nothing changed in AWS; the generated input must not keep claiming
        # an open rule that was never applied.
        write_input(fleet_dir, previous_bootstrap)
        raise
    if applied:
        # bootstrap.json is the record of what AWS actually has: only an
        # applied plan may change it, and only an aws node's run can. A
        # declined apply leaves it alone, so the next run cannot mistake a
        # never-applied reopen for reality.
        if provider == "aws":
            write_bootstrap(tofu_dir, bootstrap)
    else:
        write_input(fleet_dir, previous_bootstrap)
    return 0
