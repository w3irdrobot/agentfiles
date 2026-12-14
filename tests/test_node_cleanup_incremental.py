"""Incremental-only cleanup: real filesystem operations in disposable caches."""

import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1]/"scripts/node-cleanup.py"
spec = importlib.util.spec_from_file_location("incremental_cleanup", SCRIPT)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)
OLD_NS = 10 * cleanup.DAY_NS


def age_tree(path):
    timestamp = time.time_ns() - OLD_NS
    paths = sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    for entry in [*paths, path]:
        os.utime(entry, ns=(timestamp, timestamp), follow_symlinks=False)


class IncrementalCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="node-cleanup-test-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.cache = self.home/".cache/cargo-build/maple-agent"
        self.root = self.cache/"host/rust-1.98.0/debug/incremental"
        self.root.mkdir(parents=True)
        (self.root.parent/".cargo-build-lock").touch()
        self.history = self.home/".local/state/node-cleanup/history"
        home_patch = patch.object(Path, "home", return_value=self.home)
        activity_patch = patch.object(cleanup, "active_builds", return_value=[])
        home_patch.start()
        activity_patch.start()
        self.addCleanup(home_patch.stop)
        self.addCleanup(activity_patch.stop)

    def namespace(self, name="crate_old-abc", old=True):
        path = self.root/name
        (path/"session").mkdir(parents=True)
        (path/"session/object.o").write_bytes(b"x" * 8192)
        if old:
            age_tree(path)
        return path

    def preview(self):
        return cleanup.preview_incremental(self.history, 30)

    def test_old_namespaces_selected_and_recent_ones_kept(self):
        old = self.namespace()
        recent = self.namespace("crate_recent-def", old=False)
        report = self.preview()
        self.assertTrue(report["checks_complete"])
        self.assertEqual([r["path"] for r in report["candidates"]], [str(old)])
        self.assertEqual(report["kept"][0]["path"], str(recent))
        self.assertTrue(old.is_dir())
        self.assertFalse(self.history.exists())

    def test_recent_nested_file_protects_an_old_namespace_directory(self):
        path = self.namespace()
        (path/"session/object.o").write_bytes(b"fresh")
        report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "modified_within_7_days")

    def test_symlink_content_is_kept_without_following_it(self):
        path = self.namespace()
        outside = self.home/"source.txt"
        outside.write_text("source remains")
        (path/"session/link").symlink_to(outside)
        age_tree(path)
        report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertIn("Symlink", report["kept"][0]["reason"])
        self.assertEqual(outside.read_text(), "source remains")

    def test_unknown_entries_are_not_candidates(self):
        path = self.root/"source"
        path.mkdir()
        report = self.preview()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["kept"][0]["reason"], "unrecognized_namespace")

    def test_active_compiler_blocks_preview(self):
        self.namespace()
        with patch.object(cleanup, "active_builds", return_value=[{"pid": 123, "command": "rustc"}]):
            report = self.preview()
        self.assertFalse(report["checks_complete"])
        self.assertFalse(report["candidates"])
        self.assertIn("Build processes", report["blocked_reasons"][0])

    def test_busy_cargo_lock_blocks_preview(self):
        self.namespace()
        with (self.root.parent/".cargo-build-lock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            report = self.preview()
        self.assertFalse(report["checks_complete"])
        self.assertFalse(report["candidates"])

    def test_history_overlap_blocks_scope(self):
        self.namespace()
        report = cleanup.preview_incremental(self.root/"history", 30)
        self.assertFalse(report["checks_complete"])
        self.assertIn("preserved", report["blocked_reasons"][0])

    def test_expired_budget_cannot_produce_an_applicable_plan(self):
        self.namespace()
        report = cleanup.preview_incremental(self.history, 0)
        self.assertFalse(report["checks_complete"])

    def test_apply_removes_only_reviewed_old_namespaces_and_logs_each_removal(self):
        old = self.namespace()
        recent = self.namespace("crate_recent-def", old=False)
        dependencies = self.root.parent/"deps"
        dependencies.mkdir()
        sentinel = dependencies/"library.rlib"
        sentinel.write_bytes(b"keep dependencies")
        metrics = self.home/".cache/build-metrics/cargo"
        metrics.mkdir(parents=True)
        (metrics/"old.jsonl").write_text('{"event":"start"}\n')
        plan = self.preview()
        new_old = self.namespace("crate_added-xyz")
        path = cleanup.save_history(plan, self.history)
        loaded = cleanup.load_incremental_plan(path, self.history)
        result = cleanup.apply_incremental(loaded, self.history, 30)
        final = cleanup.save_history(result, self.history)
        self.assertEqual(result["outcome"], "completed")
        self.assertEqual(result["removed"], [str(old)])
        self.assertFalse(old.exists())
        self.assertTrue(recent.is_dir())
        self.assertTrue(new_old.is_dir())
        self.assertEqual(sentinel.read_bytes(), b"keep dependencies")
        self.assertEqual((metrics/"old.jsonl").read_text(), '{"event":"start"}\n')
        events = [json.loads(line) for line in Path(result["journal_path"]).read_text().splitlines()]
        self.assertEqual([r["event"] for r in events],
                         ["item_started", "item_removed", "incremental_cleanup_finished"])
        self.assertEqual(json.loads(final.read_text())["outcome"], "completed")
        self.assertIn("free_space_delta_bytes", result)

    def test_changed_candidate_is_skipped_not_deleted(self):
        path = self.namespace()
        plan = self.preview()
        (path/"session/object.o").write_bytes(b"new compilation")
        result = cleanup.apply_incremental(plan, self.history, 30)
        self.assertTrue(path.is_dir())
        self.assertFalse(result["checks_complete"])
        self.assertEqual(result["skipped"][0]["reason"], "changed_since_preview")

    def test_hardlinks_are_not_double_counted_or_mistaken_for_modifications(self):
        first = self.namespace("crate_one-abc")
        second = self.namespace("crate_two-def")
        (second/"session/object.o").unlink()
        os.link(first/"session/object.o", second/"session/object.o")
        age_tree(second)
        plan = self.preview()
        per_path = sum(r["allocated_bytes"] for r in plan["candidates"])
        self.assertLess(plan["estimated_allocated_bytes"], per_path)
        result = cleanup.apply_incremental(plan, self.history, 30)
        self.assertEqual(len(result["removed"]), 2)
        self.assertFalse(result["skipped"])

    def test_history_failure_prevents_first_delete(self):
        path = self.namespace()
        plan = self.preview()
        with patch.object(cleanup, "save_history", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                cleanup.apply_incremental(plan, self.history, 30)
        self.assertTrue(path.is_dir())

    def test_partial_failure_is_not_reported_as_success(self):
        first = self.namespace("crate_one-abc")
        second = self.namespace("crate_two-def")
        plan = self.preview()
        remove = cleanup.shutil.rmtree

        def fail_second(path):
            if path == second:
                raise OSError("fixture removal failure")
            remove(path)

        with patch.object(cleanup.shutil, "rmtree", side_effect=fail_second):
            result = cleanup.apply_incremental(plan, self.history, 30)
        self.assertEqual(result["outcome"], "incomplete")
        self.assertEqual(result["removed"], [str(first)])
        self.assertFalse(result["checks_complete"])
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())

    def test_signal_leaves_a_durable_start_and_incomplete_result(self):
        path = self.namespace()
        plan = self.preview()
        with patch.object(cleanup.shutil, "rmtree",
                          side_effect=lambda path: os.kill(os.getpid(), signal.SIGTERM)):
            result = cleanup.apply_incremental(plan, self.history, 30)
        self.assertEqual(result["outcome"], "incomplete")
        self.assertTrue(Path(result["start_report"]).is_file())
        self.assertTrue(path.is_dir())
        self.assertIn("signal", result["blocked_reasons"][0])

    def test_plan_cannot_select_source_outside_incremental(self):
        self.namespace()
        outside = self.home/"workspace"
        outside.mkdir()
        plan = self.preview()
        plan["candidates"][0]["path"] = str(outside)
        with self.assertRaises(cleanup.CheckError):
            cleanup.apply_incremental(plan, self.history, 30)
        self.assertTrue(outside.is_dir())
        self.assertFalse(self.history.exists())

    def test_preview_from_another_node_is_rejected(self):
        self.namespace()
        plan = self.preview()
        plan["hostname"] = "another-node"
        path = cleanup.save_history(plan, self.history)
        with self.assertRaises(cleanup.CheckError):
            cleanup.load_incremental_plan(path, self.history)

    def cli(self, *arguments):
        projects = self.home/"projects"
        projects.mkdir(exist_ok=True)
        config = self.home/"config.json"
        config.write_text(json.dumps({"root": str(projects), "save_history": True,
                                      "max_seconds": 30}))
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--config", str(config),
             "--scope", "agent-incremental", "--json", *arguments],
            env=dict(os.environ, HOME=str(self.home),
                     XDG_STATE_HOME=str(self.home/".local/state")),
            capture_output=True, text=True,
            timeout=30,
        )

    def test_cli_preview_and_explicit_apply_use_the_saved_real_report(self):
        path = self.namespace()
        preview = self.cli("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr or preview.stdout)
        report = json.loads(preview.stdout)
        self.assertEqual(report["candidates"][0]["path"], str(path))
        self.assertTrue(path.is_dir())
        applied = self.cli("--apply", "--plan", report["history"]["path"])
        self.assertEqual(applied.returncode, 0, applied.stderr)
        result = json.loads(applied.stdout)
        self.assertEqual(result["removed"], [str(path)])
        self.assertFalse(path.exists())
        saved = json.loads(Path(result["history"]["path"]).read_text())
        self.assertEqual(saved, result)

    def test_cli_apply_without_a_plan_is_refused(self):
        path = self.namespace()
        result = self.cli("--apply")
        self.assertEqual(result.returncode, 2)
        self.assertTrue(path.is_dir())
        self.assertFalse(self.history.exists())

    def test_cli_apply_cannot_disable_history(self):
        path = self.namespace()
        preview = json.loads(self.cli("--dry-run").stdout)
        result = self.cli("--apply", "--plan", preview["history"]["path"], "--no-history")
        self.assertEqual(result.returncode, 1)
        self.assertIn("requires saved history", result.stderr)
        self.assertTrue(path.is_dir())


CARGO = os.environ.get("NODE_CLEANUP_TEST_CARGO")
OUTPUT_PARENT = os.environ.get("NODE_CLEANUP_TEST_BUILD_ROOT")


@unittest.skipUnless(CARGO and OUTPUT_PARENT, "requires a pinned Cargo and explicit build-output disk")
class CargoLockIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.source_temp = tempfile.TemporaryDirectory(prefix="node-cleanup-cargo-source-")
        self.output_temp = tempfile.TemporaryDirectory(
            prefix="node-cleanup-cargo-output-", dir=OUTPUT_PARENT)
        self.addCleanup(self.source_temp.cleanup)
        self.addCleanup(self.output_temp.cleanup)
        self.source = Path(self.source_temp.name)
        self.output = Path(self.output_temp.name)
        self.cache = self.output/"maple-agent"
        self.build = self.cache/"host/rust-1.98.0"
        self.incremental = self.build/"debug/incremental"
        self.history = self.source/"history"
        (self.source/"src").mkdir()
        (self.source/"Cargo.toml").write_text(
            '[package]\nname="cleanup-probe"\nversion="0.0.0"\nedition="2024"\n')
        (self.source/"src/main.rs").write_text('fn main() { println!("fixture"); }\n')
        (self.source/"build.rs").write_text('''
fn main() {
    println!("cargo:rerun-if-env-changed=NODE_CLEANUP_PROBE_WAIT");
    if std::env::var("NODE_CLEANUP_PROBE_WAIT").as_deref() == Ok("1") {
        let ready = std::env::var("NODE_CLEANUP_PROBE_READY").unwrap();
        let release = std::env::var("NODE_CLEANUP_PROBE_RELEASE").unwrap();
        std::fs::write(ready, "ready").unwrap();
        while !std::path::Path::new(&release).exists() {
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
    }
}
''')
        self.env = dict(os.environ, CARGO_BUILD_BUILD_DIR=str(self.build),
                        CARGO_TARGET_DIR=str(self.output/"target"), CARGO_INCREMENTAL="1",
                        CARGO_METRICS_DISABLE="1", NODE_CLEANUP_PROBE_WAIT="0")
        self.env.pop("RUSTC_WRAPPER", None)
        self.env.pop("RUSTC_WORKSPACE_WRAPPER", None)
        subprocess.run([CARGO, "build", "--offline"], cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)

    def start(self, env=None):
        process = subprocess.Popen([CARGO, "build", "--offline", "-v"],
                                   cwd=self.source, env=env or self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)

        def stop():
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            process.stdout.close()
            process.stderr.close()

        self.addCleanup(stop)
        return process

    def test_real_cargo_lock_blocks_cleanup(self):
        ready = self.source/"ready"
        release = self.source/"release"
        env = dict(self.env, NODE_CLEANUP_PROBE_WAIT="1",
                   NODE_CLEANUP_PROBE_READY=str(ready), NODE_CLEANUP_PROBE_RELEASE=str(release))
        process = self.start(env)
        deadline = time.monotonic() + 15
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(ready.exists())
        with self.assertRaises(cleanup.CheckError):
            with cleanup.cargo_cache_locks([self.incremental]):
                self.fail("Acquired a lock held by real Cargo")
        release.touch()
        process.communicate(timeout=30)
        self.assertEqual(process.returncode, 0)

    def test_cleanup_lock_blocks_real_cargo_until_released(self):
        with cleanup.cargo_cache_locks([self.incremental]):
            process = self.start()
            output = b""
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                deadline = time.monotonic() + 15
                while b"Blocking" not in output and time.monotonic() < deadline:
                    for key, _ in selector.select(timeout=0.2):
                        output += os.read(key.fd, 4096)
            self.assertIn(b"Blocking", output)
            self.assertIsNone(process.poll())
        process.communicate(timeout=30)
        self.assertEqual(process.returncode, 0)

    def test_real_cargo_output_can_be_pruned_and_built_again(self):
        namespaces = list(self.incremental.iterdir())
        self.assertTrue(namespaces)
        dependencies = self.build/"debug/deps"
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in dependencies.iterdir() if p.is_file()}
        for path in namespaces:
            age_tree(path)
        with patch.object(cleanup, "agent_cache_root", return_value=self.cache):
            plan = cleanup.preview_incremental(self.history, 60)
            self.assertTrue(plan["checks_complete"], plan["blocked_reasons"])
            path = cleanup.save_history(plan, self.history)
            loaded = cleanup.load_incremental_plan(path, self.history)
            result = cleanup.apply_incremental(loaded, self.history, 60)
        self.assertEqual(result["outcome"], "completed")
        self.assertTrue(result["removed"])
        after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in dependencies.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        (self.source/"src/main.rs").write_text('fn main() { println!("rebuilt"); }\n')
        subprocess.run([CARGO, "build", "--offline"], cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        self.assertTrue(list(self.incremental.iterdir()))

    def test_executable_preview_accepts_real_output_and_cargo_tests_and_rebuilds(self):
        command = [CARGO, "test", "--offline", "--no-run"]
        subprocess.run(command, cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        deps = self.build/"debug/deps"
        executables = [p for p in deps.iterdir()
                       if p.suffix == "" and p.is_file() and p.stat().st_mode & 0o111]
        self.assertTrue(executables)
        old = time.time_ns() - 10 * cleanup.DAY_NS
        for path in executables:
            os.utime(path, ns=(old, old))
        libraries = {p: p.read_bytes() for p in deps.iterdir() if p.suffix == ".rmeta"}
        proc = self.source/"proc"
        proc.mkdir()
        (proc/str(os.getpid())).symlink_to(Path("/proc")/str(os.getpid()))
        scan = cleanup.referenced_inodes
        with patch.object(cleanup, "agent_cache_root", return_value=self.cache), \
                patch.object(cleanup, "active_builds", return_value=[]), \
                patch.object(cleanup, "referenced_inodes",
                             side_effect=lambda deadline: scan(deadline, proc_root=proc)):
            report = cleanup.preview_executables(self.history, 60)
        self.assertTrue(report["checks_complete"], report["blocked_reasons"])
        selected = [Path(item["path"]) for item in report["candidates"]]
        self.assertEqual(set(selected), set(executables))
        # Only disposable test output is removed here. The production scope has
        # no apply mode; this establishes how the real consumer handles a missing binary.
        with cleanup.cargo_cache_locks([deps]):
            for path in selected:
                path.unlink()
        subprocess.run(command, cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        self.assertEqual({p: p.read_bytes() for p in libraries}, libraries)
        # Cargo may use the checkout-local final executable without recreating
        # the missing shared intermediate. Exercise both that path and a rebuild.
        subprocess.run([CARGO, "test", "--offline"], cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        (self.source/"src/main.rs").write_text(
            'fn main() { println!("rebuilt"); }\n'
            '#[test] fn rebuilt_test() { assert_eq!(2 + 2, 4); }\n')
        subprocess.run([CARGO, "build", "--offline"], cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        subprocess.run([CARGO, "test", "--offline"], cwd=self.source, env=self.env,
                       capture_output=True, check=True, timeout=60)
        self.assertTrue(all(path.is_file() for path in selected))


if __name__ == "__main__":
    unittest.main()
