"""Root-scanner logic and the unprivileged preview's evidence boundary."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scanner = load_module("process_scanner", SCRIPTS/"node-process-scan.py")
cleanup = load_module("snapshot_consumer", SCRIPTS/"node-cleanup.py")


class ProcessScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="node-process-scan-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.proc = self.root/"proc"
        self.proc.mkdir()
        (self.proc/str(os.getpid())).symlink_to(Path("/proc")/str(os.getpid()))

    def test_real_open_file_reference_is_reported_without_its_path(self):
        path = self.root/"private-file"
        path.write_text("not scanner output")
        with path.open():
            references, inspected = scanner.scan_processes(self.proc, time.monotonic()+30)
        info = path.stat()
        self.assertIn((info.st_dev, info.st_ino), references)
        self.assertEqual(inspected, 1)
        self.assertNotIn(str(path), json.dumps(sorted(references)))

    def test_permission_error_is_not_a_successful_census(self):
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertRaises(RuntimeError):
                scanner.scan_processes(self.proc, time.monotonic()+30)

    def test_expired_deadline_refuses_scan(self):
        with self.assertRaises(RuntimeError):
            scanner.scan_processes(self.proc, time.monotonic()-1)

    def test_root_report_format_feeds_real_consumer(self):
        boot = self.proc/"sys/kernel/random"
        boot.mkdir(parents=True)
        (boot/"boot_id").write_text(Path("/proc/sys/kernel/random/boot_id").read_text())
        # Ownership/privilege are mocked only at the unit-test boundary. No
        # unprivileged test can establish that the real root invocation works.
        with patch.object(scanner.os, "geteuid", return_value=0):
            report = scanner.make_report(os.getuid(), self.proc)
        self.assertTrue(report["checks_complete"], report["blocked_reasons"])
        path = self.root/"report.json"
        path.write_text(json.dumps(report))
        info = path.stat()
        trusted = SimpleNamespace(st_mode=info.st_mode, st_uid=0)
        with patch.object(cleanup.os, "fstat", return_value=trusted):
            references, evidence = cleanup.load_process_snapshot(path)
        self.assertTrue(references)
        self.assertEqual(evidence["inspected_processes"], 1)

    @unittest.skipIf(os.geteuid() == 0, "this check requires an unprivileged caller")
    def test_script_refuses_unprivileged_execution(self):
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(SCRIPTS/"node-process-scan.py"),
             "--uid", str(os.getuid())],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")


class ProcessSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="node-snapshot-test-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"report.json"
        now = time.monotonic()
        self.report = {
            "schema": cleanup.PROCESS_SNAPSHOT_SCHEMA,
            "checks_complete": True, "scanner_euid": 0, "scope": "all-processes",
            "target_uid": os.getuid(), "hostname": os.uname().nodename,
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "started_monotonic": now-2, "finished_monotonic": now-1,
            "references": [[1, 2]], "inspected_processes": 1,
        }

    def load(self):
        self.path.write_text(json.dumps(self.report))
        self.path.chmod(0o640)
        info = self.path.stat()
        trusted = SimpleNamespace(st_mode=info.st_mode, st_uid=0)
        with patch.object(cleanup.os, "fstat", return_value=trusted):
            return cleanup.load_process_snapshot(self.path)

    def test_valid_snapshot_returns_inode_set(self):
        references, evidence = self.load()
        self.assertEqual(references, {(1, 2)})
        self.assertEqual(evidence["path"], str(self.path))

    def test_stale_report_is_rejected(self):
        self.report["started_monotonic"] -= cleanup.PROCESS_SNAPSHOT_MAX_AGE
        with self.assertRaises(cleanup.CheckError):
            self.load()

    def test_incomplete_report_is_rejected(self):
        self.report["checks_complete"] = False
        with self.assertRaises(cleanup.CheckError):
            self.load()

    def test_report_from_another_boot_is_rejected(self):
        self.report["boot_id"] = "another-boot"
        with self.assertRaises(cleanup.CheckError):
            self.load()

    def test_report_for_another_user_is_rejected(self):
        self.report["target_uid"] += 1
        with self.assertRaises(cleanup.CheckError):
            self.load()

    def test_forged_unprivileged_report_is_rejected(self):
        self.path.write_text(json.dumps(self.report))
        untrusted = SimpleNamespace(st_mode=self.path.stat().st_mode, st_uid=1000)
        with patch.object(cleanup.os, "fstat", return_value=untrusted):
            with self.assertRaises(cleanup.CheckError):
                cleanup.load_process_snapshot(self.path)

    def test_group_writable_report_is_rejected(self):
        self.path.write_text(json.dumps(self.report))
        self.path.chmod(0o660)
        trusted = SimpleNamespace(st_mode=self.path.stat().st_mode, st_uid=0)
        with patch.object(cleanup.os, "fstat", return_value=trusted):
            with self.assertRaises(cleanup.CheckError):
                cleanup.load_process_snapshot(self.path)

    def test_symlink_report_is_rejected(self):
        self.path.write_text(json.dumps(self.report))
        alias = self.path.parent/"alias"
        alias.symlink_to(self.path)
        with self.assertRaises(cleanup.CheckError):
            cleanup.load_process_snapshot(alias)

    def test_cli_rejects_snapshot_for_incremental_apply(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS/"node-cleanup.py"), "--scope", "agent-incremental",
             "--apply", "--plan", str(self.path), "--process-snapshot", str(self.path)],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("only accepted for executable previews", result.stderr)


if __name__ == "__main__":
    unittest.main()
