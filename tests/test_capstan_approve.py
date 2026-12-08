"""capstan-approve's listing, recording, and copies, and dispatch's copy before launch.

Host scripts run in a local bash, with a stub `capstan-guard` that prints fixed
findings, so a test sees the output a Paseo terminal would return.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "capstan/lib"))
import approvals  # noqa: E402
import cli  # noqa: E402
import fleet  # noqa: E402
import gitops  # noqa: E402
import hosts  # noqa: E402
import workspaces  # noqa: E402


REPO_KEY = "example.invalid/owner/repo"
FEATURE = "f"
TICKET = "001"
# FIXTURE_HASH and TWIN_HASH share their first 12 digits, so a short prefix is
# ambiguous between them.
FIXTURE_HASH = "sha256:9f2c00e1a0b7" + "1" * 52
TWIN_HASH = "sha256:9f2c00e1a0b7" + "2" * 52
OTHER_HASH = "sha256:" + "c" * 64
FIXTURE = {"rule": "generic-api-key", "file": "testdata/vectors.json", "line": 14,
           "commit": "4" * 40, "hash": FIXTURE_HASH}
TWIN = {**FIXTURE, "line": 15, "hash": TWIN_HASH}
OTHER = {**FIXTURE, "line": 30, "hash": OTHER_HASH}
# Paseo's terminal is 80 columns wide and wraps longer lines.
TERMINAL_COLUMNS = 80
ISOLATED_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def host(label, is_self=False, online=True):
    return hosts.Host(server_id=None if is_self else f"{label}-id", label=label, online=online,
                      agents_known=True, os="linux", max_heavy=2, reserve_for=None,
                      is_self=is_self)


def placement(label, is_self=False):
    return {"host": label, "server_id": None if is_self else f"{label}-id",
            "workspace_id": f"{label}-workspace", "directory": f"/work/{label}/f-001",
            "checkout": f"/work/{label}/f-001", "base": "feat/f", "start": "0" * 40,
            "can_push": True, "hook_files": None}


def terminal_output(text):
    """`text` as a Paseo terminal returns it: wrapped, and trimmed at the ends."""
    lines = [wrapped for line in text.splitlines()
             for wrapped in textwrap.wrap(line, TERMINAL_COLUMNS, break_on_hyphens=False)]
    return "\n".join(lines).strip()


def run_in_bash(script, env=None):
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise fleet.FleetError(result.stderr)
    return terminal_output(result.stdout)


class ScanScriptTests(unittest.TestCase):
    """The host's scan script and its parser, around a stub guard in a real checkout."""

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.scratch = Path(scratch)
        self.enterContext(mock.patch.dict(os.environ, ISOLATED_GIT))
        origin = str(self.scratch / "origin.git")
        self.checkout = str(self.scratch / "checkout")
        gitops.git(self.scratch, "init", "--quiet", "--bare", "-b", "main", origin)
        gitops.git(self.scratch, "clone", "--quiet", origin, self.checkout)
        gitops.git(self.checkout, "commit", "--quiet", "--allow-empty", "-m", "base")
        gitops.git(self.checkout, "push", "--quiet", "origin", "HEAD:refs/heads/feat/f")

        bin_dir = self.scratch / "bin"
        bin_dir.mkdir()
        self.guard_args = self.scratch / "guard-args"
        guard = bin_dir / "capstan-guard"
        guard.write_text("#!/usr/bin/env bash\n"
                         f"printf '%s\\n' \"$@\" > {self.guard_args}\n"
                         f"printf '%s\\n' {json.dumps(json.dumps([FIXTURE, OTHER]))}\n")
        guard.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def scan(self):
        script = approvals.scan_script(self.checkout, FEATURE, TICKET, "feat/f")
        return run_in_bash(script, self.env)

    def test_findings_survive_the_terminals_wrapping(self):
        output = self.scan()

        self.assertGreater(len(output.splitlines()), 2)
        self.assertEqual(approvals.read_scan(output), [FIXTURE, OTHER])

    def test_guard_scans_the_wip_branch_against_the_fetched_feature_base(self):
        self.scan()

        self.assertEqual(self.guard_args.read_text().splitlines(), [
            "--hashes", "--repo", self.checkout,
            "refs/heads/wip/f/001 --not refs/remotes/origin/feat/f",
        ])
        self.assertTrue(gitops.ref_exists(self.checkout, "refs/remotes/origin/feat/f"))

    def test_an_old_guard_fails_the_scan(self):
        guard = self.scratch / "bin/capstan-guard"
        guard.write_text("#!/usr/bin/env bash\n"
                         "echo 'capstan-guard: error: unrecognized arguments: --hashes' >&2\n"
                         "exit 2\n")

        with self.assertRaisesRegex(fleet.FleetError, "unrecognized arguments"):
            self.scan()

    def test_output_without_the_marker_is_refused(self):
        with self.assertRaisesRegex(approvals.ApprovalError, "printed no findings"):
            approvals.read_scan("bash: capstan-guard: command not found")

    def test_findings_without_full_hashes_are_refused(self):
        encoded = run_in_bash(
            f"printf '%s\\n' {approvals.SCAN_MARKER}; "
            f"printf '%s' '[{{\"hash\": \"sha256:9f2c\"}}]' | base64")

        with self.assertRaisesRegex(approvals.ApprovalError, "without full value hashes"):
            approvals.read_scan(encoded)


