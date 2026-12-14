#!/usr/bin/env python3
"""Workspace inventory and explicitly reviewed Agent incremental-cache cleanup."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid


SKIP = {
    ".git", ".cache", ".cargo", ".nix", ".direnv", ".venv", "venv",
    "secrets", "env", "state", "logs", "node_modules", "target", "dist",
    "build", ".next", "result", "vendor",
}
OUTPUTS = {"target", "node_modules", "dist", "build", ".next"}
HIDDEN_ROOTS = {".worktrees", ".paseo-worktrees"}
RETENTION_DAYS = 7
DAY_NS = 86400 * 1_000_000_000
INCREMENTAL_SCHEMA = "node-cleanup-incremental-v1"
EXECUTABLE_SCHEMA = "node-cleanup-executables-preview-v1"
EXECUTABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*-[0-9a-f]{16}\Z")
PROCESS_SNAPSHOT_SCHEMA = "node-cleanup-process-references-v1"
PROCESS_SNAPSHOT_MAX_AGE = 600
NAMESPACE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*-[a-z0-9]+\Z")
BUILD_PROCESSES = {
    "cargo", "rustc", "rustdoc", "clippy-driver", "cc", "gcc", "cc1",
    "cc1plus", "clang", "clang++", "ld", "ld.lld", "rust-lld", "ninja",
}


class CheckError(RuntimeError):
    pass


def overlaps(left, right):
    return left == right or left in right.parents or right in left.parents


def inside(path, root):
    return path == root or root in path.parents


def local_directory(value, root=None):
    path = Path(value).expanduser().absolute()
    if not path.is_dir() or path.resolve() != path:
        raise CheckError(f"Not a real, non-symlink directory: {path}")
    if root is not None and not inside(path, root):
        raise CheckError(f"Directory lies outside the configured root: {path}")
    return path


def history_directory(value=None):
    state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home()/".local/state")))
    return Path(value).expanduser().absolute() if value else state.absolute()/"node-cleanup/history"


def preserved_paths(history):
    paths = {Path.home()/".cache/build-metrics", history, history_directory().parent,
             Path.home()/".local/libexec/cargo-metrics"}
    if os.environ.get("CARGO_METRICS_DIR"):
        paths.add(Path(os.environ["CARGO_METRICS_DIR"]).expanduser().absolute())
    # Resolve aliases for protection only, never for traversal.
    return tuple(sorted({p.resolve() for p in paths} | paths))


def private_history_day(directory, date):
    if directory.resolve() != directory:
        raise CheckError("History directory must not contain symlink or non-canonical components")
    # mkdir(parents=True) would give intermediate directories default permissions.
    missing = []
    path = directory
    while not path.exists():
        missing.append(path)
        path = path.parent
    for path in reversed(missing):
        path.mkdir(mode=0o700, exist_ok=True)
    def verify_private(path):
        stat = path.stat()
        if path.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise CheckError("History directory must be private (0700), owned, and not symlinked")
    verify_private(directory)
    day = directory/date
    day.mkdir(mode=0o700, exist_ok=True)
    verify_private(day)
    return day


def save_history(report, directory):
    """Publish a complete immutable JSON document, never overwrite old history."""
    day = private_history_day(directory, report["generated_at"][:10])
    destination = day/(report["report_id"] + ".json")
    temporary = day/("." + str(uuid.uuid4()) + ".tmp")
    report["history"] = {"enabled": True, "saved": True, "path": str(destination)}
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        # Hard-link publication is atomic and refuses an existing destination.
        os.link(temporary, destination)
        parent_fd = os.open(day, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def agent_cache_root():
    return Path.home()/".cache/cargo-build/maple-agent"


def active_builds():
    """Read process names, not arguments or environments, for this execution user."""
    found = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if process.stat().st_uid != os.getuid():
                continue
            name = (process/"comm").read_text().strip()
            if name in BUILD_PROCESSES or name.startswith("cargo-"):
                found.append({"pid": int(process.name), "command": name})
        except FileNotFoundError:
            continue
        except OSError as error:
            raise CheckError("Could not establish build activity") from error
    return found


def incremental_roots(cache, leaf="incremental"):
    local_directory(cache)
    roots = []
    for host in sorted(cache.iterdir()):
        if not host.is_dir():
            continue
        local_directory(host)
        for toolchain in sorted(host.iterdir()):
            if not toolchain.is_dir() or not toolchain.name.startswith("rust-"):
                continue
            local_directory(toolchain)
            root = toolchain/"debug"/leaf
            if root.exists():
                local_directory(root)
                roots.append(root)
    return roots


def referenced_inodes(deadline, proc_root=Path("/proc")):
    """Snapshot this user's executable, mapped and open files without logging paths."""
    references = set()
    for process in proc_root.glob("[0-9]*"):
        if time.monotonic() >= deadline:
            raise CheckError("Process scan time budget exhausted")
        try:
            if process.stat().st_uid != os.getuid():
                continue
            # Read maps rather than map_files: dereferencing map_files requires
            # extra privileges on some Linux kernels, even for our own processes.
            for line in (process/"maps").read_text().splitlines():
                fields = line.split(None, 5)
                major, minor = fields[3].split(":")
                inode = int(fields[4])
                if inode:
                    references.add((os.makedev(int(major, 16), int(minor, 16)), inode))
            links = [process/"exe", *(process/"fd").iterdir()]
            for link in links:
                try:
                    info = link.stat()
                    references.add((info.st_dev, info.st_ino))
                except FileNotFoundError:
                    # Exited processes, zombies and closed descriptors are normal.
                    continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError, IndexError) as error:
            raise CheckError(f"Could not inspect process {process.name}; preview blocked") from error
    return references


