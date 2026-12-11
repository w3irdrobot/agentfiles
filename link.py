#!/usr/bin/env python3
"""Link shared instructions, skills, and the global gitignore for selected local tools.

Run as `capstan-sync` (a link in ~/.local/bin), it updates this node for
Capstan instead: optionally fast-forwards the checkout, builds Capstan's pinned
tools, and relinks everything this checkout already provides here. Stale skill
and Capstan command links into this checkout are removed.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
SKILLS = ROOT / "skills"
INSTRUCTIONS = ROOT / "instructions/AGENTS.md"
GIT_IGNORE = ROOT / "git/ignore"
CAPSTAN_BIN = ROOT / "capstan/bin"
CAPSTAN_PASEO = ROOT / "capstan/paseo"
KEEL_BIN = ROOT / "keel/bin"
KEEL_COMMAND = KEEL_BIN / "keel"
TOOLS = ("maple", "codex", "claude", "opencode", "antigravity")
INSTRUCTION_PATHS = {
    "codex": ".codex/AGENTS.md",
    "claude": ".claude/CLAUDE.md",
    "opencode": ".config/opencode/AGENTS.md",
    "antigravity": ".gemini/config/AGENTS.md",
}
# Capstan's commands are links to this shim, which isn't a command itself.
CAPSTAN_SHIM = "capstan-command"
SYNC_COMMAND = "capstan-sync"
SYNC_BRANCH = "main"
# Set to the pulled commit when capstan-sync reruns itself, so it doesn't pull again.
PULLED_VARIABLE = "CAPSTAN_SYNC_PULLED"


def skill_directories(home, tools):
    directories = [home / ".agents/skills"]
    if "claude" in tools:
        directories.append(home / ".claude/skills")
    if "opencode" in tools:
        # Keep explicit discovery working when external skill discovery is off.
        directories.append(home / ".config/opencode/skills")
    if "antigravity" in tools:
        directories.append(home / ".gemini/config/skills")
    return directories


def links(home, tools=("maple",), capstan=False, keel=False):
    if not tools or len(set(tools)) != len(tools) or any(tool not in TOOLS for tool in tools):
        raise ValueError("Select unique tools from: " + ", ".join(TOOLS))
    names = sorted(path.name for path in SKILLS.iterdir()
                   if path.is_dir() and not path.name.startswith(".")
                   and (path / "SKILL.md").is_file())
    if not names:
        raise ValueError("No skills found under skills/")
    result = [(home / ".agents/AGENTS.md", INSTRUCTIONS),
              (home / ".config/git/ignore", GIT_IGNORE)]
    for tool in tools:
        if tool in INSTRUCTION_PATHS:
            result.append((home / INSTRUCTION_PATHS[tool], INSTRUCTIONS))
    directories = skill_directories(home, tools)
    for name in names:
        source = SKILLS / name
        if not (source / "SKILL.md").is_file():
            raise ValueError(f"Missing skill: {name}")
        for directory in directories:
            result.append((directory / name, source))
    if capstan:
        for command in sorted(CAPSTAN_BIN.glob("capstan-*")):
            if command.name != CAPSTAN_SHIM:
                result.append((home / ".local/bin" / command.name, command))
        result.append((home / ".local/bin" / SYNC_COMMAND, Path(__file__).resolve()))
    if keel:
        result.append((home / ".local/bin" / KEEL_COMMAND.name, KEEL_COMMAND))
    return result


def owned_link(destination, source):
    return (destination.is_symlink() and destination.exists()
            and destination.resolve() == source.resolve())


def preflight(home, plan):
    if not home.is_dir():
        raise ValueError(f"Target home must already exist: {home}")
    for destination, source in plan:
        if not source.exists():
            raise ValueError(f"Missing source: {source}")
        for parent in destination.parents:
            if parent == home:
                break
            if parent.is_symlink() or parent.exists() and not parent.is_dir():
                raise ValueError(f"Conflicting parent: {parent}")
        if os.path.lexists(destination):
            if owned_link(destination, source) or destination.resolve() == source.resolve():
                continue
            raise ValueError(f"Conflict: {destination}; move it manually after review")
        if any(parent.is_symlink() for parent in destination.parents if parent != home):
            raise ValueError(f"Refusing to create files through a linked parent: {destination}")


def check_environment(home, tools):
    config_variables = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR",
                        "opencode": "XDG_CONFIG_HOME"}
    # Git reads the global ignore file from XDG_CONFIG_HOME too.
    variables = {"XDG_CONFIG_HOME"} | {config_variables[tool] for tool in tools
                                       if tool in config_variables}
    expected = {"CODEX_HOME": home / ".codex", "CLAUDE_CONFIG_DIR": home / ".claude",
                "XDG_CONFIG_HOME": home / ".config"}
    for variable in sorted(variables):
        value = os.environ.get(variable)
        if value and Path(value).expanduser().resolve() != expected[variable]:
            raise ValueError(f"Custom {variable} is unsupported; use the tool's default layout")
    if "codex" in tools and os.path.lexists(home / ".codex/AGENTS.override.md"):
        raise ValueError("Codex AGENTS.override.md would shadow shared instructions; "
                         "review it first")
    # A configured excludes file replaces ~/.config/git/ignore, so linking it
    # would look done while Git ignores it.
    for scope in ("--system", "--global"):
        excludes = subprocess.run(
            ["git", "config", scope, "--includes", "--get", "core.excludesFile"],
            env={**os.environ, "HOME": str(home)}, capture_output=True, text=True)
        if excludes.returncode == 0:
            raise ValueError(f"core.excludesFile is set to {excludes.stdout.strip()} in "
                             f"Git's {scope[2:]} config, so Git won't read "
                             "~/.config/git/ignore; review it first")
        if excludes.returncode != 1:  # 1 is "not set"; anything else is a broken config
            raise ValueError(f"couldn't read Git's {scope[2:]} config: "
                             f"{excludes.stderr.strip()}")


def remove_stale_links(home, tools, capstan, keel, plan, dry_run):
    """Remove links into this checkout that aren't part of the current plan."""
    planned = {destination for destination, _ in plan}
    scopes = [(directory, SKILLS, "*") for directory in skill_directories(home, tools)]
    if capstan:
        scopes.append((home / ".local/bin", CAPSTAN_BIN, "capstan-*"))
    if keel:
        scopes.append((home / ".local/bin", KEEL_BIN, "keel*"))
    for directory, source_root, pattern in scopes:
        if not directory.is_dir() or directory.is_symlink():
            continue
        for destination in sorted(directory.glob(pattern)):
            if destination in planned or not destination.is_symlink():
                continue
            target = Path(os.path.abspath(destination.parent / os.readlink(destination)))
            if target != source_root / destination.name:
                continue
            if dry_run:
                print(f"Would remove stale link: {destination}")
            else:
                destination.unlink()
                print(f"Removed stale link: {destination}")


