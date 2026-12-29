#!/usr/bin/env python3
"""Validate a fleet's optional keel.yaml and emit per-node Ansible hostvars.

Reads the nodes object from `tofu output -json nodes` on stdin (or
--nodes-file), applies built-in defaults, then <fleet>/keel.yaml's `defaults`
and `nodes.<name>` overrides, resolves the fleet's single primary node, and
writes one JSON object of hostvars per node. Both `keel configure` and
`keel verify` use this helper so they agree on every node's settings.
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys

try:
    import yaml
except ModuleNotFoundError:
    print(
        "fleet_config.py: PyYAML is required; run with keel-tools' python3",
        file=sys.stderr,
    )
    sys.exit(1)


class ConfigError(Exception):
    """A keel.yaml or nodes input problem the operator can fix."""


@dataclass(frozen=True)
class Setting:
    key: str
    kind: str
    default: object
    hostvar: str
    # A node-only setting (role) is rejected under defaults and resolved
    # fleet-wide instead of merged per node.
    node_only: bool = False


# Nix tuning first, then runtime and agent toggles.
SETTINGS = (
    Setting("nix_max_jobs", "positive_int", 2, "keel_nix_max_jobs"),
    Setting("nix_cores", "positive_int", 4, "keel_nix_cores"),
    Setting("nix_min_free", "bytes", "10737418240", "keel_nix_min_free"),
    Setting("nix_max_free", "bytes", "21474836480", "keel_nix_max_free"),
    Setting("podman", "bool", True, "keel_enable_podman"),
    Setting("kache", "bool", True, "keel_enable_kache"),
    Setting("kache_max_size", "string", "50GiB", "keel_kache_max_size"),
    Setting("kache_remote", "bool", True, "keel_enable_kache_remote"),
    Setting(
        "kache_remote_prefix",
        "prefix",
        "artifacts",
        "keel_kache_remote_prefix",
    ),
    Setting("cargo_jobs", "positive_int", 4, "keel_cargo_jobs"),
    Setting("git_name", "string", "", "keel_git_name"),
    Setting("git_email", "string", "", "keel_git_email"),
    Setting("git_signing", "bool", False, "keel_enable_git_signing"),
    Setting("claude", "bool", True, "keel_enable_claude"),
    Setting("codex", "bool", True, "keel_enable_codex"),
    Setting("agy", "bool", True, "keel_enable_agy"),
    Setting("maple", "bool", True, "keel_enable_maple"),
    Setting("paseo", "bool", True, "keel_enable_paseo"),
    Setting("paseo_relay", "bool", False, "keel_enable_paseo_relay"),
    Setting("anytype", "bool", False, "keel_enable_anytype"),
    Setting("gui", "bool", False, "keel_enable_gui"),
    Setting("playwright", "bool", False, "keel_enable_playwright"),
    Setting("capstan", "bool", True, "keel_enable_capstan"),
    # Absent by default: no hostvar is emitted unless keel.yaml sets it, so
    # roles gate on `is defined` (D-080).
    Setting("capstan_backends", "mapping", None, "keel_capstan_backends"),
    Setting(
        "agentfiles_pull_timer",
        "bool",
        True,
        "keel_enable_agentfiles_pull_timer",
    ),
    # Node-only: which fleet role this node plays. Never merged from
    # defaults; resolve_primary turns it into keel_node_role per node.
    Setting("role", "role", None, "keel_node_role", node_only=True),
    # Hindsight memory: the server runs on the primary, clients on every
    # enabled node (D-114).
    Setting("hindsight", "bool", False, "keel_enable_hindsight"),
    Setting(
        "hindsight_maple_proxy", "bool", True, "keel_enable_hindsight_maple_proxy"
    ),
    Setting(
        "hindsight_llm_provider",
        "non_empty_string",
        "openai",
        "keel_hindsight_llm_provider",
    ),
    Setting(
        "hindsight_llm_model",
        "non_empty_string",
        "deepseek-v4-1-flash-1214",
        "keel_hindsight_llm_model",
    ),
    Setting(
        "hindsight_llm_base_url", "string", "", "keel_hindsight_llm_base_url"
    ),
)
SETTING_BY_KEY = {setting.key: setting for setting in SETTINGS}
TOP_LEVEL_KEYS = frozenset(("defaults", "nodes"))
PREFIX_RE = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="fleet_config.py",
        description="Validate keel.yaml and print per-node Ansible hostvars JSON.",
    )
    parser.add_argument(
        "--fleet",
        required=True,
        metavar="DIR",
        help="fleet directory holding the optional keel.yaml",
    )
    parser.add_argument(
        "--nodes-file",
        metavar="FILE",
        help="read the tofu nodes JSON from FILE instead of stdin",
    )
    parser.add_argument(
        "--fleet-name",
        metavar="NAME",
        help="fleet name used to default node roles; defaults to the fleet "
        "directory's name",
    )
    return parser.parse_args(argv)


def read_nodes(path):
    if path is None:
        text = sys.stdin.read()
        source = "stdin"
    else:
        try:
            text = Path(path).read_text()
        except OSError as error:
            detail = error.strerror or str(error)
            raise ConfigError(f"can't read nodes file {path}: {detail}") from error
        source = path

    if not text.strip():
        raise ConfigError(f"no nodes JSON on {source}")
    try:
        nodes = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"invalid nodes JSON on {source}: {error}") from error
    if not isinstance(nodes, dict):
        raise ConfigError(
            f"nodes JSON on {source} must be an object keyed by node name"
        )
    return nodes


def read_fleet_config(path):
    if not path.exists():
        return {}
    try:
        text = path.read_text()
    except OSError as error:
        detail = error.strerror or str(error)
        raise ConfigError(f"can't read {path}: {detail}") from error
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError as error:
        detail = " ".join(str(error).split())
        raise ConfigError(f"invalid YAML in {path}: {detail}") from error
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ConfigError(f"top level of {path} must be a mapping")

    # Sort by repr so the message stays stable when YAML keys mix types.
    unknown = sorted((key for key in config if key not in TOP_LEVEL_KEYS), key=repr)
    if unknown:
        names = ", ".join(repr(key) for key in unknown)
        raise ConfigError(f"unknown top-level key(s) in {path}: {names}")

    defaults = config_section(config.get("defaults"), "defaults", path)
    nodes = config_section(config.get("nodes"), "nodes", path)
    validate_settings(defaults, "defaults", path)
    for node_name, overrides in nodes.items():
        if not isinstance(node_name, str):
            raise ConfigError(f"node names in {path} must be strings: {node_name!r}")
        if not isinstance(overrides, dict):
            raise ConfigError(f"{path}: nodes.{node_name} must be a mapping")
        validate_settings(
            overrides, f"nodes.{node_name}", path, node_only_allowed=True
        )
    return {"defaults": defaults, "nodes": nodes}


def config_section(value, name, path):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: {name} must be a mapping")
    return value


def validate_settings(settings, where, path, node_only_allowed=False):
    for key, value in settings.items():
        setting = SETTING_BY_KEY.get(key)
        if setting is None:
            raise ConfigError(f"{path}: unknown setting {key!r} in {where}")
        if setting.node_only and not node_only_allowed:
            raise ConfigError(
                f"{path}: {key} is a per-node setting and is not valid under {where}"
            )
        validate_value(setting, value, f"{path}: {where}.{key}")


def validate_value(setting, value, where):
    if setting.kind == "bool":
        if type(value) is not bool:
            raise ConfigError(f"{where} must be a boolean")
    elif setting.kind == "positive_int":
        # bool is an int subclass; True is not a valid job count.
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ConfigError(f"{where} must be a positive integer")
    elif setting.kind == "bytes":
        # Nix's min-free/max-free only accept a plain byte count; a size
        # string such as "20GiB" is rejected and silently replaced with the
        # default, so fail here instead.
        is_byte_count = (
            not isinstance(value, bool) and isinstance(value, int) and value >= 0
        )
        is_digit_string = (
            isinstance(value, str)
            and value.isascii()
            and value.isdigit()
        )
        if not (is_byte_count or is_digit_string):
            raise ConfigError(
                f"{where} must be a non-negative integer byte count "
                "(an integer or a string of digits)"
            )
    elif setting.kind == "string":
        if not isinstance(value, str):
            raise ConfigError(f"{where} must be a string")
    elif setting.kind == "non_empty_string":
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{where} must be a non-empty string")
    elif setting.kind == "role":
        if value not in ("primary", "worker"):
            raise ConfigError(f"{where} must be 'primary' or 'worker'")
    elif setting.kind == "prefix":
        is_valid_prefix = (
            isinstance(value, str) and PREFIX_RE.fullmatch(value) is not None
        )
        if not is_valid_prefix:
            raise ConfigError(
                f"{where} must be a non-empty slash-separated path prefix "
                "(letters, digits, '.', '_', '-', no leading/trailing slashes "
                "or empty segments)"
            )
    elif setting.kind == "mapping":
        validate_mapping(value, where)


def validate_mapping(value, where):
    """The backends.yaml shape: repository paths to mappings with a backend."""
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    for key, entry in value.items():
        if not isinstance(key, str) or not key:
            raise ConfigError(f"{where} keys must be non-empty strings: {key!r}")
        entry_where = f"{where}[{key!r}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{entry_where} must be a mapping")
        backend = entry.get("backend")
        if not isinstance(backend, str) or not backend:
            raise ConfigError(f"{entry_where} must have a non-empty string backend")
        for field, field_value in entry.items():
            if not isinstance(field_value, str):
                raise ConfigError(f"{entry_where}.{field} must be a string")


def merged_values(defaults, overrides):
    """Every setting's value for one node: built-in default, then keel.yaml
    defaults, then the node's own overrides."""
    values = {setting.key: setting.default for setting in SETTINGS}
    values.update(defaults)
    values.update(overrides)
    return values


