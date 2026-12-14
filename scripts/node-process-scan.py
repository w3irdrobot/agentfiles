#!/usr/bin/python3
"""Read-only root process census for node-cleanup executable previews.

Self-contained, standard-library only. Prints JSON to stdout; never writes files,
attaches to processes, reads memory/arguments/environments, or changes policy.
"""

import argparse
import json
import os
from pathlib import Path
import sys
import time


SCHEMA = "node-cleanup-process-references-v1"
SCAN_SECONDS = 60


def scan_processes(proc_root, deadline):
    references = set()
    inspected = 0
    for process in proc_root.glob("[0-9]*"):
        if time.monotonic() >= deadline:
            raise RuntimeError("Process census exceeded its time budget")
        try:
            # All UIDs are checked: an administrator may be running a binary
            # owned by the build user. Record inode identities, never paths.
            for line in (process/"maps").read_text().splitlines():
                fields = line.split(None, 5)
                major, minor = fields[3].split(":")
                inode = int(fields[4])
                if inode:
                    device = os.makedev(int(major, 16), int(minor, 16))
                    references.add((device, inode))
            links = [process/"exe", *(process/"fd").iterdir()]
            for link in links:
                try:
                    info = link.stat()
                    references.add((info.st_dev, info.st_ino))
                except FileNotFoundError:
                    continue
            inspected += 1
        except FileNotFoundError:
            # Processes exiting and descriptors closing are normal.
            continue
        except (OSError, ValueError, IndexError) as error:
            raise RuntimeError(f"Could not inspect process {process.name}") from error
    return references, inspected


def make_report(target_uid, proc_root=Path("/proc")):
    started = time.monotonic()
    report = {
        "schema": SCHEMA,
        "hostname": os.uname().nodename,
        "boot_id": (proc_root/"sys/kernel/random/boot_id").read_text().strip(),
        "target_uid": target_uid,
        "scope": "all-processes",
        "scanner_euid": os.geteuid(),
        "started_monotonic": started,
        "checks_complete": False,
        "references": [],
        "inspected_processes": 0,
        "blocked_reasons": [],
    }
    try:
        references, inspected = scan_processes(proc_root, started + SCAN_SECONDS)
        report["references"] = [list(item) for item in sorted(references)]
        report["inspected_processes"] = inspected
        report["checks_complete"] = True
    except RuntimeError as error:
        report["blocked_reasons"].append(str(error))
    report["finished_monotonic"] = time.monotonic()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uid", required=True, type=int,
                        help="Build user's numeric UID; binds the report to that user's preview")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error("Run this read-only scanner as root")
    if args.uid <= 0:
        parser.error("--uid must name a non-root build user")
    try:
        report = make_report(args.uid)
    except OSError:
        parser.exit(1, "Could not read local boot identity; no usable report produced\n")
    print(json.dumps(report, indent=2))
    return 0 if report["checks_complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