def link_all(home, tools, capstan=False, keel=False, dry_run=False):
    check_environment(home, tools)
    plan = links(home, tools, capstan, keel)
    preflight(home, plan)
    for destination, source in plan:
        if destination.exists() and destination.resolve() == source.resolve():
            print(f"Already linked: {destination}")
            continue
        if dry_run:
            print(f"Would link: {destination} -> {source}")
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(os.path.relpath(source, destination.parent),
                                   target_is_directory=source.is_dir())
            print(f"Linked: {destination} -> {source}")
    remove_stale_links(home, tools, capstan, keel, plan, dry_run)


def linked_tools(home):
    """The tools whose instructions already link to this checkout; Maple has no own link."""
    if not owned_link(home / ".agents/AGENTS.md", INSTRUCTIONS):
        raise ValueError(f"{home / '.agents/AGENTS.md'} doesn't link to this checkout; "
                         "run link.py --tools ... first")
    return ("maple", *(tool for tool, path in INSTRUCTION_PATHS.items()
                       if owned_link(home / path, INSTRUCTIONS)))


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def check_clean_main():
    branch = git("symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if branch != SYNC_BRANCH:
        raise ValueError(f"{ROOT} is on {branch or 'a detached HEAD'}, not {SYNC_BRANCH}; "
                         "not pulling")
    status = git("status", "--porcelain", "--untracked-files=all")
    if status.returncode != 0 or status.stdout:
        raise ValueError(f"{ROOT} has local changes; not pulling over them:\n{status.stdout}")


def pull(rev=None):
    """Fast-forward a clean checkout of main to origin's main or `rev` (D-003).

    Returns the commit it's now at and whether it moved, so the caller can rerun
    the new code and send other hosts to the same commit.
    """
    check_clean_main()
    # By name, so a main that's gone from origin fails instead of leaving a stale ref.
    fetched = git("fetch", "--quiet", "origin",
                  f"+refs/heads/{SYNC_BRANCH}:refs/remotes/origin/{SYNC_BRANCH}")
    if fetched.returncode != 0:
        raise ValueError(f"git fetch failed: {fetched.stderr.strip()}")
    # The full ref, so a local branch or tag named origin/main can't stand in.
    target = rev or f"refs/remotes/origin/{SYNC_BRANCH}"
    resolved = git("rev-parse", "--verify", "--quiet", f"{target}^{{commit}}")
    if resolved.returncode != 0:
        raise ValueError(f"{target} isn't a commit here")
    commit = resolved.stdout.strip()
    # Every host must be able to reach a pin from the same fetch of main.
    on_main = git("merge-base", "--is-ancestor", commit,
                  f"refs/remotes/origin/{SYNC_BRANCH}")
    if on_main.returncode != 0:
        raise ValueError(f"{target} isn't on origin's {SYNC_BRANCH}; only pin commits there")
    before = git("rev-parse", "HEAD").stdout.strip()
    check_clean_main()  # again, right before touching the checkout
    # Ignored files are local work too; refuse rather than overwrite them.
    merged = git("merge", "--ff-only", "--no-overwrite-ignore", "--quiet", commit)
    after = git("rev-parse", "HEAD").stdout.strip()
    if merged.returncode != 0 or after != commit:
        detail = merged.stderr.strip() or f"HEAD is at {after}, ahead of it"
        raise ValueError(f"{ROOT} can't fast-forward to {target}; not pulling:\n{detail}")
    print(f"Checkout at {after[:12]}" + ("" if after == before else f" (was {before[:12]})"))
    return after, after != before


def build_tools(home):
    """Build Capstan's pinned tools and the Paseo helper's packages."""
    tools = home / ".local/state/capstan/tools"
    tools.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["nix", "build", f"{ROOT}#capstan-tools", "--out-link", str(tools)],
                   check=True)
    path = f"{tools / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
    subprocess.run(["pnpm", "install", "--frozen-lockfile", "--silent"], cwd=CAPSTAN_PASEO,
                   env={**os.environ, "PATH": path}, check=True)
    print(f"Built tools: {tools}")


