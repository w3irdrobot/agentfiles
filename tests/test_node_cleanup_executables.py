"""Executable previews retain real running, mapped and open files."""

import importlib.util
import json
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1]/"scripts/node-cleanup.py"
spec = importlib.util.spec_from_file_location("executable_cleanup", SCRIPT)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class ExecutablePreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="executable-preview-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.cache = self.home/".cache/cargo-build/maple-agent"
        self.deps = self.cache/"host/rust-1.98.0/debug/deps"
        self.deps.mkdir(parents=True)
        (self.deps.parent/".cargo-build-lock").touch()
        self.history = self.home/".local/state/node-cleanup/history"
        self.home_patch = patch.object(Path, "home", return_value=self.home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        activity = patch.object(cleanup, "active_builds", return_value=[])
        activity.start()
        self.addCleanup(activity.stop)
        self.proc = self.home/"proc"
        self.proc.mkdir()
        (self.proc/str(os.getpid())).symlink_to(Path("/proc")/str(os.getpid()))
        scan = cleanup.referenced_inodes
        self.scan = scan
        process_scan = patch.object(
            cleanup, "referenced_inodes",
            side_effect=lambda deadline: scan(deadline, proc_root=self.proc))
        process_scan.start()
        self.addCleanup(process_scan.stop)

    def executable(self, name="probe-0123456789abcdef", source="/bin/sleep"):
        path = self.deps/name
        shutil.copyfile(source, path)
        path.chmod(0o755)
        old = time.time_ns() - 10 * cleanup.DAY_NS
        os.utime(path, ns=(old, old))
        return path

    def preview(self):
        return cleanup.preview_executables(self.history, 30)

    def test_selects_old_elf_without_modifying_or_deleting_it(self):
        path = self.executable()
        before = path.stat()
        report = self.preview()
        self.assertTrue(report["checks_complete"], report["blocked_reasons"])
        self.assertEqual([r["path"] for r in report["candidates"]], [str(path)])
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(path.read_bytes(), Path("/bin/sleep").read_bytes())
        self.assertFalse(report["deletion_permitted"])
        self.assertFalse(self.history.exists())

    def test_recent_executable_is_retained(self):
        path = self.executable()
        os.utime(path, None)
        report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "modified_within_7_days")

    def test_libraries_scripts_symlinks_and_unhashed_files_are_retained(self):
        self.executable("libprobe-0123456789abcdef.so")
        self.executable("probe")
        script = self.executable("script-0123456789abcdef")
        script.write_text("#!/bin/sh\nexit 0\n")
        old = time.time_ns() - 10 * cleanup.DAY_NS
        os.utime(script, ns=(old, old))
        (self.deps/"link-0123456789abcdef").symlink_to("/bin/sleep")
        report = self.preview()
        self.assertTrue(report["checks_complete"], report["blocked_reasons"])
        self.assertFalse(report["candidates"])

    def test_open_descriptor_is_retained(self):
        path = self.executable()
        with path.open("rb"):
            report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "running_mapped_or_open")

    def test_mapped_file_is_retained_after_descriptor_closes(self):
        path = self.executable()
        with path.open("rb") as stream:
            mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        with mapping:
            report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "running_mapped_or_open")

    def test_running_executable_is_retained(self):
        # Copy /bin/sh rather than /bin/sleep: uutils-coreutils (used on newer
        # Ubuntu runners) inspects /proc/self/exe's basename and rejects the
        # hashed filename even when argv[0] is "sleep".
        path = self.executable(source="/bin/sh")
        process = subprocess.Popen(
            ["sh", "-c", "read _"],
            executable=str(path),
            stdin=subprocess.PIPE,
        )
        try:
            proc_entry = Path("/proc") / str(process.pid)
            target = path.resolve()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    if (proc_entry / "exe").resolve() == target and (proc_entry / "maps").read_text():
                        break
                except OSError:
                    pass
                time.sleep(0.01)
            self.assertIsNone(process.poll(), "copied shell exited before preview")
            (self.proc/str(process.pid)).symlink_to(proc_entry)
            report = self.preview()
            self.assertTrue(report["checks_complete"], report["blocked_reasons"])
            self.assertFalse(report["candidates"])
            self.assertEqual(report["kept"][0]["reason"], "running_mapped_or_open")
        finally:
            if process.stdin is not None:
                process.stdin.close()
            process.terminate()
            process.wait(timeout=5)

    def test_hardlinks_are_counted_once(self):
        first = self.executable()
        second = self.deps/"other-0123456789abcdef"
        os.link(first, second)
        report = self.preview()
        self.assertEqual(len(report["candidates"]), 2)
        self.assertEqual(report["estimated_allocated_bytes"], first.stat().st_blocks * 512)

    def test_unavailable_process_scan_blocks_preview(self):
        self.executable()
        with patch.object(cleanup, "referenced_inodes", side_effect=cleanup.CheckError("denied")):
            report = self.preview()
        self.assertFalse(report["checks_complete"])
        self.assertFalse(report["candidates"])

    def test_snapshot_references_retain_files_without_unprivileged_census(self):
        path = self.executable()
        info = path.stat()
        snapshot = ({(info.st_dev, info.st_ino)}, {"path": "/root-owned/report.json"})
        with patch.object(cleanup, "load_process_snapshot", return_value=snapshot), \
                patch.object(cleanup, "referenced_inodes", side_effect=AssertionError("unexpected scan")):
            report = cleanup.preview_executables(self.history, 30, Path("/root-owned/report.json"))
        self.assertTrue(report["checks_complete"], report["blocked_reasons"])
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "running_mapped_or_open")
        self.assertEqual(report["process_snapshot"], snapshot[1])

    def test_permission_denied_in_maps_fails_closed(self):
        with patch.object(Path, "read_text", side_effect=PermissionError("maps denied")):
            with self.assertRaises(cleanup.CheckError):
                self.scan(time.monotonic() + 30, proc_root=self.proc)

    def test_active_build_blocks_preview(self):
        self.executable()
        with patch.object(cleanup, "active_builds",
                          return_value=[{"pid": 42, "command": "cargo"}]):
            report = self.preview()
        self.assertFalse(report["checks_complete"])
        self.assertFalse(report["candidates"])

    def test_expired_budget_cannot_complete_preview(self):
        self.executable()
        report = cleanup.preview_executables(self.history, 0)
        self.assertFalse(report["checks_complete"])

    def test_busy_cargo_lock_blocks_preview(self):
        self.executable()
        with cleanup.cargo_cache_locks([self.deps]):
            report = self.preview()
        self.assertFalse(report["checks_complete"])
        self.assertFalse(report["candidates"])

    def test_incremental_apply_rejects_executable_report(self):
        self.executable()
        report = self.preview()
        path = cleanup.save_history(report, self.history)
        with self.assertRaises(cleanup.CheckError):
            cleanup.load_incremental_plan(path, self.history)

    def test_cli_saves_preview_and_rejects_apply(self):
        self.executable()
        projects = self.home/"projects"
        projects.mkdir()
        config = self.home/"config.json"
        config.write_text(json.dumps({"root": str(projects), "save_history": True}))
        command = [sys.executable, str(SCRIPT), "--scope", "agent-executables",
                   "--config", str(config), "--json"]
        env = dict(os.environ, HOME=str(self.home),
                   XDG_STATE_HOME=str(self.home/".local/state"))
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
        report = json.loads(result.stdout)
        # A machine with non-dumpable same-user services correctly returns an
        # incomplete preview. The CLI must still save it, and never allow apply.
        self.assertEqual(result.returncode, 0 if report["checks_complete"] else 1)
        saved = Path(report["history"]["path"])
        self.assertEqual(json.loads(saved.read_text()), report)
        refused = subprocess.run([*command, "--apply", "--plan", str(saved)],
                                 env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("preview-only", refused.stderr)


if __name__ == "__main__":
    unittest.main()
