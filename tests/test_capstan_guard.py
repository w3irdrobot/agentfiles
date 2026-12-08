"""Capstan's approval decisions and scanner output, without running gitleaks."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import fleet  # noqa: E402
import gitops  # noqa: E402


RULE = "generic-api-key"
FILE = "testdata/vectors.json"
COMMIT = "1" * 40
APPROVED_HASH = "sha256:" + "a" * 64
BLOCKED_HASH = "sha256:" + "b" * 64
REPO_KEY = "example.invalid/owner/repo"
APPROVED = {"rule": RULE, "file": FILE, "line": 14, "commit": COMMIT, "hash": APPROVED_HASH}
BLOCKED = {**APPROVED, "hash": BLOCKED_HASH}


class GuardTests(unittest.TestCase):
    def test_feature_from_branch(self):
        for branch, expected in (("wip/f/001", "f"), ("feat/f", "f"), ("main", None),
                                 ("wip/f", None), ("", None)):
            with self.subTest(branch=branch):
                self.assertEqual(cli.guard_feature(branch), expected)

    def test_explicit_feature_overrides_branch(self):
        self.assertEqual(cli.guard_feature("wip/f/001", "other"), "other")
        with self.assertRaises(gitops.GitError):
            cli.guard_feature("wip/f/001", "../other")

    def test_approval_allows_only_the_exact_value(self):
        allowed, blocking = cli.split_findings([APPROVED, BLOCKED], {APPROVED_HASH})

        self.assertEqual(allowed, [APPROVED])
        self.assertEqual(blocking, [BLOCKED])

    def test_guard_lists_allowed_findings_before_refusing_unapproved_ones(self):
        with (mock.patch.object(gitops, "output", return_value=f"https://{REPO_KEY}.git"),
              mock.patch.object(fleet, "load_approvals", return_value={APPROVED_HASH}),
              mock.patch.object(cli, "scan_range", return_value=[APPROVED, BLOCKED]),
              redirect_stderr(io.StringIO()) as allowed,
              self.assertRaises(fleet.FleetError) as blocked):
            cli.guard_range(Path("."), "HEAD", feature="f")

        self.assertEqual(allowed.getvalue().splitlines(), [
            "capstan-guard: allowed by approval:",
            f"  {FILE}:14 {RULE} {APPROVED_HASH[:19]}",
        ])
        self.assertEqual(str(blocked.exception).splitlines(), [
            "possible secrets; refusing the push:",
            f"  {FILE}:14 {RULE} in {COMMIT[:12]} {BLOCKED_HASH[:19]}",
        ])

    def test_hashes_prints_one_json_line_even_with_findings(self):
        with (mock.patch.object(cli, "repo_root", return_value=Path(".")),
              mock.patch.object(cli, "scan_range", return_value=[BLOCKED]),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(cli.guard(["--hashes", "HEAD"]), 0)

        self.assertEqual(output.getvalue().splitlines(), [json.dumps([BLOCKED])])


class ApprovalsTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(fleet, "STATE_ROOT", Path(scratch)))
        self.path = Path(scratch, REPO_KEY, "f", "approvals.yaml")
        self.path.parent.mkdir(parents=True)

    def test_missing_file_means_no_approvals(self):
        self.assertEqual(fleet.load_approvals(REPO_KEY, "f"), set())

    def test_only_the_hash_is_used(self):
        self.path.write_text(f"approvals:\n  - hash: {APPROVED_HASH}\n    note: a test vector\n")
        self.assertEqual(fleet.load_approvals(REPO_KEY, "f"), {APPROVED_HASH})

    def test_guard_fails_closed_on_malformed_approvals(self):
        uppercase_hex = APPROVED_HASH.removeprefix("sha256:").upper()
        documents = (
            "approvals: [",
            "approvals: {}",
            "approvals: [{note: missing hash}]",
            "approvals: [{hash: 12}]",
            f"approvals: [{{hash: sha256:{uppercase_hex}}}]",
            f"approvals: [{{hash: {APPROVED_HASH[:-1]}}}]",
            f"approvals: [{{hash: {APPROVED_HASH}, recorded: 2026-13-08}}]",
        )
        for document in documents:
            with self.subTest(document=document):
                self.path.write_text(document)
                with (mock.patch.object(gitops, "output", return_value=f"https://{REPO_KEY}.git"),
                      self.assertRaises(fleet.FleetError) as error):
                    cli.guard_range(Path("."), "HEAD", feature="f")
                self.assertIn(str(self.path), str(error.exception))


class ScannerTests(unittest.TestCase):
    def test_summary_omits_raw_fields_and_deduplicates_by_value(self):
        raw = {"RuleID": RULE, "File": FILE, "StartLine": 14, "Commit": COMMIT,
               "Secret": "first fixture", "Match": "a line with the first fixture"}
        other = {**raw, "Secret": "second fixture", "Match": "a different line"}

        findings = gitops.summarize_findings([raw, raw.copy(), other])

        metadata = {"rule": RULE, "file": FILE, "line": 14, "commit": COMMIT}
        first_digest = hashlib.sha256(b"first fixture").hexdigest()
        second_digest = hashlib.sha256(b"second fixture").hexdigest()
        self.assertEqual(findings, [
            {**metadata, "hash": f"sha256:{first_digest}"},
            {**metadata, "hash": f"sha256:{second_digest}"},
        ])
        self.assertNotIn("Secret", raw)
        self.assertNotIn("Match", raw)

    def test_failed_scan_omits_raw_diagnostics(self):
        failed = CompletedProcess([], 1, b"", b"diagnostic with a fixture value")
        with (mock.patch.object(gitops, "git"),
              mock.patch.object(gitops.subprocess, "run", return_value=failed),
              self.assertRaises(gitops.GitError) as error):
            gitops.gitleaks_findings("gitleaks", fleet.GITLEAKS_CONFIG, ".", "HEAD")
        self.assertEqual(str(error.exception), "gitleaks failed to scan the range")
