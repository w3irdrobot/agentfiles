"""Resolve each repository's ticket backend and route Capstan's commands to it.

Backends are explicit built-ins (D-001): `~/.config/capstan/backends.yaml`
routes a repository to one by name, and a repository it doesn't route uses
`repo-files`.
"""

import fleet

from . import anytype, repo_files
# Both re-exported so a backend is written against `backends.TicketBackend`.
from .base import BackendError as BackendError, TicketBackend as TicketBackend


# The backends Capstan ships, by the name backends.yaml routes with.
BUILTINS = {"repo-files": repo_files.RepoFilesBackend, "anytype": anytype.AnytypeBackend}


def matching_entry(repos, repo_key):
    """The `repos:` entry for one repository: its exact key, else the longest
    `host/owner/*`-style pattern that matches.

    Host, owner, and repository compare case-insensitively, as GitHub treats
    them; the configured entry itself is returned unchanged.
    """
    lowered = repo_key.lower()
    for key, entry in repos.items():
        if key.lower() == lowered:
            return entry
    patterns = [key for key in repos
                if key.endswith("*") and lowered.startswith(key[:-1].lower())]
    if not patterns:
        return None
    return repos[max(patterns, key=len)]


def entry_name(entry, repo_key):
    """The backend name a repository's entry selects."""
    name = entry.get("backend") if isinstance(entry, dict) else None
    if not isinstance(name, str) or not name:
        raise BackendError(f"the {repo_key} entry in {fleet.BACKENDS_CONFIG_PATH} must be "
                           "a mapping with a backend: name")
    return name


def resolve_backend(repo, repo_key, tickets_dir=None, config=None):
    """The backend for one checkout of `repo_key`.

    An explicit `tickets_dir` forces `repo-files`, the way the `--tickets`
    override Capstan's commands have always taken does. Otherwise the
    repository's entry in backends.yaml picks the backend: an exact `repo_key`
    key first, then the longest `host/owner/*` pattern. A repository with no
    entry, or no config file at all, uses `repo-files` (D-001).
    """
    if tickets_dir is not None:
        return repo_files.RepoFilesBackend(repo, tickets_dir)
    if config is None:
        config = fleet.load_backends_config()
    if not isinstance(config, dict):
        raise BackendError(f"{fleet.BACKENDS_CONFIG_PATH} must hold a `repos:` mapping")
    if "default" in config or "default" in config.get("repos", {}):
        raise BackendError(f"{fleet.BACKENDS_CONFIG_PATH} has a default: stanza; "
                           "route each repository instead (D-001)")
    entry = matching_entry(config.get("repos") or {}, repo_key)
    name = "repo-files" if entry is None else entry_name(entry, repo_key)
    backend = BUILTINS.get(name)
    if backend is None:
        known = ", ".join(sorted(BUILTINS))
        raise BackendError(f"unknown ticket backend {name!r} for {repo_key}; known: {known}")
    if getattr(backend, "wants_entry", False):
        return backend(repo, entry=entry)
    return backend(repo, tickets_dir)
