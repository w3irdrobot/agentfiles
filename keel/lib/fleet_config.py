#!/usr/bin/env python3
"""Validate a fleet's optional keel.yaml and emit per-node Ansible hostvars.

Reads the nodes object from `tofu output -json nodes` on stdin (or
--nodes-file), applies built-in defaults, then <fleet>/keel.yaml's `defaults`
and `nodes.<name>` overrides, and writes one JSON object of hostvars per node.
Both `keel configure` and `keel verify` use this helper so they agree on every
node's settings.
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
        validate_settings(overrides, f"nodes.{node_name}", path)
    return {"defaults": defaults, "nodes": nodes}


def config_section(value, name, path):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: {name} must be a mapping")
    return value


def validate_settings(settings, where, path):
    for key, value in settings.items():
        setting = SETTING_BY_KEY.get(key)
        if setting is None:
            raise ConfigError(f"{path}: unknown setting {key!r} in {where}")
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


def merged_hostvars(overrides):
    values = {setting.key: setting.default for setting in SETTINGS}
    values.update(overrides)
    hostvars = {}
    for setting in SETTINGS:
        # A None value means the setting is absent (capstan_backends): no
        # hostvar, so roles and verify can tell set from unset.
        if values[setting.key] is not None:
            hostvars[setting.hostvar] = values[setting.key]
    return hostvars


def build_hostvars(nodes, config):
    defaults = config.get("defaults", {})
    node_overrides = config.get("nodes", {})
    hostvars = {}
    for node_name in nodes:
        overrides = {**defaults, **node_overrides.get(node_name, {})}
        hostvars[node_name] = merged_hostvars(overrides)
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
        hostvars = build_hostvars(nodes, config)
    except ConfigError as error:
        print(f"fleet_config.py: {error}", file=sys.stderr)
        return 1

    json.dump(hostvars, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