class CopyScriptTests(unittest.TestCase):
    def test_copy_replaces_the_hosts_file_with_the_same_text(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = home / ".local/state/capstan" / REPO_KEY / FEATURE / "approvals.yaml"
        target.parent.mkdir(parents=True)
        target.write_text("approvals: []\n")
        text = yaml.safe_dump({"approvals": [{"hash": FIXTURE_HASH,
                                              "note": "line one\nline two"}]})

        script = approvals.copy_script(REPO_KEY, FEATURE, text)
        run_in_bash(script, {**os.environ, "HOME": str(home)})

        self.assertEqual(target.read_text(), text)
        self.assertEqual(list(target.parent.iterdir()), [target])


class DeleteScriptTests(unittest.TestCase):
    def test_delete_removes_the_copy_and_ignores_a_missing_file(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = home / ".local/state/capstan" / REPO_KEY / FEATURE / "approvals.yaml"
        target.parent.mkdir(parents=True)
        target.write_text("approvals: []\n")

        script = approvals.delete_script(REPO_KEY, FEATURE)
        run_in_bash(script, {**os.environ, "HOME": str(home)})

        self.assertFalse(target.exists())
        run_in_bash(script, {**os.environ, "HOME": str(home)})


class DeleteTargetTests(unittest.TestCase):
    def test_remote_hosts_come_from_placements_and_cleaned_placements_once(self):
        states = {
            "001": {"placement": placement("worker")},
            "002": {"cleaned_placement": placement("worker")},
            "003": {"cleaned_placement": placement("old")},
            "004": {"placement": placement("agent-node", is_self=True)},
            "005": {},
        }

        targets = approvals.delete_targets(states)

        self.assertEqual([target["host"] for target in targets], ["worker", "old"])


class PrefixTests(unittest.TestCase):
    def test_a_prefix_with_or_without_the_algorithm_names_one_finding(self):
        cases = [("9f2c00e1a0b71", FIXTURE), ("sha256:9f2c00e1a0b71", FIXTURE),
                 (OTHER_HASH, OTHER)]
        for prefix, expected in cases:
            with self.subTest(prefix=prefix):
                matched = approvals.match_prefixes([prefix], [FIXTURE, TWIN, OTHER])
                self.assertEqual(matched, [expected])

    def test_the_same_value_found_twice_is_one_hash(self):
        moved = {**FIXTURE, "file": "testdata/moved.json"}

        self.assertEqual(approvals.match_prefixes(["9f2c00e1a0b7"], [FIXTURE, moved]),
                         [FIXTURE])

    def test_every_bad_prefix_is_named(self):
        with self.assertRaises(approvals.ApprovalError) as error:
            approvals.match_prefixes(["9f2c00e1a0b", "9f2c00e1a0b7", "dddddddddddd",
                                      "9F2C00E1A0B71"], [FIXTURE, TWIN])

        self.assertEqual(str(error.exception), "nothing recorded: "
                         "9f2c00e1a0b isn't 12-64 lowercase hex digits; "
                         "9f2c00e1a0b7 matches 2 findings; give more digits; "
                         "dddddddddddd matches no finding in the scan; "
                         "9F2C00E1A0B71 isn't 12-64 lowercase hex digits")


class SyncTargetTests(unittest.TestCase):
    def test_every_remote_placement_host_once_including_checks(self):
        states = {
            "001": {"placement": placement("worker")},
            "002": {"placement": placement("agent-node", is_self=True)},
            "003": {"placement": placement("worker")},
            "004": {},
            "qa-macos": {"placement": placement("mac")},
            "005": {"cleaned_placement": placement("old")},
        }

        targets = approvals.sync_targets(states)

        self.assertEqual([target["host"] for target in targets], ["worker", "mac"])


class ApproveCommandTests(unittest.TestCase):
    """`capstan-approve` with the scan, the fleet, and host scripts stubbed."""

    def setUp(self):
        state_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(fleet, "STATE_ROOT", state_root))
        self.enterContext(mock.patch.object(cli, "repo_root", return_value=Path(".")))
        self.enterContext(mock.patch.object(gitops, "output",
                                            return_value=f"https://{REPO_KEY}.git"))
        self.enterContext(mock.patch.object(gitops, "feature_base", return_value="feat/f"))
        self.fleet = [host("agent-node", is_self=True), host("worker"), host("mac")]
        self.enterContext(mock.patch.object(cli, "fleet_state",
                                            side_effect=lambda: (None, self.fleet, {})))
        self.findings = [FIXTURE, TWIN, OTHER]
        self.failing_hosts = set()
        self.copies, self.scans = [], []
        self.enterContext(mock.patch.object(workspaces, "run_on", self.run_on))
        self.path = fleet.approvals_path(REPO_KEY, FEATURE)
        self.place(TICKET, placement("worker"))

    def place(self, ticket_id, where):
        fleet.save_ticket_state(REPO_KEY, FEATURE, ticket_id, {"placement": where})

    def run_on(self, target, cwd, script):
        if "capstan-guard --hashes" in script:
            self.scans.append(target.label)
            return run_in_bash(f"printf '%s\\n' {approvals.SCAN_MARKER}; "
                               f"printf '%s' {json.dumps(json.dumps(self.findings))} | base64")
        if target.label in self.failing_hosts:
            raise fleet.FleetError(f"setup on {target.label} failed with exit 1:\n")
        self.copies.append((target.label, cwd))
        return ""

    def approve(self, *argv):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.approve(list(argv))
        self.stderr = err.getvalue()
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def write_approvals(self, *hashes):
        fleet.save_approvals(REPO_KEY, FEATURE, [{"hash": value} for value in hashes])
        return self.path.read_bytes()

    def test_listing_marks_approved_hashes_and_records_nothing(self):
        before = self.write_approvals(OTHER_HASH)

        code, listed = self.approve(FEATURE, TICKET)

        self.assertEqual(code, 0)
        self.assertEqual([(entry["hash"], entry["approved"]) for entry in listed],
                         [(FIXTURE_HASH, False), (TWIN_HASH, False), (OTHER_HASH, True)])
        self.assertEqual(listed[0], {**FIXTURE, "approved": False})
        self.assertEqual(self.scans, ["worker"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.copies, [])

    def test_a_bad_prefix_leaves_the_approvals_unchanged(self):
        before = self.write_approvals(OTHER_HASH)
        for prefix in ("dddddddddddd", "9f2c00e1a0b", "9f2c00e1a0b7"):
            with self.subTest(prefix=prefix):
                with self.assertRaises(fleet.FleetError):
                    self.approve(FEATURE, TICKET, "--hash", OTHER_HASH, "--hash", prefix,
                                 "--note", "test vector")

                self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.copies, [])

    def test_a_hash_the_scan_did_not_return_is_refused(self):
        self.findings = [OTHER]

        with self.assertRaisesRegex(fleet.FleetError, "matches no finding"):
            self.approve(FEATURE, TICKET, "--hash", "9f2c00e1a0b71", "--note", "test vector")

        self.assertFalse(self.path.exists())

    def test_recording_stores_the_full_record_once(self):
        argv = (FEATURE, TICKET, "--hash", "9f2c00e1a0b71", "--note", "RFC 9180 A.1 vector")

        code, report = self.approve(*argv)

        self.assertEqual(code, 0)
        self.assertEqual(report, {"recorded": [FIXTURE_HASH], "already_approved": [],
                                  "synced": ["worker"], "failed": []})
        [entry] = yaml.safe_load(self.path.read_text())["approvals"]
        recorded = entry.pop("recorded")
        self.assertRegex(recorded, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(entry, {"hash": FIXTURE_HASH, "rule": FIXTURE["rule"],
                                 "file": FIXTURE["file"], "ticket": TICKET,
                                 "note": "RFC 9180 A.1 vector"})
        self.assertEqual(fleet.load_approvals(REPO_KEY, FEATURE), {FIXTURE_HASH})

        code, report = self.approve(*argv)

        self.assertEqual(code, 0)
        self.assertEqual((report["recorded"], report["already_approved"]),
                         ([], [FIXTURE_HASH]))
        self.assertEqual(len(yaml.safe_load(self.path.read_text())["approvals"]), 1)

    def test_a_feature_check_is_scanned_on_its_own_placement(self):
        self.place("qa-macos", placement("mac"))

        code, _ = self.approve(FEATURE, "qa-macos")

        self.assertEqual((code, self.scans), (0, ["mac"]))

    def test_a_ticket_without_a_placement_is_refused(self):
        with self.assertRaisesRegex(fleet.FleetError, "no placement"):
            self.approve(FEATURE, "002")

    def test_a_failed_copy_is_named_and_sync_retries_it(self):
        self.place("qa-macos", placement("mac"))
        self.place("002", placement("agent-node", is_self=True))
        self.failing_hosts = {"mac"}

        code, report = self.approve(FEATURE, TICKET, "--hash", "9f2c00e1a0b71",
                                    "--note", "test vector")

        self.assertEqual(code, 1)
        self.assertEqual(report["synced"], ["worker"])
        self.assertEqual([entry["host"] for entry in report["failed"]], ["mac"])
        self.assertIn("approvals not copied to mac; retry with --sync", self.stderr)

        self.failing_hosts = set()
        code, report = self.approve(FEATURE, "--sync")

        self.assertEqual((code, report), (0, {"synced": ["worker", "mac"], "failed": []}))
        self.assertEqual(self.copies[-2:], [("worker", "/work/worker"), ("mac", "/work/mac")])

    def test_an_offline_host_is_reported_without_trying(self):
        self.write_approvals(FIXTURE_HASH)
        self.fleet = [host("worker", online=False)]

        code, report = self.approve(FEATURE, "--sync")

        self.assertEqual(code, 1)
        self.assertEqual(report["failed"], [{"host": "worker", "error": "isn't connected"}])
        self.assertEqual(self.copies, [])


class DispatchCopyTests(unittest.TestCase):
    """`capstan-dispatch` into a reused placement, with Paseo's calls recorded."""

    def setUp(self):
        state_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(fleet, "STATE_ROOT", state_root))
        self.enterContext(mock.patch.object(cli, "repo_root", return_value=ROOT))
        self.enterContext(mock.patch.object(gitops, "output",
                                            return_value=f"https://{REPO_KEY}.git"))
        ticket = cli.dispatch.feature_check("final-review")
        self.enterContext(mock.patch.object(cli, "find_ticket", return_value=ticket))
        self.enterContext(mock.patch.object(cli, "check_placed_host",
                                            return_value=host("worker")))
        pool = fleet.load_model_pool()
        self.enterContext(mock.patch.object(cli, "host_models",
                                            return_value=set(pool["models"])))
        self.calls = []
        self.copy_error = None
        self.enterContext(mock.patch.object(fleet, "paseo", self.paseo))
        fleet.save_ticket_state(REPO_KEY, FEATURE, "final-review",
                                {"placement": placement("worker")})
        fleet.save_approvals(REPO_KEY, FEATURE, [{"hash": FIXTURE_HASH}])

    def paseo(self, command, *args, prompt=None):
        self.calls.append(command)
        if command == "run":
            if self.copy_error:
                raise fleet.FleetError(self.copy_error)
            return {"exitCode": 0, "output": ""}
        return {"agentId": "agent-1"}

    def dispatch(self):
        argv = [FEATURE, "final-review", "--role", "final-reviewer",
                "--tickets", str(ROOT / "docs/designs/capstan/tickets")]
        with redirect_stdout(io.StringIO()):
            return cli.dispatch_worker(argv)

    def test_approvals_reach_the_host_before_the_launch(self):
        self.assertEqual(self.dispatch(), 0)

        self.assertEqual(self.calls, ["run", "launch"])

    def test_a_failed_copy_stops_the_dispatch(self):
        self.copy_error = "capstan-paseo run failed"

        with self.assertRaisesRegex(fleet.FleetError, "couldn't copy f's approvals to worker"):
            self.dispatch()

        self.assertEqual(self.calls, ["run"])

    def test_a_feature_without_approvals_copies_nothing(self):
        fleet.approvals_path(REPO_KEY, FEATURE).unlink()

        self.assertEqual(self.dispatch(), 0)

        self.assertEqual(self.calls, ["launch"])


if __name__ == "__main__":
    unittest.main()
