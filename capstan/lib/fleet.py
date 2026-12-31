"""Paseo I/O for Capstan's Python commands, through the capstan-paseo helper."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

import yaml


CAPSTAN_ROOT = Path(__file__).resolve().parents[1]
PASEO_HELPER = CAPSTAN_ROOT / "bin/capstan-paseo"
MODEL_POOL_PATH = CAPSTAN_ROOT / "models.yaml"
ROLES_DIR = CAPSTAN_ROOT / "roles"
SELF_TAGS_PATH = Path.home() / ".config/capstan/self.yaml"
WORKSPACE_HOOKS_PATH = Path.home() / ".config/capstan/workspaces.yaml"
BACKENDS_CONFIG_PATH = Path.home() / ".config/capstan/backends.yaml"
ANYTYPE_CONFIG_PATH = Path.home() / ".config/capstan/anytype.yaml"
STATE_ROOT = Path.home() / ".local/state/capstan"
TOOLS = Path(os.environ.get("CAPSTAN_TOOLS", STATE_ROOT / "tools"))
GLOBAL_GITIGNORE = CAPSTAN_ROOT.parent / "git/ignore"
TAG_KEYS = ("os", "arch", "max_heavy", "reserve_for", "checkout_root")


class FleetError(RuntimeError):
    pass


# Long enough for a clone through `run`, whose own limit is 10 minutes;
# short enough that a stalled daemon can't hold Capstan's locks for good.
PASEO_TIMEOUT_SECONDS = 15 * 60


def paseo(*args, prompt=None, timeout=PASEO_TIMEOUT_SECONDS):
    """Run a capstan-paseo command and return its JSON output.

    `timeout` bounds the helper call; callers with an overall deadline pass
    what remains of it.
    """
    command = [str(PASEO_HELPER), *args]
    try:
        result = subprocess.run(command, input=prompt, capture_output=True, text=True,
                                timeout=timeout)
    except subprocess.TimeoutExpired:
        if timeout == PASEO_TIMEOUT_SECONDS:
            waited = f"{PASEO_TIMEOUT_SECONDS // 60} minutes"
        else:
            waited = f"{timeout:g} seconds"
        raise FleetError(
            f"capstan-paseo {args[0]} gave no answer in {waited}") from None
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
    SELF_TAGS_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    SELF_TAGS_PATH.write_text(yaml.safe_dump(tags, sort_keys=False))


def load_workspace_hooks():
    """This node's repos whose workspaces their own commands make, by host/owner/name (D-031)."""
    if not WORKSPACE_HOOKS_PATH.exists():
        return {}
    return yaml.safe_load(WORKSPACE_HOOKS_PATH.read_text()) or {}


def load_backends_config():
    """Which ticket backend each repository uses; absent means repo-files everywhere."""
    if not BACKENDS_CONFIG_PATH.exists():
        return {}
    return yaml.safe_load(BACKENDS_CONFIG_PATH.read_text()) or {}


def load_anytype_config():
    """This node's Anytype connection and per-Space keys (D-002, D-010).

    The file is node-local and holds API keys, so errors name the path and the
    missing piece but never the file's contents.
    """
    if not ANYTYPE_CONFIG_PATH.exists():
        raise FleetError(
            f"{ANYTYPE_CONFIG_PATH} is missing; add the Anytype url, api_version, "
            "and a Space API key")
    try:
        config = yaml.safe_load(ANYTYPE_CONFIG_PATH.read_text()) or {}
    except yaml.YAMLError as error:
        # PyYAML's full error quotes the offending source line, which can
        # hold the API key. Report only where parsing stopped.
        mark = getattr(error, "problem_mark", None) or getattr(error, "context_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise FleetError(f"{ANYTYPE_CONFIG_PATH} isn't valid YAML{where}") from None
    if not isinstance(config, dict):
        raise FleetError(
            f"{ANYTYPE_CONFIG_PATH} must hold a mapping with url, api_version, and spaces")
    spaces = config.get("spaces")
    if not isinstance(spaces, dict) or not spaces:
        raise FleetError(
            f"{ANYTYPE_CONFIG_PATH} needs a spaces: mapping with an API key per Space")
    for name, entry in spaces.items():
        key = entry.get("api_key") if isinstance(entry, dict) else None
        if not isinstance(key, str) or not key:
            raise FleetError(f"{ANYTYPE_CONFIG_PATH} has no API key for Space {name!r}")
    return config


def load_model_pool():
    return yaml.safe_load(MODEL_POOL_PATH.read_text())


def ticket_state_path(repo, feature, ticket_id):
    """Hamster's runtime state for one ticket on this node (D-014)."""
    return STATE_ROOT / repo / feature / "tickets" / f"{ticket_id}.yaml"


def feature_state_path(repo, feature):
    """Hamster's runtime state for the whole feature: the branch it stacks on, if any."""
    return STATE_ROOT / repo / feature / "feature.yaml"


def review_state_path(repo, feature):
    """Structured review policy, findings, and freshness evidence for a feature."""
    return STATE_ROOT / repo / feature / "review.yaml"


def load_state(path):
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def load_ticket_state(repo, feature, ticket_id):
    return load_state(ticket_state_path(repo, feature, ticket_id))


def load_feature_state(repo, feature):
    return load_state(feature_state_path(repo, feature))


def load_review_state(repo, feature):
    return load_state(review_state_path(repo, feature))


def save_ticket_state(repo, feature, ticket_id, state):
    save_state(ticket_state_path(repo, feature, ticket_id), state)


def save_feature_state(repo, feature, state):
    save_state(feature_state_path(repo, feature), state)


def save_review_state(repo, feature, state):
    save_state(review_state_path(repo, feature), state)


def save_state(path, state):
    """Replace the state file in one step; it's the only copy of its records."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as staged:
        staged.write(yaml.safe_dump(state, sort_keys=False))
    os.replace(staged.name, path)