def executable_candidate(path, cutoff_ns, references):
    """Only direct, hashed, owned ELF executables qualify; no libraries or scripts."""
    info = path.lstat()
    if not EXECUTABLE_NAME.fullmatch(path.name):
        return None, "not_a_hashed_executable"
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return None, "not_an_owned_regular_file"
    if not info.st_mode & 0o111:
        return None, "not_executable"
    if info.st_mtime_ns >= cutoff_ns:
        return None, "modified_within_7_days"
    if (info.st_dev, info.st_ino) in references:
        return None, "running_mapped_or_open"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(stream.fileno())
        if current != info:
            raise CheckError(f"File changed while inspecting: {path}")
        if stream.read(4) != b"\x7fELF":
            return None, "not_elf"
    return {
        "path": str(path), "device": info.st_dev, "inode": info.st_ino,
        "size_bytes": info.st_size, "allocated_bytes": info.st_blocks * 512,
        "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
        "mode": info.st_mode, "hardlinks": info.st_nlink,
    }, None


def load_process_snapshot(path):
    """Root-owned evidence is accepted only for a short-lived, non-deleting preview."""
    path = Path(path).expanduser().absolute()
    if path.resolve() != path:
        raise CheckError("Process snapshot must have no symlink components")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise CheckError("Process snapshot must be a root-owned file, not group/world writable")
        contents = stream.read()
        report = json.loads(contents)
    if report.get("schema") != PROCESS_SNAPSHOT_SCHEMA:
        raise CheckError("Not a process-reference snapshot")
    if report.get("checks_complete") is not True or report.get("scanner_euid") != 0:
        raise CheckError("Process snapshot scan was not complete or privileged")
    if report.get("target_uid") != os.getuid() or report.get("scope") != "all-processes":
        raise CheckError("Process snapshot user or scan scope differs")
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if report.get("boot_id") != boot_id or report.get("hostname") != os.uname().nodename:
        raise CheckError("Process snapshot belongs to another node or boot")
    started = report.get("started_monotonic")
    finished = report.get("finished_monotonic")
    now = time.monotonic()
    if not isinstance(started, (int, float)) or not isinstance(finished, (int, float)):
        raise CheckError("Process snapshot timestamps are missing")
    if not 0 <= started <= finished <= now or now - started > PROCESS_SNAPSHOT_MAX_AGE:
        raise CheckError("Process snapshot is stale or has invalid timestamps; rerun the root scanner")
    references = report.get("references")
    if not isinstance(references, list):
        raise CheckError("Process snapshot references are missing")
    for item in references:
        if not isinstance(item, list) or len(item) != 2:
            raise CheckError("Invalid process snapshot reference")
        if any(type(value) is not int or value < 0 for value in item):
            raise CheckError("Invalid process snapshot device/inode")
    evidence = {
        "path": str(path), "started_monotonic": started,
        "finished_monotonic": finished, "inspected_processes": report.get("inspected_processes"),
        "sha256": hashlib.sha256(contents.encode()).hexdigest(),
    }
    return {tuple(item) for item in references}, evidence


def preview_executables(history, seconds, process_snapshot=None):
    report = incremental_report("dry-run")
    report.update(schema=EXECUTABLE_SCHEMA, scope="agent-executables",
                  event="executable_cleanup_preview", deletion_permitted=False)
    report["warnings"] = [
        "Preview only; executable deletion is not implemented.",
        "Modification age is not last use. Removing an old executable can require relinking.",
        "Process references are a snapshot, not protection against a later direct launch.",
        "Allocated bytes deduplicate candidate hardlinks, not Btrfs shared extents.",
        "Libraries, incremental state, final target paths, source and history are outside this scope.",
    ]
    deadline = time.monotonic() + seconds
    inodes = {}
    try:
        cache = agent_cache_root()
        check_cache_scope(cache, history)
        roots = incremental_roots(cache, leaf="deps")
        with cargo_cache_locks(roots):
            check_cache_scope(cache, history)
            if process_snapshot is None:
                references = referenced_inodes(deadline)
            else:
                references, evidence = load_process_snapshot(process_snapshot)
                report["process_snapshot"] = evidence
            for root in roots:
                info = root.stat()
                report["roots"].append({"path": str(root), "device": info.st_dev,
                                        "inode": info.st_ino})
                for path in sorted(root.iterdir()):
                    if time.monotonic() >= deadline:
                        raise CheckError("Executable scan time budget exhausted")
                    item, reason = executable_candidate(path, report["cutoff_ns"], references)
                    if item is None:
                        report["kept"].append({"path": str(path), "reason": reason})
                        continue
                    report["candidates"].append(item)
                    inodes[(item["device"], item["inode"])] = item["allocated_bytes"]
            report["checks_complete"] = True
    except (CheckError, OSError) as error:
        report["blocked_reasons"].append(str(error))
    report["estimated_allocated_bytes"] = sum(inodes.values())
    return report