def sync_hosts(commit):
    """Run `capstan-sync --pull --rev <commit>` on every other connected Capstan host.

    It goes through a Paseo terminal, since that's how Capstan reaches a host.
    Each host needs capstan-sync linked once by hand first. Returns the failures.
    """
    status = subprocess.run([str(CAPSTAN_BIN / "capstan-status"), "--json"],
                            capture_output=True, text=True, check=True)
    failures = []
    command = f'"$HOME/.local/bin/{SYNC_COMMAND}"'
    command += f" --pull --rev {commit}"
    for host in json.loads(status.stdout)["hosts"]:
        if host["isSelf"]:
            continue
        if not host["online"]:
            failures.append(f"{host['label']}: not connected")
            continue
        cwd = host["tags"].get("checkout_root")
        if not cwd:
            failures.append(f"{host['label']}: no checkout_root tag")
            continue
        result = subprocess.run(
            [str(CAPSTAN_BIN / "capstan-paseo"), "run", "--server", host["serverId"],
             "--cwd", cwd, "--script", command], capture_output=True, text=True)
        if result.returncode != 0:
            failures.append(f"{host['label']}: {result.stderr.strip()}")
            continue
        ran = json.loads(result.stdout)
        print(f"--- {host['label']} ---\n{ran['output'].rstrip()}")
        if ran["exitCode"] != 0:
            failures.append(f"{host['label']}: capstan-sync exited {ran['exitCode']}")
    return failures


def sync(argv):
    parser = argparse.ArgumentParser(
        prog=SYNC_COMMAND,
        description="Update this node for Capstan: pull, build tools, and relink.")
    parser.add_argument("--pull", action="store_true",
                        help=f"fast-forward a clean checkout to origin/{SYNC_BRANCH} first")
    parser.add_argument("--rev", help="with --pull, fast-forward to this commit instead")
    parser.add_argument("--all-hosts", action="store_true",
                        help="with --pull, then bring every other connected Capstan host "
                        "to the same commit")
    args = parser.parse_args(argv)
    if (args.rev or args.all_hosts) and not args.pull:
        parser.error("--rev and --all-hosts go with --pull")
    home = Path.home().resolve()
    try:
        commit = None
        if args.pull:
            if os.environ.get(PULLED_VARIABLE):
                commit = os.environ[PULLED_VARIABLE]
            else:
                commit, moved = pull(args.rev)
                if moved:
                    # Rerun the code just pulled; it may link or build differently.
                    os.environ[PULLED_VARIABLE] = commit
                    # exec drops anything still buffered, such as the pull's report
                    # when output is piped.
                    sys.stdout.flush()
                    os.execv(sys.executable, [sys.executable, sys.argv[0], *argv])
        build_tools(home)
        link_all(home, linked_tools(home), capstan=True)
        if args.all_hosts:
            # Every host goes to the commit this one is at, not its own origin/main.
            failures = sync_hosts(commit)
            if failures:
                print(f"{SYNC_COMMAND}: failed on " + "; ".join(failures), file=sys.stderr)
                return 1
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"{SYNC_COMMAND}: {error}", file=sys.stderr)
        return 1
    return 0


def main():
    if Path(sys.argv[0]).name == SYNC_COMMAND:
        return sync(sys.argv[1:])
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="For Paseo, run on the daemon host and select the providers it launches.",
    )
    parser.add_argument("--home", type=Path, default=Path.home(),
                        help="existing target home (default: current user's home)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--tools", required=True,
                        help="comma-separated selection: " + ",".join(TOOLS))
    parser.add_argument("--capstan", action="store_true",
                        help="also link Capstan's commands into ~/.local/bin")
    parser.add_argument("--keel", action="store_true",
                        help="also link the keel command into ~/.local/bin")
    args = parser.parse_args()
    home = args.home.expanduser().resolve()
    try:
        link_all(home, tuple(args.tools.split(",")), capstan=args.capstan, keel=args.keel,
                 dry_run=args.dry_run)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"agentfiles: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
