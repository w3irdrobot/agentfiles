"""Paseo I/O for Capstan's Python commands, through the capstan-paseo helper."""

import json
import os
from pathlib import Path
import subprocess

import yaml


CAPSTAN_ROOT = Path(__file__).resolve().parents[1]
PASEO_HELPER = CAPSTAN_ROOT / "bin/capstan-paseo"
MODEL_POOL_PATH = CAPSTAN_ROOT / "models.yaml"
SELF_TAGS_PATH = Path.home() / ".config/capstan/self.yaml"
STATE_ROOT = Path.home() / ".local/state/capstan"
TOOLS = Path(os.environ.get("CAPSTAN_TOOLS", STATE_ROOT / "tools"))
GITLEAKS_CONFIG = CAPSTAN_ROOT / "gitleaks.toml"
TAG_KEYS = ("os", "arch", "max_heavy", "reserve_for", "checkout_root")


class FleetError(RuntimeError):
    pass


def paseo(*args, prompt=None):
    """Run a capstan-paseo command and return its JSON output."""
    command = [str(PASEO_HELPER), *args]
    result = subprocess.run(command, input=prompt, capture_output=True, text=True)
    if result.returncode != 0:
        raise FleetError(result.stderr.strip() or f"capstan-paseo {args[0]} failed")
    return json.loads(result.stdout)


def load_self_tags():
    """This node's own tags; Paseo can't store metadata on the local daemon (D-020)."""
    if not SELF_TAGS_PATH.exists():
        return {}
    tags = yaml.safe_load(SELF_TAGS_PATH.read_text()) or {}
    return {key: str(value) for key, value in tags.items() if value is not None}


def save_self_tags(tags):
    SELF_TAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SELF_TAGS_PATH.write_text(yaml.safe_dump(tags, sort_keys=False))


def load_model_pool():
    return yaml.safe_load(MODEL_POOL_PATH.read_text())


def ticket_state_path(repo, feature, ticket_id):
    """Hamster's runtime state for one ticket on this node (D-014)."""
    return STATE_ROOT / repo / feature / "tickets" / f"{ticket_id}.yaml"


def load_ticket_state(repo, feature, ticket_id):
    path = ticket_state_path(repo, feature, ticket_id)
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}