def executables_human(report):
    lines = [
        f"Agent executable preview — {report['generated_at']}",
        f"Candidates older than {RETENTION_DAYS} days: {len(report['candidates'])}; "
        f"allocated estimate: {report['estimated_allocated_bytes']/1024**3:.2f} GiB",
    ]
    for item in report["candidates"]:
        lines.append(f"  {item['allocated_bytes']/1024**3:.2f} GiB  {item['path']}")
    if report.get("history", {}).get("saved"):
        lines.append("History saved: " + report["history"]["path"])
    lines.extend("Blocked: " + reason for reason in report["blocked_reasons"])
    lines.extend("Warning: " + warning for warning in report["warnings"])
    return "\n".join(lines)


@contextmanager
def cargo_cache_locks(roots):
    """Cargo 1.98 uses flock on build-dir/debug/.cargo-build-lock on Linux."""
    with ExitStack() as stack:
        for root in roots:
            directory = root.parent
            # Optional legacy/artifact locks protect older layouts as well.
            paths = [directory/".cargo-build-lock"]
            paths.extend(p for p in (directory/".cargo-lock", directory/".cargo-artifact-lock")
                         if os.path.lexists(p))
            for path in paths:
                try:
                    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
                    stack.callback(os.close, fd)
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                        raise CheckError(f"Not an owned Cargo lock file: {path}")
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    raise CheckError(f"Cargo lock unavailable or busy: {path}") from error
        yield


def scan_namespace(path, deadline):
    """Inspect metadata only. Age is newest recursive mtime, never last-use time."""
    digest = hashlib.sha256()
    newest = 0
    inodes = {}
    root_info = path.lstat()
    device = root_info.st_dev
    stack = [path]
    while stack:
        if time.monotonic() >= deadline:
            raise CheckError("Incremental scan time budget exhausted")
        current = stack.pop()
        info = current.lstat()
        if info.st_uid != os.getuid() or info.st_dev != device:
            raise CheckError("Foreign-owned or cross-filesystem entry")
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise CheckError("Symlink or non-file entry")
        newest = max(newest, info.st_mtime_ns)
        # Do not hash ctime/nlink: pruning another namespace can change those
        # on a shared hardlink without changing this namespace's contents.
        metadata = [str(current.relative_to(path)), info.st_dev, info.st_ino,
                    info.st_mode, info.st_size, info.st_mtime_ns]
        digest.update(json.dumps(metadata).encode())
        inodes[(info.st_dev, info.st_ino)] = info.st_blocks * 512
        if stat.S_ISDIR(info.st_mode):
            if os.path.ismount(current):
                raise CheckError("Mounted directory inside incremental namespace")
            stack.extend(sorted(current.iterdir(), reverse=True))
    return {
        "path": str(path), "device": device, "inode": root_info.st_ino,
        "root_ctime_ns": root_info.st_ctime_ns, "signature": digest.hexdigest(),
        "newest_mtime_ns": newest, "allocated_bytes": sum(inodes.values()),
    }, inodes


def incremental_report(mode):
    now = datetime.now(timezone.utc).isoformat()
    usage = shutil.disk_usage(agent_cache_root())
    return {
        "schema": INCREMENTAL_SCHEMA, "scope": "agent-incremental", "mode": mode,
        "event": "incremental_cleanup_preview", "report_id": str(uuid.uuid4()),
        "generated_at": now, "hostname": os.uname().nodename, "uid": os.getuid(),
        "collector_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "cache_root": str(agent_cache_root()), "retention_days": RETENTION_DAYS,
        "cutoff_ns": time.time_ns() - RETENTION_DAYS * DAY_NS,
        "checks_complete": False, "candidates": [], "kept": [], "roots": [],
        "estimated_allocated_bytes": 0, "blocked_reasons": [],
        "storage": {"total_bytes": usage.total, "used_bytes": usage.used,
                    "free_bytes": usage.free},
        "warnings": [
            "Age is newest recursive modification time, not proven last use.",
            "Allocated-byte estimates deduplicate hardlinks across candidates, but not Btrfs shared extents; reclaimed space may be smaller.",
            "Only debug incremental namespaces are eligible. Dependencies, binaries, workspaces and history are preserved.",
            "Observed free-space changes can include other filesystem activity.",
        ],
    }