def resolve_primary(nodes, node_overrides, fleet_name, config_path):
    """The fleet's one primary node, applying keel.yaml's role rules (D-113).

    An explicit role: primary wins. Without one, the sole node of a
    single-node fleet and <fleet_name>-1 of a multi-node fleet default to
    primary unless they say role: worker.
    """
    explicit_primaries = sorted(
        name
        for name, overrides in node_overrides.items()
        if overrides.get("role") == "primary"
    )
    if len(explicit_primaries) > 1:
        names = ", ".join(explicit_primaries)
        raise ConfigError(
            f"{config_path}: nodes {names} all set role: primary; "
            "a fleet has exactly one primary"
        )
    if explicit_primaries:
        return explicit_primaries[0]

    if len(nodes) == 1:
        sole_node = next(iter(nodes))
        if node_overrides.get(sole_node, {}).get("role") == "worker":
            raise ConfigError(
                f"{config_path}: the only node {sole_node} sets role: worker; "
                "set role: primary on it or remove the setting"
            )
        return sole_node

    default_primary = f"{fleet_name}-1"
    default_is_worker = (
        node_overrides.get(default_primary, {}).get("role") == "worker"
    )
    if default_primary in nodes and not default_is_worker:
        return default_primary
    if default_is_worker:
        raise ConfigError(
            f"{config_path}: {default_primary} sets role: worker and no node "
            "sets role: primary; set role: primary on one node"
        )
    raise ConfigError(
        f"{config_path}: no node sets role: primary and there is no node "
        f"named {default_primary} to default; set role: primary on one node"
    )


