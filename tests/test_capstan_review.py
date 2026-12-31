"""Risk-tiered review gates, structured findings, and Git freshness/base-drift enforcement."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "capstan/lib"))
import cli  # noqa: E402
import dispatch  # noqa: E402
import fleet  # noqa: E402
import gitops  # noqa: E402
import models  # noqa: E402
import review  # noqa: E402
import tickets  # noqa: E402


ISOLATED_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


class RiskPolicyTests(unittest.TestCase):
    def test_low_risk_change_retains_lightweight_workflow(self):
        state = review.configure_review({}, risk="low")

        self.assertEqual(state["risk"], "low")
        self.assertFalse(review.requires_design_review(state))
        self.assertEqual(review.required_feature_checks(state), {
            "design": [],
            "qa": ["qa-linux", "qa-macos"],
            "independent": ["final-review"],
            "consolidation": [],
        })
        self.assertEqual(review.required_matrices(state), {
            "compatibility": False,
            "concurrency": False,
        })

    def test_high_risk_feature_requires_independent_design_adversarial_specialist_and_consolidation(self):
        state = review.configure_review(
            {},
            risk_areas=["auth", "credentials", "migration", "compatibility", "concurrency"],
            components={
                "backend": ["src/auth/"],
                "db": ["migrations/"],
                "client": ["sdk/auth/"],
            },
            expected_lines=3200,
        )

        self.assertEqual(state["risk"], "high")
        self.assertIn("large_cross_component", state["risk_areas"])
        self.assertTrue(review.requires_design_review(state))
        self.assertEqual(review.required_feature_checks(state), {
            "design": ["design-review"],
            "qa": ["qa-linux", "qa-macos"],
            "independent": [
                "adversarial-review",
                "review-backend",
                "review-db",
                "review-client",
                "review-compat",
                "review-concurrency",
            ],
            "consolidation": ["review-consolidation"],
        })
        self.assertEqual(review.required_matrices(state), {
            "compatibility": True,
            "concurrency": True,
        })

    def test_explicit_risk_escalation_raises_tier_and_forbids_downgrade(self):
        state = review.configure_review({}, risk="low")
        escalated = review.escalate_review(
            state,
            reason="Touchpoints now include token revocation",
            by="w3irdrobot",
            risk="high",
            risk_areas=["auth", "concurrency"],
        )

        self.assertEqual(escalated["risk"], "high")
        self.assertEqual(len(escalated["escalations"]), 1)
        self.assertEqual(escalated["escalations"][0]["from_risk"], "low")
        self.assertEqual(escalated["escalations"][0]["to_risk"], "high")
        with self.assertRaisesRegex(review.ReviewError, "cannot downgrade risk"):
            review.configure_review(escalated, risk="low")


class FindingDispositionTests(unittest.TestCase):
    def base_finding_args(self, **overrides):
        args = {
            "phase": "specialist-review",
            "reviewer": "review-backend",
            "severity": "high",
            "title": "Revoked token still accepted on retry",
            "impact": "Caller retains access after revocation",
            "prerequisites": "Token revoked while request in flight",
            "evidence_kind": "reproduced",
            "evidence": "test_revoked_retry failed with 200 OK",
            "component": "backend",
            "owner": "ticket-005",
        }
        args.update(overrides)
        return args

    def test_unresolved_high_severity_finding_prevents_approval(self):
        state = review.configure_review({}, risk="low", required_os=["linux"])
        state, _ = review.record_evidence(
            state, check_id="qa-linux", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.record_evidence(
            state, check_id="final-review", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.add_finding(state, **self.base_finding_args(reviewer="ticket-qa"))

        gate = review.evaluate_gate(state, stage="pr")

        self.assertEqual(gate["verdict"], "FAIL")
        self.assertTrue(any("unresolved high finding F-001" in r for r in gate["failure_reasons"]))

    def test_missing_critical_verification_produces_blocked_verdict(self):
        state = review.configure_review({}, risk="low", required_os=["linux"])
        state, _ = review.record_evidence(
            state, check_id="qa-linux", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.add_finding(
            state, **self.base_finding_args(
                reviewer="final-review",
                evidence_kind="missing-verification",
                evidence="no real previous-version binary tested",
            ))

        with self.assertRaisesRegex(review.ReviewError, "requires a `blocked` verdict"):
            review.record_evidence(
                state, check_id="final-review", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)

        state, _ = review.record_evidence(
            state, check_id="final-review", result="blocked", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        gate = review.evaluate_gate(state, stage="pr")

        self.assertEqual(gate["verdict"], "BLOCKED")
        self.assertTrue(any("missing critical verification" in r for r in gate["blocked_reasons"]))

    def test_reviewer_cannot_silently_defer_or_downgrade_blocking_issue(self):
        state, entry = review.add_finding({}, **self.base_finding_args(severity="blocking"))
        fid = entry["id"]

        # Cannot defer in-scope blocking issue without human authorizer.
        with self.assertRaisesRegex(review.ReviewError, "human authorizer"):
            review.update_finding(state, fid, {
                "disposition": "out-of-scope-deferred",
                "out_of_scope_rationale": "do later",
                "tracking_ref": "issue-99",
            })

        # Agent/bot cannot self-authorize deferral.
        with self.assertRaisesRegex(review.ReviewError, "explicit human authorizer"):
            review.update_finding(state, fid, {
                "disposition": "out-of-scope-deferred",
                "out_of_scope_rationale": "do later",
                "tracking_ref": "issue-99",
                "authorized_by": "hamster",
            })

        # Cannot silently downgrade severity without human authorizer.
        with self.assertRaisesRegex(review.ReviewError, "human authorizer"):
            review.update_finding(state, fid, {"severity": "note"})

        # Cannot record `pass` on a check that has an open blocking finding.
        with self.assertRaisesRegex(review.ReviewError, "unresolved blocking/high finding"):
            review.record_evidence(
                state, check_id="review-backend", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)

        # Cannot record `pass` when report prose contradicts it.
        bad_report = "Role: final-reviewer\nResult: pass\nCommit: " + "a" * 40 + "\n\n- Severity: blocking\n"
        with self.assertRaisesRegex(review.ReviewError, "unconditional `pass`"):
            review.record_evidence(
                {}, check_id="final-review", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40,
                report_text=bad_report)

    def test_preexisting_issue_amplified_by_feature_cannot_be_dismissed(self):
        with self.assertRaisesRegex(review.ReviewError, "cannot be dismissed"):
            review.add_finding({}, **self.base_finding_args(
                scope_relation="pre-existing",
                feature_depends_on=True,
                preexisting_assessment="New auth flow depends on this parser",
                disposition="pre-existing-unaffected",
            ))

        # Unaffected pre-existing issue WITH an impact assessment is allowed.
        state, entry = review.add_finding({}, **self.base_finding_args(
            scope_relation="pre-existing",
            feature_depends_on=False,
            increases_consequences=False,
            preexisting_assessment="Feature never invokes legacy path and adds no exposure",
            disposition="pre-existing-unaffected",
        ))
        self.assertEqual(entry["disposition"], "pre-existing-unaffected")

    def test_explicit_human_risk_acceptance_is_recorded_and_agent_is_rejected(self):
        state = review.configure_review({}, risk="low", required_os=["linux"])
        state, entry = review.add_finding(state, **self.base_finding_args(reviewer="ticket-qa"))
        fid = entry["id"]

        for bad_actor in ("", "hamster", "final-reviewer", "claude", "agent-1"):
            with self.subTest(actor=bad_actor), self.assertRaises(review.ReviewError):
                review.accept_risk(
                    state, fid, authorized_by=bad_actor,
                    rationale="looks fine", mitigation="monitor", reevaluation_condition="next month")

        state, accepted = review.accept_risk(
            state, fid,
            authorized_by="w3irdrobot",
            rationale="Endpoint stays disabled behind flag until v2 migration finishes",
            mitigation="Feature flag off + rate limit alert",
            reevaluation_condition="Before enabling feature flag or 2027-02-01",
        )
        self.assertEqual(accepted["disposition"], "accepted-risk")
        self.assertEqual(accepted["risk_acceptance"]["authorized_by"], "w3irdrobot")
        self.assertIn("authorized_at", accepted["risk_acceptance"])

        state, _ = review.record_evidence(
            state, check_id="qa-linux", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.record_evidence(
            state, check_id="final-review", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        gate = review.evaluate_gate(state, stage="pr")
        self.assertEqual(gate["verdict"], "PASS")
        self.assertEqual(gate["findings_summary"]["accepted_risk"], 1)

    def test_merge_vs_production_enablement_stages_are_distinguished(self):
        state = review.configure_review({}, risk="low", required_os=["linux"])
        state, _ = review.record_evidence(
            state, check_id="qa-linux", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.record_evidence(
            state, check_id="final-review", result="pass", feature_sha="a" * 40,
            base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)
        state, _ = review.add_finding(
            state, **self.base_finding_args(
                reviewer="final-review",
                requirement_stage="production-enablement",
                title="Production rollout alert rule required",
            ))

        self.assertEqual(review.evaluate_gate(state, stage="pr")["verdict"], "PASS")
        self.assertEqual(review.evaluate_gate(state, stage="merge")["verdict"], "PASS")
        prod_gate = review.evaluate_gate(state, stage="production-enablement")
        self.assertEqual(prod_gate["verdict"], "FAIL")
        self.assertTrue(any("F-001" in r for r in prod_gate["failure_reasons"]))

    def test_matrix_attestations_are_required_for_compat_and_concurrency_passes(self):
        state = review.configure_review({}, risk_areas=["compatibility", "concurrency"])

        with self.assertRaisesRegex(review.ReviewError, "verified compatibility matrix"):
            review.record_evidence(
                state, check_id="review-compat", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40)

        with self.assertRaisesRegex(review.ReviewError, "actual previous-version"):
            review.record_evidence(
                state, check_id="review-compat", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40,
                matrices={"compatibility": {
                    "verified": True,
                    "real_previous_version_used": False,
                    "unsupported_explained": True,
                }})

        with self.assertRaisesRegex(review.ReviewError, "deterministic synchronization"):
            review.record_evidence(
                state, check_id="review-concurrency", result="pass", feature_sha="a" * 40,
                base_branch="main", base_sha="b" * 40, merge_base_sha="b" * 40,
                matrices={"concurrency": {
                    "verified": True,
                    "deterministic_sync_used": False,
                }})


class GitFreshnessAndGateE2ETests(unittest.TestCase):
    """End-to-end review CLI and Git freshness/drift tests against a real local origin."""

    REMOTE_URL = "https://example.invalid/test/repo.git"
    REPO_KEY = "example.invalid/test/repo"

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {**ISOLATED_GIT, "PASEO_WORKSPACE_ID": "wks-1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"

        gitops.git(self.root, "init", "--quiet", "--bare", "-b", "main", str(self.origin))
        gitops.git(self.root, "clone", "--quiet", str(self.origin), str(self.repo))
        gitops.git(self.repo, "remote", "set-url", "origin", self.REMOTE_URL)
        gitops.git(self.repo, "config", f"url.{self.origin}.insteadOf", self.REMOTE_URL)

        state_patch = mock.patch.object(cli.fleet, "STATE_ROOT", self.root / "state")
        state_patch.start()
        self.addCleanup(state_patch.stop)

        self.commit_file("main", "src/auth/token_store.py", "def verify_session_token(tok):\n    return True\n")
        self.commit_file("main", "migrations/001_init.sql", "CREATE TABLE sessions (id TEXT);\n")
        self.commit_file("main", "sdk/auth/client.py", "def refresh_token():\n    return 'v1'\n")
        gitops.git(self.repo, "push", "--quiet", "origin", "main")
        gitops.git(self.repo, "remote", "set-head", "origin", "--auto")

    def commit_file(self, branch, relpath, content, message=None):
        if gitops.ref_exists(self.repo, f"refs/heads/{branch}"):
            gitops.git(self.repo, "checkout", "--quiet", branch)
        else:
            gitops.git(self.repo, "checkout", "--quiet", "-B", branch)
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        gitops.git(self.repo, "add", relpath)
        gitops.git(self.repo, "commit", "--quiet", "-m", message or f"update {relpath}")
        return gitops.output(self.repo, "rev-parse", "HEAD")

    def push(self, branch, force=False):
        args = ["push", "--quiet", "origin", branch]
        if force:
            args.insert(2, "--force")
        gitops.git(self.repo, *args)

    def run_review(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = cli.review_command([*argv, "--repo", str(self.repo)])
        return rc, stdout.getvalue(), stderr.getvalue()

    def setup_high_risk_passed_feature(self, feature="auth-v2"):
        # Configure high-risk feature with component paths.
        rc, _, _ = self.run_review(
            "configure", feature,
            "--risk", "high",
            "--risk-area", "auth",
            "--risk-area", "credentials",
            "--risk-area", "migration",
            "--risk-area", "compatibility",
            "--risk-area", "concurrency",
            "--component", "backend=src/auth/",
            "--component", "db=migrations/",
            "--component", "client=sdk/auth/",
            "--os", "linux",
        )
        self.assertEqual(rc, 0)

        # Pass design review.
        rc, _, _ = self.run_review("record", feature, "design-review", "--result", "pass")
        self.assertEqual(rc, 0)

        # Build feature branch touching backend, db, and client.
        gitops.git(self.repo, "checkout", "--quiet", "-B", f"feat/{feature}", "origin/main")
        self.commit_file(
            f"feat/{feature}", "src/auth/token_store.py",
            "def verify_session_token(tok, epoch):\n    return epoch > 0\n")
        self.commit_file(
            f"feat/{feature}", "migrations/002_epochs.sql",
            "ALTER TABLE sessions ADD COLUMN epoch INT DEFAULT 0;\n")
        feat_sha = self.commit_file(
            f"feat/{feature}", "sdk/auth/client.py",
            "def refresh_token(epoch):\n    return f'v2:{epoch}'\n")
        self.push(f"feat/{feature}")

        # Record passing QA + all independent reviews + consolidation.
        for check_id in ("qa-linux", "adversarial-review", "review-backend",
                         "review-db", "review-client"):
            rc, _, _ = self.run_review("record", feature, check_id, "--result", "pass")
            self.assertEqual(rc, 0)
        rc, _, _ = self.run_review(
            "record", feature, "review-compat", "--result", "pass",
            "--compat-matrix-verified", "--compat-real-prev-version",
            "--compat-unsupported-explained")
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_review(
            "record", feature, "review-concurrency", "--result", "pass",
            "--concurrency-matrix-verified", "--concurrency-deterministic")
        self.assertEqual(rc, 0)
        rc, _, _ = self.run_review("record", feature, "review-consolidation", "--result", "pass")
        self.assertEqual(rc, 0)
        return feat_sha

    def test_missing_required_reviewer_prevents_approval_and_blocks_consolidation(self):
        feature = "missing-rev"
        self.run_review("configure", feature, "--risk", "high", "--risk-area", "auth", "--os", "linux")
        self.run_review("record", feature, "design-review", "--result", "pass")
        gitops.git(self.repo, "checkout", "--quiet", "-B", f"feat/{feature}", "origin/main")
        self.commit_file(f"feat/{feature}", "src/auth/token_store.py", "def verify_session_token(t):\n    return False\n")
        self.push(f"feat/{feature}")

        # Record qa-linux and review-backend, intentionally OMITTING adversarial-review + review-concurrency.
        self.run_review("record", feature, "qa-linux", "--result", "pass")
        self.run_review("record", feature, "review-backend", "--result", "pass")

        # Consolidation cannot pass before independent reviewers complete.
        with self.assertRaisesRegex(review.ReviewError, "adversarial-review"):
            self.run_review("record", feature, "review-consolidation", "--result", "pass")

        # PR gate is BLOCKED because required reviewers are missing.
        rc, out, _ = self.run_review("check", feature, "--stage", "pr", "--json")
        self.assertEqual(rc, 2)
        report = json.loads(out)
        self.assertEqual(report["verdict"], "BLOCKED")
        self.assertIn("adversarial-review", report["missing_reviewers"])
        self.assertIn("review-consolidation", report["missing_reviewers"])

    def test_fix_invalidates_affected_verification_but_preserves_unaffected_specialist(self):
        feature = "fix-invalidation"
        feat_v1 = self.setup_high_risk_passed_feature(feature)

        # Record a finding fixed & verified at feat_v1 in the client component.
        self.run_review(
            "finding-add", feature, "--id", "F-001", "--phase", "specialist-review",
            "--reviewer", "review-client", "--severity", "high",
            "--title", "Stale client cache", "--impact", "Old token reused",
            "--prerequisites", "Refresh after logout", "--evidence-kind", "reproduced",
            "--evidence", "unit test", "--component", "client", "--owner", "005",
        )
        self.run_review(
            "finding-update", feature, "F-001", "--disposition", "fixed",
            "--fixed-in", feat_v1, "--verification-status", "verified",
            "--verified-at", feat_v1, "--regression-coverage", "test_refresh_logout",
        )

        # Gate passes at feat_v1.
        rc, out, _ = self.run_review("check", feature, "--stage", "pr", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["verdict"], "PASS")

        # Push a fix commit touching ONLY sdk/auth/client.py (not migrations/ or src/auth/).
        self.commit_file(
            f"feat/{feature}", "sdk/auth/client.py",
            "def refresh_token(epoch):\n    return f'v2-fixed:{epoch}'\n")
        self.push(f"feat/{feature}")

        rc, out, _ = self.run_review("freshness", feature, "--json")
        self.assertEqual(rc, 1)
        freshness = json.loads(out)

        # Affected checks + finding verification are stale; unrelated review-db and review-backend stay fresh!
        self.assertIn("review-client", freshness["stale"])
        self.assertIn("qa-linux", freshness["stale"])
        self.assertIn("adversarial-review", freshness["stale"])
        self.assertIn("review-consolidation", freshness["stale"])
        self.assertIn("review-db", freshness["fresh"])
        self.assertEqual(freshness["fresh"]["review-db"]["reason"],
                         "unaffected by non-overlapping changes")
        self.assertIn("review-backend", freshness["fresh"])
        self.assertEqual([sf["id"] for sf in freshness["stale_findings"]], ["F-001"])

        rc, out, _ = self.run_review("check", feature, "--stage", "pr", "--json")
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["verdict"], "FAIL")

    def test_base_branch_change_introducing_new_consumer_after_qa_invalidates_reviews(self):
        feature = "base-consumer"
        self.setup_high_risk_passed_feature(feature)
        rc, _, _ = self.run_review("check", feature, "--stage", "pr")
        self.assertEqual(rc, 0)

        # Another PR lands on origin/main introducing a NEW consumer of verify_session_token!
        self.commit_file(
            "main", "src/billing/session_consumer.py",
            "from src.auth.token_store import verify_session_token\n"
            "def check_billing(tok):\n    return verify_session_token(tok)\n",
            message="Add billing session consumer on main",
        )
        self.push("main")

        rc, out, _ = self.run_review("freshness", feature, "--json")
        self.assertEqual(rc, 1)
        freshness = json.loads(out)

        self.assertIn("qa-linux", freshness["stale"])
        self.assertIn("review-compat", freshness["stale"])
        self.assertIn("adversarial-review", freshness["stale"])
        self.assertIn("review-consolidation", freshness["stale"])
        consumer_paths = [c["path"] for c in freshness["stale"]["qa-linux"]["new_base_consumers"]]
        self.assertIn("src/billing/session_consumer.py", consumer_paths)
        # Unrelated DB migration specialist isn't falsely invalidated by billing consumer.
        self.assertIn("review-db", freshness["fresh"])

        rc, out, _ = self.run_review("check", feature, "--stage", "pr", "--json")
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["verdict"], "FAIL")

    def test_rebase_invalidates_affected_review_evidence(self):
        feature = "rebased-feature"
        self.setup_high_risk_passed_feature(feature)
        rc, _, _ = self.run_review("check", feature, "--stage", "pr")
        self.assertEqual(rc, 0)

        # Advance main and rebase feat/<feature> onto origin/main.
        self.commit_file("main", "docs/changelog.md", "new release entry\n")
        self.push("main")
        gitops.git(self.repo, "checkout", "--quiet", f"feat/{feature}")
        gitops.git(self.repo, "rebase", "--quiet", "origin/main")
        self.push(f"feat/{feature}", force=True)

        rc, out, _ = self.run_review("freshness", feature, "--json")
        self.assertEqual(rc, 1)
        freshness = json.loads(out)

        self.assertIn("qa-linux", freshness["stale"])
        self.assertTrue(any("rebased" in r for r in freshness["stale"]["qa-linux"]["reasons"]))
        self.assertIn("adversarial-review", freshness["stale"])
        self.assertIn("review-consolidation", freshness["stale"])

        rc, out, _ = self.run_review("check", feature, "--stage", "pr", "--json")
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["verdict"], "FAIL")

    def test_stacked_base_branch_drift_and_retarget_are_tracked(self):
        feature = "stacked-child"
        # Create stacked parent branch feat/parent on origin.
        gitops.git(self.repo, "checkout", "--quiet", "-B", "feat/parent", "origin/main")
        self.commit_file("feat/parent", "src/auth/parent.py", "def parent_helper():\n    return 1\n")
        self.push("feat/parent")
        cli.record_base(self.repo, feature, "feat/parent")

        self.run_review("configure", feature, "--risk", "low", "--os", "linux")
        gitops.git(self.repo, "checkout", "--quiet", "-B", f"feat/{feature}", "origin/feat/parent")
        self.commit_file(f"feat/{feature}", "src/auth/child.py", "def child_fn():\n    return 2\n")
        self.push(f"feat/{feature}")

        self.run_review("record", feature, "qa-linux", "--result", "pass")
        self.run_review("record", feature, "final-review", "--result", "pass")
        rc, _, _ = self.run_review("check", feature, "--stage", "pr")
        self.assertEqual(rc, 0)

        # Parent branch moves with a new consumer of child_fn.
        self.commit_file(
            "feat/parent", "src/auth/parent_uses_child.py",
            "from src.auth.child import child_fn\n")
        self.push("feat/parent")

        rc, out, _ = self.run_review("freshness", feature, "--json")
        self.assertEqual(rc, 1)
        report = json.loads(out)
        self.assertEqual(report["current_base_branch"], "feat/parent")
        self.assertIn("qa-linux", report["stale"])

        # Retargeting base from feat/parent to main also invalidates via base-branch-changed.
        rc, out, _ = self.run_review("freshness", feature, "--base", "main", "--json")
        self.assertEqual(rc, 1)
        report = json.loads(out)
        self.assertTrue(any("base-branch-changed" in r for r in report["stale"]["qa-linux"]["reasons"]))

    def test_high_risk_handoff_and_implementer_dispatch_are_blocked_until_design_review_passes(self):
        feature = "gated-design"
        docs = self.repo / "docs/designs" / feature
        tickets_dir = docs / "tickets"
        tickets_dir.mkdir(parents=True)
        (tickets_dir / "001-auth.md").write_text(
            '---\nid: "001"\nstatus: planned\ndepends_on: []\nblockers: []\n---\n\n# 001 — Auth\n')

        with (chdir(self.repo),
              mock.patch.object(cli.fleet, "paseo", return_value={"agentId": "hamster-1"}),
              redirect_stdout(io.StringIO())):
            # Direct handoff with high-risk area fails before design-review passes.
            with self.assertRaisesRegex(review.ReviewError, "handoff blocked"):
                cli.handoff([feature, "--docs", str(docs.relative_to(self.repo)),
                             "--risk-area", "auth"])

            # Passing --design-review-in-hamster allows handoff, saving high-risk review.yaml...
            rc = cli.handoff([feature, "--docs", str(docs.relative_to(self.repo)),
                              "--risk-area", "auth", "--design-review-in-hamster"])
            self.assertEqual(rc, 0)

        # ...but capstan-dispatch STILL blocks implementer tickets until design-review passes!
        rstate = fleet.load_review_state(self.REPO_KEY, feature)
        problem = dispatch.design_gate_problem(rstate)
        self.assertIsNotNone(problem)
        self.assertIn("design-review", problem)

        # Once design-review passes, design gate clears.
        self.run_review("record", feature, "design-review", "--result", "pass")
        rstate = fleet.load_review_state(self.REPO_KEY, feature)
        self.assertIsNone(dispatch.design_gate_problem(rstate))

    def test_existing_ticket_level_gates_continue_to_work_with_review_tracking(self):
        feature = "ticket-gate-compat"
        tickets_dir = self.repo / "docs/designs" / feature / "tickets"
        tickets_dir.mkdir(parents=True)
        (tickets_dir / "001-small.md").write_text(
            '---\nid: "001"\nstatus: planned\ndepends_on: []\nblockers: []\n---\n\n# 001 — Small\n')

        self.run_review("configure", feature, "--risk", "low")

        # Create wip/ticket-gate-compat/001 and push.
        gitops.git(self.repo, "checkout", "--quiet", "-B", f"wip/{feature}/001", "origin/main")
        wip_tip = self.commit_file(f"wip/{feature}/001", "sdk/auth/client.py", "def refresh_token():\n    return 'v1.1'\n")
        self.push(f"wip/{feature}/001")

        # Gate deslop (--skip-small) + qa, then capstan-merge.
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.gate([feature, "001", "deslop", "--repo", str(self.repo),
                                       "--commit", wip_tip, "--skip-small"]), 0)
            self.assertEqual(cli.gate([feature, "001", "qa", "--repo", str(self.repo),
                                       "--commit", wip_tip]), 0)
            self.assertEqual(cli.merge([feature, "001", "--repo", str(self.repo),
                                        "--tickets", str(tickets_dir)]), 0)

        rstate = fleet.load_review_state(self.REPO_KEY, feature)
        self.assertEqual(len(rstate["branch_events"]), 1)
        self.assertEqual(rstate["branch_events"][0]["ticket"], "001")


class PoolAndBriefIntegrityTests(unittest.TestCase):
    def test_models_yaml_is_valid_and_all_new_reviewer_roles_have_briefs(self):
        pool = fleet.load_model_pool()
        self.assertEqual(models.pool_problems(pool), [])

        for role in ("design-reviewer", "adversarial-reviewer",
                     "specialist-reviewer", "review-consolidator"):
            self.assertIn(role, pool["roles"])
            self.assertTrue((fleet.ROLES_DIR / f"{role}.md").is_file(), role)

        for check_id in review.SPECIALIST_CHECKS:
            specialty = dispatch.check_specialty(check_id)
            self.assertIsNotNone(specialty, check_id)
            self.assertTrue((fleet.ROLES_DIR / "specialties" / f"{specialty}.md").is_file(),
                            specialty)

    def test_new_feature_check_ids_are_reserved_and_dispatched_properly(self):
        for check_id, expected_role in (
            ("design-review", "design-reviewer"),
            ("design-review-2", "design-reviewer"),
            ("adversarial-review", "adversarial-reviewer"),
            ("review-backend", "specialist-reviewer"),
            ("review-db-2", "specialist-reviewer"),
            ("review-client", "specialist-reviewer"),
            ("review-compat", "specialist-reviewer"),
            ("review-concurrency", "specialist-reviewer"),
            ("review-consolidation", "review-consolidator"),
        ):
            self.assertTrue(tickets.id_problems(check_id), check_id)
            check = dispatch.feature_check(check_id)
            self.assertIsNotNone(check, check_id)
            self.assertEqual(check.workload, "light", check_id)
            self.assertIsNone(dispatch.check_role_problem(check_id, expected_role, {}), check_id)
            self.assertIsNotNone(dispatch.check_role_problem(check_id, "implementer", {}), check_id)

        self.assertFalse(dispatch.check_requires_tickets_done("design-review"))
        self.assertTrue(dispatch.check_requires_tickets_done("adversarial-review"))
        self.assertTrue(dispatch.check_requires_tickets_done("review-consolidation"))


if __name__ == "__main__":
    unittest.main()