def check_cache_scope(cache, history):
    local_directory(cache)
    if cache.stat().st_uid != os.getuid():
        raise CheckError("Agent cache is not owned by this user")
    for kept in preserved_paths(history):
        if overlaps(cache, kept):
            raise CheckError(f"Cache overlaps preserved data: {kept}")
    if not shutil.rmtree.avoids_symlink_attacks:
        raise CheckError("This Python lacks symlink-safe directory removal")
    builds = active_builds()
    if builds:
        raise CheckError("Build processes are active: " + ", ".join(
            f"{p['command']} (PID {p['pid']})" for p in builds))


def preview_incremental(history, seconds):
    cache = agent_cache_root()
    report = incremental_report("dry-run")
    deadline = time.monotonic() + seconds
    candidate_inodes = {}
    try:
        check_cache_scope(cache, history)
        roots = incremental_roots(cache)
        with cargo_cache_locks(roots):
            check_cache_scope(cache, history)
            for root in roots:
                info = root.stat()
                report["roots"].append({"path": str(root), "device": info.st_dev,
                                        "inode": info.st_ino})
                for path in sorted(root.iterdir()):
                    reason = None
                    if not NAMESPACE_NAME.fullmatch(path.name) or not path.is_dir():
                        reason = "unrecognized_namespace"
                    else:
                        try:
                            namespace, inodes = scan_namespace(path, deadline)
                            if namespace["newest_mtime_ns"] >= report["cutoff_ns"]:
                                reason = "modified_within_7_days"
                            else:
                                report["candidates"].append(namespace)
                                candidate_inodes.update(inodes)
                        except (CheckError, OSError) as error:
                            reason = str(error)
                            if time.monotonic() >= deadline:
                                raise CheckError(reason) from error
                    if reason:
                        report["kept"].append({"path": str(path), "reason": reason})
            report["checks_complete"] = True
    except (CheckError, OSError) as error:
        report["blocked_reasons"].append(str(error))
    report["estimated_allocated_bytes"] = sum(candidate_inodes.values())
    return report


def load_incremental_plan(path, history):
    path = local_directory(path.parent)/path.name
    info = path.lstat()
    if not inside(path, history) or not stat.S_ISREG(info.st_mode):
        raise CheckError("Apply requires a regular preview file inside the history directory")
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise CheckError("Preview file must be private and owned by this user")
    plan = json.loads(path.read_text())
    if plan.get("schema") != INCREMENTAL_SCHEMA or plan.get("mode") != "dry-run":
        raise CheckError("Not an incremental cleanup preview")
    if not plan.get("checks_complete"):
        raise CheckError("Cannot apply an incomplete preview")
    if plan.get("hostname") != os.uname().nodename or plan.get("uid") != os.getuid():
        raise CheckError("Preview belongs to a different node or user")
    if plan.get("cache_root") != str(agent_cache_root()) or plan.get("retention_days") != RETENTION_DAYS:
        raise CheckError("Preview scope or retention policy differs")
    if plan["cutoff_ns"] > time.time_ns() - RETENTION_DAYS * DAY_NS:
        raise CheckError("Preview cutoff is too recent")
    return plan


def journal_event(output, event):
    output.write(json.dumps(event) + "\n")
    output.flush()
    os.fsync(output.fileno())


