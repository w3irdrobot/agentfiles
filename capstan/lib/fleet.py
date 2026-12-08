"""Paseo I/O for Capstan's Python commands, through the capstan-paseo helper."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import yaml


CAPSTAN_ROOT = Path(__file__).resolve().parents[1]
PASEO_HELPER = CAPSTAN_ROOT / "bin/capstan-paseo"
MODEL_POOL_PATH = CAPSTAN_ROOT / "models.yaml"
ROLES_DIR = CAPSTAN_ROOT / "roles"
SELF_TAGS_PATH = Path.home() / ".config/capstan/self.yaml"
WORKSPACE_HOOKS_PATH = Path.home() / ".config/capstan/workspaces.yaml"
STATE_ROOT = Path.home() / ".local/state/capstan"
TOOLS = Path(os.environ.get("CAPSTAN_TOOLS", STATE_ROOT / "tools"))
GITLEAKS_CONFIG = CAPSTAN_ROOT / "gitleaks.toml"
GLOBAL_GITIGNORE = CAPSTAN_ROOT.parent / "git/ignore"
TAG_KEYS = ("os", "arch", "max_heavy", "reserve_for", "checkout_root")
APPROVAL_HASH = re.compile(r"sha256:[0-9a-f]{64}")


class FleetError(RuntimeError):
    pass


# Long enough for a clone through `run`, whose own limit is 10 minutes;
# short enough that a stalled daemon can't hold Capstan's locks for good.
PASEO_TIMEOUT_SECONDS = 15 * 60


def paseo(*args, prompt=None):
    """Run a capstan-paseo command and return its JSON output."""
    command = [str(PASEO_HELPER), *args]
    try:
        result = subprocess.run(command, input=prompt, capture_output=True, text=True,
                                timeout=PASEO_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise FleetError(f"capstan-paseo {args[0]} gave no answer in "
                         f"{PASEO_TIMEOUT_SECONDS // 60} minutes") from None
    if result.returncode != 0:
        raise FleetError(result.stderr.strip() or f"capstan-paseo {args[0]} failed")
    return json.loads(result.stdout)


def local_file_patterns():
    """The global gitignore's patterns: files like `.env` and keys that hold local
    secrets or config, which cleanup mustn't delete with a worktree."""
    lines = GLOBAL_GITIGNORE.read_text().splitlines()
    return [line for line in lines if line.strip() and not line.startswith("#")]


def load_self_tags():
    """This node's own tags; Paseo can't store metadata on the local daemon (D-020)."""
    if not SELF_TAGS_PATH.exists():
        return {}
    tags = yaml.safe_load(SELF_TAGS_PATH.read_text()) or {}
    return {key: str(value) for key, value in tags.items() if value is not None}


def save_self_tags(tags):
    SELF_TAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SELF_TAGS_PATH.write_text(yaml.safe_dump(tags, sort_keys=False))


def load_workspace_hooks():
    """This node's repos whose workspaces their own commands make, by host/owner/name (D-031)."""
    if not WORKSPACE_HOOKS_PATH.exists():
        return {}
    return yaml.safe_load(WORKSPACE_HOOKS_PATH.read_text()) or {}


def load_model_pool():
    return yaml.safe_load(MODEL_POOL_PATH.read_text())


def approvals_path(repo_key, feature):
    return STATE_ROOT / repo_key / feature / "approvals.yaml"


def read_approvals(repo_key, feature):
    """A feature's approval records, each with a valid `hash`; none when there's no file."""
    path = approvals_path(repo_key, feature)
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, yaml.YAMLError):
        raise FleetError(f"cannot read approvals from {path}") from None

    if not isinstance(document, dict) or not isinstance(document.get("approvals"), list):
        raise FleetError(f"{path}: expected an approvals list")

    for index, entry in enumerate(document["approvals"], start=1):
        value = entry.get("hash") if isinstance(entry, dict) else None
        if not isinstance(value, str) or not APPROVAL_HASH.fullmatch(value):
            raise FleetError(f"{path}: approval {index} needs a sha256: hash with "
                             "64 lowercase hex digits")
    return document["approvals"]


def load_approvals(repo_key, feature):
    return {entry["hash"] for entry in read_approvals(repo_key, feature)}


def save_approvals(repo_key, feature, entries):
    """Replace the approvals file in one step, so a guard never reads half of it."""
    path = approvals_path(repo_key, feature)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as staged:
        staged.write(yaml.safe_dump({"approvals": entries}, sort_keys=False))
    os.replace(staged.name, path)


def ticket_state_path(repo, feature, ticket_id):
    """Hamster's runtime state for one ticket on this node (D-014)."""
    return STATE_ROOT / repo / feature / "tickets" / f"{ticket_id}.yaml"


def load_ticket_state(repo, feature, ticket_id):
    path = ticket_state_path(repo, feature, ticket_id)
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def save_ticket_state(repo, feature, ticket_id, state):
    """Replace the state file in one step; it's the only copy of the ticket's records."""
    path = ticket_state_path(repo, feature, ticket_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as staged:
        staged.write(yaml.safe_dump(state, sort_keys=False))
    os.replace(staged.name, path)

