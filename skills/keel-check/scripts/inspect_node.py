#!/usr/bin/env python3
"""Read-only node baseline for the keel-check skill.

Inspects the local agentfiles checkout, instruction/skill symlinks, configured
MCP server names per provider, Hindsight client status (without tokens), Paseo
provider toggles, and ~/.config/capstan/backends.yaml. Never modifies files,
never runs git fetch, and never prints secrets.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

try:
    import yaml
except ModuleNotFoundError:
    yaml = None

DEFAULT_AGENTFILES_REL = Path("projects/github.com/w3irdrobot/agentfiles")
SYNC_BRANCH = "main"
LS_REMOTE_TIMEOUT_SECONDS = 10

INSTRUCTION_FILES = {
    "maple": Path(".agents/AGENTS.md"),
    "claude": Path(".claude/CLAUDE.md"),
    "codex": Path(".codex/AGENTS.md"),
    "antigravity": Path(".gemini/config/AGENTS.md"),
    "opencode": Path(".config/opencode/AGENTS.md"),
}

SKILL_DIRS = {
    "shared": Path(".agents/skills"),
    "claude": Path(".claude/skills"),
    "antigravity": Path(".gemini/config/skills"),
    "opencode": Path(".config/opencode/skills"),
}

HINDSIGHT_WIRED_PROVIDERS = ("claude", "codex", "antigravity")
HINDSIGHT_HARNESS_NAMES = {
    "claude": "claude-code",
    "codex": "codex",
    "antigravity": "antigravity-cli",
}


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="inspect_node.py",
        description="Emit read-only JSON baseline for keel-check.",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home(),
        help="home directory to inspect (default: current user's home)",
    )
    parser.add_argument(
        "--agentfiles",
        type=Path,
        default=None,
        help="explicit agentfiles checkout path (default: inferred from ~/.agents/AGENTS.md)",
    )
    parser.add_argument(
        "--no-remote",
        action="store_true",
        help="skip read-only git ls-remote check against origin/main",
    )
    return parser.parse_args(argv)


def tilde_path(path, home):
    try:
        relative = path.relative_to(home)
        return f"~/{relative}"
    except ValueError:
        return str(path)


def infer_agentfiles_root(home, explicit):
    if explicit is not None:
        return explicit.expanduser().resolve()

    agents_link = home / ".agents/AGENTS.md"
    if agents_link.is_symlink() and agents_link.exists():
        resolved = agents_link.resolve()
        if resolved.name == "AGENTS.md" and resolved.parent.name == "instructions":
            return resolved.parents[1]

    return (home / DEFAULT_AGENTFILES_REL).resolve()


def run_git(checkout, *args, timeout=None):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def inspect_git(checkout, check_remote):
    git_dir = checkout / ".git"
    if not git_dir.exists():
        return {"is_git_repo": False}

    branch_proc = run_git(checkout, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None

    head_proc = run_git(checkout, "rev-parse", "HEAD")
    head = head_proc.stdout.strip() if head_proc.returncode == 0 else None

    status_proc = run_git(checkout, "status", "--porcelain", "--untracked-files=all")
    dirty_lines = []
    if status_proc.returncode == 0:
        dirty_lines = [line for line in status_proc.stdout.splitlines() if line]

    result = {
        "is_git_repo": True,
        "branch": branch,
        "head": head,
        "head_short": head[:12] if head else None,
        "dirty": bool(dirty_lines),
        "dirty_files": dirty_lines,
        "origin_main": None,
        "origin_main_short": None,
        "up_to_date": "skipped" if not check_remote else "unknown",
    }

    if not check_remote:
        return result

    try:
        remote_proc = run_git(
            checkout,
            "ls-remote",
            "--heads",
            "origin",
            SYNC_BRANCH,
            timeout=LS_REMOTE_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        result["remote_error"] = "git ls-remote timed out"
        return result

    if remote_proc.returncode != 0:
        detail = remote_proc.stderr.strip() or f"exit {remote_proc.returncode}"
        result["remote_error"] = detail
        return result

    origin_sha = None
    expected_ref = f"refs/heads/{SYNC_BRANCH}"
    for line in remote_proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[1] == expected_ref:
            origin_sha = parts[0].strip()
            break

    if not origin_sha:
        result["remote_error"] = f"origin has no {expected_ref}"
        return result

    result["origin_main"] = origin_sha
    result["origin_main_short"] = origin_sha[:12]
    if head is None:
        result["up_to_date"] = "unknown"
    elif head == origin_sha:
        result["up_to_date"] = "yes"
    else:
        result["up_to_date"] = "no"
    return result


def discover_expected_skills(checkout):
    skills_dir = checkout / "skills"
    if not skills_dir.is_dir():
        return []
    names = []
    for entry in sorted(skills_dir.iterdir()):
        is_skill = (
            entry.is_dir()
            and not entry.name.startswith(".")
            and (entry / "SKILL.md").is_file()
        )
        if is_skill:
            names.append(entry.name)
    return names


def inspect_instruction_links(home, checkout):
    expected_source = checkout / "instructions/AGENTS.md"
    expected_resolved = expected_source.resolve() if expected_source.exists() else None
    links = {}
    for tool, rel_path in INSTRUCTION_FILES.items():
        dest = home / rel_path
        entry = {"path": tilde_path(dest, home)}
        if not os.path.lexists(dest):
            entry["status"] = "missing"
        elif dest.is_symlink():
            raw_target = os.readlink(dest)
            entry["link_target"] = raw_target
            if not dest.exists():
                entry["status"] = "broken_link"
            elif expected_resolved is not None and dest.resolve() == expected_resolved:
                entry["status"] = "ok"
            else:
                entry["status"] = "wrong_target"
                entry["resolved"] = str(dest.resolve())
        else:
            entry["status"] = "regular_file"
        links[tool] = entry
    return links


def inspect_skill_dirs(home, checkout, expected_skills):
    expected_set = set(expected_skills)
    skills_root = (checkout / "skills").resolve()
    result = {}
    for label, rel_path in SKILL_DIRS.items():
        directory = home / rel_path
        if not directory.is_dir():
            result[label] = {"path": tilde_path(directory, home), "exists": False}
            continue

        present_expected = []
        broken_links = []
        extra_skills = []
        for entry in sorted(directory.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_symlink() and not entry.exists():
                broken_links.append(entry.name)
                continue
            if not (entry.is_dir() and (entry / "SKILL.md").is_file()):
                continue
            if entry.name in expected_set:
                points_here = (
                    entry.is_symlink()
                    and entry.resolve() == (skills_root / entry.name)
                )
                if points_here:
                    present_expected.append(entry.name)
                else:
                    extra_skills.append(entry.name)
            else:
                extra_skills.append(entry.name)

        missing_expected = sorted(expected_set - set(present_expected))
        result[label] = {
            "path": tilde_path(directory, home),
            "exists": True,
            "linked_agentfiles_count": len(present_expected),
            "expected_agentfiles_count": len(expected_skills),
            "missing_agentfiles_skills": missing_expected,
            "broken_links": broken_links,
            "extra_skills": extra_skills,
        }
    return result


def inspect_paseo(home):
    config_path = home / ".paseo/config.json"
    if not config_path.is_file():
        return {"config_present": False}

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {"config_present": True, "error": str(error)}

    agents = data.get("agents") if isinstance(data, dict) else None
    providers = agents.get("providers") if isinstance(agents, dict) else None
    if not isinstance(providers, dict):
        return {
            "config_present": True,
            "enabled_providers": [],
            "disabled_providers": [],
        }

    enabled = []
    disabled = []
    for name in sorted(providers):
        entry = providers[name]
        is_disabled = isinstance(entry, dict) and entry.get("enabled") is False
        if is_disabled:
            disabled.append(name)
        else:
            enabled.append(name)

    return {
        "config_present": True,
        "enabled_providers": enabled,
        "disabled_providers": disabled,
    }


def read_json_mcp_servers(path, key="mcpServers"):
    if not path.is_file():
        return {"config_present": False, "servers": []}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        return {"config_present": True, "servers": [], "error": str(error)}

    if not raw.strip():
        return {"config_present": True, "servers": [], "note": "empty file"}

    try:
        data = json.loads(raw)
    except ValueError as error:
        return {"config_present": True, "servers": [], "error": f"invalid JSON: {error}"}

    if not isinstance(data, dict):
        return {"config_present": True, "servers": [], "error": "top level is not a JSON object"}

    servers = data.get(key)
    if servers is None:
        return {"config_present": True, "servers": []}
    if not isinstance(servers, dict):
        return {"config_present": True, "servers": [], "error": f"{key} is not an object"}

    return {"config_present": True, "servers": sorted(str(name) for name in servers)}


def read_codex_mcp_servers(path):
    if not path.is_file():
        return {"config_present": False, "servers": []}
    try:
        raw = path.read_bytes()
    except OSError as error:
        return {"config_present": True, "servers": [], "error": str(error)}

    if not raw.strip():
        return {"config_present": True, "servers": [], "note": "empty file"}

    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return {"config_present": True, "servers": [], "error": f"invalid TOML: {error}"}

    servers = data.get("mcp_servers")
    if servers is None:
        return {"config_present": True, "servers": []}
    if not isinstance(servers, dict):
        return {"config_present": True, "servers": [], "error": "mcp_servers is not a table"}

    return {"config_present": True, "servers": sorted(str(name) for name in servers)}


def inspect_configured_mcps(home):
    return {
        "claude": read_json_mcp_servers(home / ".claude.json"),
        "codex": read_codex_mcp_servers(home / ".codex/config.toml"),
        "antigravity": read_json_mcp_servers(home / ".gemini/config/mcp_config.json"),
        "maple": {"config_present": False, "servers": [], "note": "no managed MCP config file"},
    }


def inspect_hindsight(home, configured_mcps):
    config_path = home / ".hindsight/coding-agent.json"
    if not config_path.is_file():
        return {"configured": False}

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {"configured": True, "error": str(error)}

    if not isinstance(data, dict):
        return {"configured": True, "error": "top level is not a JSON object"}

    mcp_name = data.get("mcpServerName")
    if not isinstance(mcp_name, str) or not mcp_name.strip():
        mcp_name = "hindsight"

    harnesses_raw = data.get("harnesses")
    harness_disabled = {}
    if isinstance(harnesses_raw, dict):
        for provider, harness_name in HINDSIGHT_HARNESS_NAMES.items():
            entry = harnesses_raw.get(harness_name)
            if isinstance(entry, dict) and entry.get("disabled") is True:
                harness_disabled[provider] = True

    wired_providers = [
        provider
        for provider in HINDSIGHT_WIRED_PROVIDERS
        if mcp_name in configured_mcps.get(provider, {}).get("servers", [])
    ]

    # Never expose apiToken or any secret field; only report presence.
    return {
        "configured": True,
        "disabled": data.get("disabled") is True,
        "server_mode": data.get("serverMode"),
        "api_url": data.get("apiUrl"),
        "mcp_server_name": mcp_name,
        "has_api_token": bool(data.get("apiToken")),
        "harness_disabled": harness_disabled,
        "wired_providers": wired_providers,
    }


def inspect_capstan_backends(home):
    backends_path = home / ".config/capstan/backends.yaml"
    if not backends_path.is_file():
        return {"present": False, "path": tilde_path(backends_path, home)}

    try:
        raw = backends_path.read_text(encoding="utf-8")
    except OSError as error:
        return {
            "present": True,
            "path": tilde_path(backends_path, home),
            "error": str(error),
        }

    if yaml is None:
        return {
            "present": True,
            "path": tilde_path(backends_path, home),
            "parsed": False,
            "raw": raw,
        }

    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as error:
        return {
            "present": True,
            "path": tilde_path(backends_path, home),
            "error": f"invalid YAML: {error}",
        }

    if data is None:
        return {
            "present": True,
            "path": tilde_path(backends_path, home),
            "parsed": True,
            "repos": {},
        }

    if not isinstance(data, dict) or not isinstance(data.get("repos"), dict):
        return {
            "present": True,
            "path": tilde_path(backends_path, home),
            "error": "missing top-level repos mapping",
        }

    return {
        "present": True,
        "path": tilde_path(backends_path, home),
        "parsed": True,
        "repos": data["repos"],
    }


def inspect_node(home, agentfiles_override=None, check_remote=True):
    home = home.expanduser().resolve()
    checkout = infer_agentfiles_root(home, agentfiles_override)
    checkout_exists = checkout.is_dir()
    expected_skills = discover_expected_skills(checkout) if checkout_exists else []
    configured_mcps = inspect_configured_mcps(home)

    return {
        "home": str(home),
        "agentfiles": {
            "path": str(checkout),
            "exists": checkout_exists,
            "git": inspect_git(checkout, check_remote) if checkout_exists else None,
            "expected_skills": expected_skills,
            "instruction_links": inspect_instruction_links(home, checkout),
            "skill_dirs": inspect_skill_dirs(home, checkout, expected_skills),
            "node_md_present": (home / ".config/agent-config/node.md").is_file(),
        },
        "paseo": inspect_paseo(home),
        "configured_mcps": configured_mcps,
        "hindsight": inspect_hindsight(home, configured_mcps),
        "capstan_backends": inspect_capstan_backends(home),
    }


def main(argv=None):
    args = parse_args(argv)
    report = inspect_node(
        home=args.home,
        agentfiles_override=args.agentfiles,
        check_remote=not args.no_remote,
    )
    json.dump(report, sys.stdout, indent=2, sort_keys=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