@contextmanager
def cleanup_signals():
    previous = {}

    def interrupt(signum, _frame):
        raise CheckError(f"Cleanup interrupted by signal {signum}")

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        previous[signum] = signal.signal(signum, interrupt)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def apply_incremental(plan, history, seconds):
    cache = agent_cache_root()
    check_cache_scope(cache, history)
    roots = incremental_roots(cache)
    identities = {str(p): (p.stat().st_dev, p.stat().st_ino) for p in roots}
    for root in plan["roots"]:
        if identities.get(root["path"]) != (root["device"], root["inode"]):
            raise CheckError("Incremental root changed since preview")
    seen = set()
    for item in plan["candidates"]:
        path = Path(item["path"])
        if str(path.parent) not in identities or not NAMESPACE_NAME.fullmatch(path.name):
            raise CheckError("Candidate lies outside the incremental scope")
        if item["path"] in seen:
            raise CheckError("Duplicate candidate in preview")
        seen.add(item["path"])

    report = incremental_report("apply")
    report.update(event="incremental_cleanup_started", plan_id=plan["report_id"])
    report["candidates"] = plan["candidates"]
    report["roots"] = plan["roots"]
    report["cutoff_ns"] = plan["cutoff_ns"]
    report["estimated_allocated_bytes"] = plan["estimated_allocated_bytes"]
    report["removed"] = []
    report["skipped"] = []
    report["outcome"] = "started"
    deadline = time.monotonic() + seconds
    with cargo_cache_locks(roots):
        check_cache_scope(cache, history)
        for root in plan["roots"]:
            info = local_directory(root["path"]).stat()
            if (info.st_dev, info.st_ino) != (root["device"], root["inode"]):
                raise CheckError("Incremental root changed while acquiring locks")
        # A durable start report and item journal must exist before the first unlink.
        start_path = save_history(report, history)
        report["start_report"] = str(start_path)
        journal_path = start_path.with_suffix(".jsonl")
        fd = os.open(journal_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        report["journal_path"] = str(journal_path)
        with os.fdopen(fd, "w") as output, cleanup_signals():
            current_path = None
            try:
                for item in plan["candidates"]:
                    current_path = item["path"]
                    path = Path(current_path)
                    current, _ = scan_namespace(path, deadline)
                    if current != item:
                        report["skipped"].append({"path": current_path,
                                                  "reason": "changed_since_preview"})
                        continue
                    if current["newest_mtime_ns"] >= plan["cutoff_ns"]:
                        raise CheckError("Candidate no longer meets retention cutoff")
                    journal_event(output, {"event": "item_started", "path": current_path,
                                           "timestamp": datetime.now(timezone.utc).isoformat()})
                    shutil.rmtree(path)
                    if os.path.lexists(path):
                        raise CheckError("Removed namespace still exists")
                    report["removed"].append(current_path)
                    journal_event(output, {"event": "item_removed", "path": current_path,
                                           "timestamp": datetime.now(timezone.utc).isoformat()})
                report["outcome"] = "completed_with_skips" if report["skipped"] else "completed"
                report["checks_complete"] = not report["skipped"]
            except (CheckError, OSError) as error:
                report["outcome"] = "incomplete"
                report["failed_path"] = current_path
                report["blocked_reasons"].append(str(error))
            # Never claim the sum of du estimates was reclaimed.
            after = shutil.disk_usage(cache)
            report["storage_after"] = {"total_bytes": after.total, "used_bytes": after.used,
                                       "free_bytes": after.free}
            report["free_space_delta_bytes"] = after.free - report["storage"]["free_bytes"]
            report["event"] = "incremental_cleanup_finished"
            report["report_id"] = str(uuid.uuid4())
            report["generated_at"] = datetime.now(timezone.utc).isoformat()
            journal_event(output, {"event": report["event"], "outcome": report["outcome"],
                                   "timestamp": report["generated_at"]})
    return report


def incremental_human(report):
    gib = 1024**3
    lines = [f"Agent incremental cleanup: {report['mode']} — {report['generated_at']}",
             f"Keep at least {RETENTION_DAYS} days of modification history",
             f"Candidates: {len(report['candidates'])}; allocated estimate: "
             f"{report['estimated_allocated_bytes']/gib:.2f} GiB"]
    for item in report["candidates"]:
        lines.append(f"  {item['allocated_bytes']/gib:.2f} GiB  {item['path']}")
    lines.append(f"Kept namespaces/entries: {len(report['kept'])}")
    if report.get("history", {}).get("saved"):
        lines.append("History saved: " + report["history"]["path"])
    if report["mode"] == "apply":
        lines.append(f"Outcome: {report['outcome']}; removed: {len(report['removed'])}; "
                     f"skipped: {len(report['skipped'])}")
        lines.append(f"Observed free-space change: {report['free_space_delta_bytes']/gib:+.2f} GiB")
    lines.extend("Blocked: " + reason for reason in report["blocked_reasons"])
    lines.extend("Warning: " + warning for warning in report["warnings"])
    return "\n".join(lines)


class Inventory:
    def __init__(self, root, paseo=None, mde_roots=(), seconds=120, max_entries=50000,
                 usage_paths=(), protected_paths=None):
        self.root = root
        self.paseo = paseo
        self.mde_roots = tuple(mde_roots)
        self.usage_paths = tuple(usage_paths)
        self.protected_paths = (preserved_paths(history_directory()) if protected_paths is None
                                else tuple(protected_paths))
        self.deadline = time.monotonic() + seconds
        self.max_entries = max_entries
        self.entries = 0
        self.warnings = []
        self.complete = True
        self.active_paths = []
        self.workspace_paths = []
        self.activity_known = False
        self.env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                     "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            self.env.pop(name, None)

    def command(self, args, timeout=10):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CheckError("Report time budget exhausted")
        try:
            result = subprocess.run(
                args, capture_output=True, env=self.env,
                timeout=min(timeout, remaining), check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CheckError(f"{Path(args[0]).name} check unavailable or timed out") from error
        if result.returncode:
            # Do not print command diagnostics: providers can include private state.
            raise CheckError(f"{Path(args[0]).name} check failed (exit {result.returncode})")
        return result.stdout

    def activity(self):
        if not self.paseo:
            self.warnings.append("Paseo activity was not configured; all work is protected.")
            return
        try:
            workspaces = json.loads(self.command(
                [str(self.paseo), "workspace", "ls", "--background", "--json"], 20))
            agents = json.loads(self.command(
                [str(self.paseo), "ls", "-a", "-g", "--json"], 20))
            if not isinstance(workspaces, list) or not isinstance(agents, list):
                raise CheckError("Unexpected Paseo listing schema")
            for workspace in workspaces:
                if not isinstance(workspace, dict) or not isinstance(workspace.get("cwd"), str):
                    raise CheckError("Paseo workspace has no usable path")
                self.workspace_paths.append(self.activity_path(workspace["cwd"]))
            for agent in agents:
                if not isinstance(agent, dict) or agent.get("status") not in {"running", "idle", "closed"}:
                    raise CheckError("Unknown Paseo agent status")
                if agent["status"] != "closed":
                    if not isinstance(agent.get("cwd"), str):
                        raise CheckError("Active Paseo agent has no usable path")
                    self.active_paths.append(self.activity_path(agent["cwd"]))
            self.activity_known = True
        except (CheckError, ValueError, TypeError):
            self.warnings.append("Paseo activity could not be established; all work is protected.")

    @staticmethod
    def activity_path(value):
        # Paseo's agent list abbreviates this user's home, unlike workspace ls.
        # Do not interpret shell variables or arbitrary relative paths.
        path = Path.home()/value[2:] if value.startswith("~/") else Path(value)
        if not path.is_absolute():
            raise CheckError("Paseo returned a relative workspace path")
        # Resolve references for comparison only; never traverse these paths.
        return path.resolve()

    def discover(self):
        repositories = set()
        stack = [(self.root, 0)]
        try:
            while stack:
                directory, depth = stack.pop()
                if any(inside(directory, p) for p in self.protected_paths):
                    continue
                if time.monotonic() >= self.deadline:
                    raise CheckError("Discovery time budget exhausted")
                with os.scandir(directory) as entries:
                    children = []
                    has_git = False
                    for entry in entries:
                        self.entries += 1
                        if self.entries > self.max_entries:
                            raise CheckError("Discovery entry budget exhausted")
                        if entry.name == ".git" and not entry.is_symlink():
                            has_git = True
                        if entry.is_dir(follow_symlinks=False):
                            children.append(entry)
                if has_git:
                    repositories.add(directory)
                for entry in children:
                    if entry.name in SKIP:
                        continue
                    if entry.name.startswith(".") and entry.name not in HIDDEN_ROOTS:
                        continue
                    # A repository is one unit; find its additional worktrees below.
                    if has_git and entry.name != ".worktrees":
                        continue
                    if depth >= 8:
                        self.complete = False
                        warning = "Discovery depth limit reached; some non-Git subdirectories were not inventoried."
                        if warning not in self.warnings:
                            self.warnings.append(warning)
                        continue
                    stack.append((Path(entry.path), depth + 1))
            # Git owns the worktree registry, including worktrees outside .worktrees.
            for repo in sorted(repositories.copy()):
                try:
                    raw = self.git(repo, "worktree", "list", "--porcelain", "-z")
                    for field in raw.split(b"\0"):
                        if field.startswith(b"worktree "):
                            p = Path(os.fsdecode(field[9:]))
                            if inside(p, self.root) and not any(
                                    inside(p, protected) for protected in self.protected_paths):
                                repositories.add(local_directory(p, self.root))
                except CheckError:
                    self.complete = False
                    self.warnings.append(f"Worktree registry incomplete: {repo}")
        except (CheckError, OSError) as error:
            self.complete = False
            self.warnings.append(str(error) if isinstance(error, CheckError)
                                 else "A discovery directory could not be read")
        return sorted(repositories)

    def git(self, repo, *args):
        return self.command([
            "git", "--no-optional-locks", "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false", "-C", str(repo), *args,
        ])

    def git_state(self, repo):
        result = {"known": False, "dirty": None, "local_only_commits": None}
        try:
            result["dirty"] = bool(self.git(
                repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal"))
            refs = self.git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes/")
            if refs.strip():
                count = self.git(repo, "rev-list", "--count", "HEAD", "--branches", "--not", "--remotes")
                result["local_only_commits"] = int(count.strip())
            result["known"] = True
        except (CheckError, ValueError):
            pass
        return result

    def outputs(self, repo):
        found = []
        stack = [(repo, 0)]
        visited = 0
        while stack:
            directory, depth = stack.pop()
            if time.monotonic() >= self.deadline or visited >= 5000:
                return found, False
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        visited += 1
                        if visited > 5000:
                            return found, False
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        path = Path(entry.path)
                        if any(inside(path, p) for p in self.protected_paths):
                            continue
                        if entry.name in OUTPUTS:
                            found.append(path)
                        elif depth < 4 and entry.name not in SKIP and not entry.name.startswith("."):
                            # Other repositories are inventoried independently.
                            if not os.path.lexists(path/".git"):
                                stack.append((path, depth + 1))
            except OSError:
                return found, False
        return sorted(found), True

    def allocated_bytes(self, path):
        try:
            output = self.command(["du", "-s", "-B1", "-x", "--", str(path)], 15)
            return int(output.split(b"\t", 1)[0])
        except (CheckError, ValueError):
            return None

    def workspace(self, repo):
        git = self.git_state(repo)
        protected = []
        if any(overlaps(repo, p) for p in self.protected_paths):
            protected.append("historical_data_or_collector_overlap")
        if not self.activity_known:
            protected.append("activity_unknown")
        if any(overlaps(repo, p) for p in self.workspace_paths):
            protected.append("listed_paseo_workspace")
        if any(overlaps(repo, p) for p in self.active_paths):
            protected.append("running_or_idle_agent_reference")
        if any(inside(repo, p) for p in self.mde_roots):
            protected.append("mde_lifecycle_not_integrated")
        if not git["known"]:
            protected.append("git_state_unknown")
        if git["dirty"]:
            protected.append("dirty_or_untracked_work")
        if git["local_only_commits"] is None:
            protected.append("remote_tracking_coverage_unknown")
        elif git["local_only_commits"]:
            protected.append("commits_not_in_remote_tracking_refs")
        paths, outputs_complete = self.outputs(repo)
        artifacts = [{"path": str(p), "allocated_bytes": self.allocated_bytes(p),
                      "classification": ("protected_historical_data_overlap" if any(
                          overlaps(p, kept) for kept in self.protected_paths)
                          else "possible_build_output_not_verified_disposable")}
                     for p in paths]
        if not outputs_complete:
            protected.append("build_output_scan_incomplete")
        if any(a["allocated_bytes"] is None for a in artifacts):
            protected.append("size_check_incomplete")
        try:
            age = round(max(0, (time.time() - repo.stat().st_mtime)/86400), 1)
        except OSError:
            age = None
            protected.append("workspace_disappeared")
        return {"path": str(repo), "directory_metadata_age_days": age,
                "git": git, "artifacts": artifacts, "protected_reasons": protected,
                "disposition": "protected" if protected else "retirement_review_only",
                "deletion_permitted": False}

    def report(self):
        started = datetime.now(timezone.utc).isoformat()
        self.activity()
        # Sample explicitly configured shared caches before repository discovery
        # consumes the budget. Each du is independent: overlapping sizes are not additive.
        tracked_usage = []
        for path in self.usage_paths:
            try:
                if not os.path.lexists(path):
                    size, status = 0, "missing"
                else:
                    local_directory(path)
                    size = self.allocated_bytes(path)
                    status = "measured" if size is not None else "unavailable"
            except (CheckError, OSError):
                size, status = None, "unavailable"
            tracked_usage.append({"path": str(path), "allocated_bytes": size,
                                  "status": status, "method": "du_allocated_bytes",
                                  "observed_at": datetime.now(timezone.utc).isoformat(),
                                  "deletion_permitted": False})
        repositories = self.discover()
        records = [self.workspace(repo) for repo in repositories]
        if not self.complete:
            for record in records:
                record["protected_reasons"].append("discovery_incomplete")
                record["disposition"] = "protected"
        usage = shutil.disk_usage(self.root)
        checks_complete = self.complete and self.activity_known and all(
            entry["status"] != "unavailable" for entry in tracked_usage) and all(
            row["git"]["known"] and not any(reason in row["protected_reasons"] for reason in
                ("build_output_scan_incomplete", "size_check_incomplete", "workspace_disappeared"))
            for row in records
        )
        return {"schema": "node-cleanup-report-v1", "mode": "report-only",
                "report_id": str(uuid.uuid4()), "event": "inventory_not_cleanup",
                "started_at": started, "hostname": os.uname().nodename,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "root": str(self.root), "discovery_complete": self.complete,
                "checks_complete": checks_complete,
                "activity_known": self.activity_known, "workspaces": records,
                "tracked_usage": tracked_usage,
                "preserved_data": [{"path": str(p), "policy": "keep",
                                    "deletion_permitted": False} for p in self.protected_paths],
                "storage": {"total_bytes": usage.total, "used_bytes": usage.used,
                            "free_bytes": usage.free, "method": "shutil_disk_usage",
                            "advisory_free_bytes": 200*1024**3,
                            "below_advisory": usage.free < 200*1024**3},
                "warnings": self.warnings + [
                    "Sizes are du allocated-byte estimates, not guaranteed reclaimable space; do not sum overlapping paths.",
                    "Btrfs shared extents and retained snapshots are not accounted for; quota/exclusive accounting was not changed.",
                    "Directory mtime is not last-use time. Local remote-tracking refs are not proof that every commit is pushed; no fetch was run.",
                    "No process/open-file census or Maple task API integration: even review-only rows are not deletion approvals.",
                    "Unregistered/non-Git workspaces, unconfigured external targets/caches, and container volumes are outside this report.",
                    "An inventory event does not indicate cleanup occurred. Measurements are not an atomic filesystem snapshot.",
                ]}


def human(report):
    if report.get("schema") == EXECUTABLE_SCHEMA:
        return executables_human(report)
    if report.get("schema") == INCREMENTAL_SCHEMA:
        return incremental_human(report)
    gib = 1024**3
    lines = [f"Node cleanup: REPORT ONLY — {report['generated_at']}",
             f"Root: {report['root']}",
             f"Free: {report['storage']['free_bytes']/gib:.1f} GiB (advisory: 200 GiB)", ""]
    for item in report.get("tracked_usage", []):
        size = item["allocated_bytes"]
        label = f"{size/gib:.2f} GiB" if size is not None else "size unknown"
        lines.append(f"Tracked usage ({item['status']}): {label}  {item['path']}")
    for item in report.get("preserved_data", []):
        lines.append(f"Keep historical data/collector: {item['path']}")
    if report.get("history", {}).get("saved"):
        lines.append("History saved: " + report["history"]["path"])
    for row in report["workspaces"]:
        lines.append(f"{row['disposition']}: {row['path']}")
        if row["protected_reasons"]:
            lines.append("  Reasons: " + ", ".join(row["protected_reasons"]))
        for artifact in row["artifacts"]:
            size = artifact["allocated_bytes"]
            label = f"{size/gib:.2f} GiB" if size is not None else "size unknown"
            lines.append(f"  Build-output estimate: {label}  {artifact['path']}")
    lines += ["", *["Warning: " + w for w in report["warnings"]]]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path,
                        default=Path.home()/".config/node-cleanup/config.json")
    parser.add_argument("--root", type=Path, help="Explicit inventory root; overrides config")
    parser.add_argument("--dry-run", action="store_true", help="Report only (also the default)")
    parser.add_argument("--scope", choices=("workspaces", "agent-incremental", "agent-executables"),
                        default="workspaces", help="Workspace inventory, incremental cleanup, or executable preview")
    parser.add_argument("--json", action="store_true", help="Machine-readable report")
    parser.add_argument("--process-snapshot", type=Path,
                        help="Root-owned process census, at most ten minutes old; executable preview only")
    history_options = parser.add_mutually_exclusive_group()
    history_options.add_argument("--save-history", dest="save_history", action="store_true",
                                 help="Save a private dated JSON report, even when checks are incomplete")
    history_options.add_argument("--no-history", dest="save_history", action="store_false",
                                 help="Do not write history (overrides node config)")
    parser.set_defaults(save_history=None)
    parser.add_argument("--history-dir", type=Path, help="Override the private history directory")
    parser.add_argument("--apply", action="store_true", help="Apply an explicitly selected saved incremental preview")
    parser.add_argument("--plan", type=Path, help="Private saved preview JSON to apply; no new candidates are added")
    args = parser.parse_args(argv)
    if args.apply and args.scope == "agent-executables":
        parser.error("Executable scope is preview-only; deletion is not implemented")
    if args.process_snapshot and (args.scope != "agent-executables" or args.apply):
        parser.error("--process-snapshot is only accepted for executable previews")
    if args.apply and args.scope == "workspaces":
        parser.error("Workspace inventory remains report-only; use --scope agent-incremental --apply --plan FILE")
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run cannot be combined")
    if bool(args.plan) != bool(args.apply):
        parser.error("--apply requires --plan, and --plan is only accepted with --apply")
    config = {}
    try:
        if args.config.is_file():
            config = json.loads(args.config.read_text())
            if not isinstance(config, dict):
                raise CheckError("Configuration must be a JSON object")
        value = args.root or config.get("root")
        if not value:
            raise CheckError("Provide --root or a node-local config with an explicit root")
        root = local_directory(value)
        if root == Path(root.anchor) or root == Path.home() or root in Path.home().parents:
            raise CheckError("Refusing filesystem-root or home-wide inventory")
        paseo = Path(config["paseo"]).expanduser() if config.get("paseo") else None
        mde_roots = [local_directory(p, root) for p in config.get("mde_roots", [])]
        seconds = config.get("max_seconds", 120)
        if not isinstance(seconds, int) or not 1 <= seconds <= 600:
            raise CheckError("max_seconds must be an integer between 1 and 600")
        history = history_directory(args.history_dir or config.get("history_dir"))
        enabled = config.get("save_history", False) if args.save_history is None else args.save_history
        if not isinstance(enabled, bool):
            raise CheckError("save_history must be a boolean")
        usage_values = config.get("usage_paths", [])
        if not isinstance(usage_values, list) or len(usage_values) > 32 or any(
                not isinstance(p, str) or not Path(p).expanduser().is_absolute() for p in usage_values):
            raise CheckError("usage_paths must be a list of at most 32 absolute directory paths")
        usage_paths = [Path(p).expanduser().absolute() for p in usage_values]
        if args.scope == "agent-executables":
            report = preview_executables(history, seconds, args.process_snapshot)
        elif args.scope == "agent-incremental":
            if args.apply:
                if not enabled:
                    raise CheckError("Apply requires saved history; use --save-history")
                plan = load_incremental_plan(args.plan.expanduser().absolute(), history)
                report = apply_incremental(plan, history, seconds)
            else:
                report = preview_incremental(history, seconds)
        else:
            report = Inventory(root, paseo, mde_roots, seconds, usage_paths=usage_paths,
                               protected_paths=preserved_paths(history)).report()
        report["collector_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        report["history"] = {"enabled": enabled, "saved": False}
        if enabled:
            try:
                save_history(report, history)
            except (CheckError, OSError) as error:
                report["history"] = {"enabled": True, "saved": False}
                report["warnings"].append(f"History was not saved: {error}")
                report["checks_complete"] = False
    except (CheckError, OSError, ValueError, TypeError) as error:
        parser.exit(1, f"node-cleanup: {error}\n")
    print(json.dumps(report, indent=2) if args.json else human(report))
    return 0 if report["checks_complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