def validate_fleet_invariants(nodes, values_by_node, primary_node, config_path):
    """Cross-node Hindsight rules tied to the fleet's roles (D-114)."""
    primary_values = values_by_node[primary_node]
    hindsight_on_primary = primary_values["hindsight"]

    for node_name in nodes:
        node_wants_hindsight = values_by_node[node_name]["hindsight"]
        if node_name == primary_node or not node_wants_hindsight:
            continue
        if not hindsight_on_primary:
            raise ConfigError(
                f"{config_path}: node {node_name} sets hindsight: true but the "
                f"primary {primary_node} has hindsight: false; enable "
                "hindsight on the primary too"
            )

    if not hindsight_on_primary:
        return
    if not primary_values["podman"]:
        raise ConfigError(
            f"{config_path}: {primary_node} has hindsight: true, which "
            "requires podman: true on the primary"
        )
    uses_maple_proxy = primary_values["hindsight_maple_proxy"]
    if uses_maple_proxy and not primary_values["maple"]:
        raise ConfigError(
            f"{config_path}: {primary_node} has hindsight_maple_proxy: true, "
            "which requires maple: true on the primary"
        )
    has_base_url = bool(primary_values["hindsight_llm_base_url"])
    if uses_maple_proxy and has_base_url:
        raise ConfigError(
            f"{config_path}: {primary_node} sets both hindsight_maple_proxy: "
            "true and hindsight_llm_base_url; set only one LLM endpoint"
        )


def merged_hostvars(values, primary_node):
    """Hostvars for one node; values must already carry its resolved role."""
    hostvars = {}
    for setting in SETTINGS:
        # A None value means the setting is absent (capstan_backends): no
        # hostvar, so roles and verify can tell set from unset. The
        # node-only role arrives resolved by build_hostvars.
        if setting.node_only or values[setting.key] is not None:
            hostvars[setting.hostvar] = values[setting.key]
    hostvars["keel_primary_node"] = primary_node
    return hostvars


def build_hostvars(nodes, config, fleet_name, config_path):
    defaults = config.get("defaults", {})
    node_overrides = config.get("nodes", {})
    primary_node = resolve_primary(nodes, node_overrides, fleet_name, config_path)
    values_by_node = {
        node_name: merged_values(defaults, node_overrides.get(node_name, {}))
        for node_name in nodes
    }
    validate_fleet_invariants(nodes, values_by_node, primary_node, config_path)

    hostvars = {}
    for node_name in nodes:
        values = values_by_node[node_name]
        is_primary = node_name == primary_node
        values["role"] = "primary" if is_primary else "worker"
        hostvars[node_name] = merged_hostvars(values, primary_node)
    return hostvars


def main(argv=None):
    args = parse_args(argv)
    fleet_dir = Path(args.fleet)
    config_path = fleet_dir / "keel.yaml"

    try:
        if not fleet_dir.is_dir():
            raise ConfigError(f"fleet directory not found: {fleet_dir}")
        nodes = read_nodes(args.nodes_file)
        config = read_fleet_config(config_path)
        unknown_nodes = sorted(
            node for node in config.get("nodes", {}) if node not in nodes
        )
        if unknown_nodes:
            names = ", ".join(repr(node) for node in unknown_nodes)
            raise ConfigError(
                f"{config_path}: node(s) {names} not in the tofu nodes output"
            )
        fleet_name = args.fleet_name or fleet_dir.resolve().name
        hostvars = build_hostvars(nodes, config, fleet_name, config_path)
    except ConfigError as error:
        print(f"fleet_config.py: {error}", file=sys.stderr)
        return 1

    json.dump(hostvars, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
