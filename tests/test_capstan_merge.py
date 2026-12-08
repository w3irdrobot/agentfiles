"""capstan-merge against real Git: a throwaway clone with a local bare origin."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import gitops  # noqa: E402
import hosts  # noqa: E402


def hosts_host(label, online=True):
    return hosts.Host(server_id=f"{label}-id", label=label, online=online,
                      agents_known=True, os="linux", max_heavy=2, reserve_for=None,
                      is_self=False)


ISOLATED_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


class MergeTests(unittest.TestCase):
    REMOTE_URL = "https://example.invalid/test/repo.git"
    REPO_KEY = "example.invalid/test/repo"
    WIP = "wip/f/001"

    def setUp(self):
        patcher = mock.patch.dict(os.environ, ISOLATED_GIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tickets = Path(scratch.name, "tickets")
        self.tickets.mkdir()
        (self.tickets / "001-test-merge.md").write_text(
            '---\n'
            'id: "001"\n'
            'status: planned\n'
            'depends_on: []\n'
            'blockers: []\n'
            'os: any\n'
            'workload: heavy\n'
            '---\n\n'
            '# Merge a ticket\n'
        )

        origin, self.repo = f"{scratch.name}/origin.git", f"{scratch.name}/repo"
        gitops.git(scratch.name, "init", "--quiet", "--bare", "-b", "master", origin)
        gitops.git(scratch.name, "clone", "--quiet", origin, self.repo)
        gitops.git(self.repo, "remote", "set-url", "origin", self.REMOTE_URL)
        gitops.git(self.repo, "config", f"url.{origin}.insteadOf", self.REMOTE_URL)
        state = mock.patch.object(cli.fleet, "STATE_ROOT", Path(scratch.name, "state"))
        state.start()
        self.addCleanup(state.stop)
        self.commit("master", "notes.txt", "base\n")
        gitops.git(self.repo, "push", "--quiet", "origin", "master")
        gitops.git(self.repo, "remote", "set-head", "origin", "--auto")

    def commit(self, branch, file, text, message=None):
        gitops.git(self.repo, "checkout", "--quiet", "-B", branch)
        Path(self.repo, file).write_text(text)
        gitops.git(self.repo, "add", file)
        gitops.git(self.repo, "commit", "--quiet", "-m", message or f"{branch}: {file}")

    def push_branch(self, branch, start, *changes):
        gitops.git(self.repo, "checkout", "--quiet", "-B", branch, start)
        for file, text in changes:
            self.commit(branch, file, text)
        gitops.git(self.repo, "push", "--quiet", "origin", branch)

    def remote_ref(self, branch):
        found = gitops.git(self.repo, "ls-remote", "origin", f"refs/heads/{branch}").stdout
        return found.split()[0] if found else None

    def merge(self, approved=None, **options):
        """Merge wip/f/001 with QA and Deslop approving `approved` (default: its tip)."""
        approved = approved or self.remote_ref("wip/f/001")
        self.guarded = []

        def guard(checkout, rev_range):
            self.guarded.append((rev_range, self.remote_ref("feat/f")))

        return gitops.merge_ticket(self.repo, "f", "001", qa_commit=approved,
                                   deslop_commit=approved, guard=guard, **options)

    def gate(self, *options, gate="deslop", commit=None):
        tip = commit or self.remote_ref(self.WIP)
        with redirect_stdout(io.StringIO()) as output:
            cli.gate(["f", "001", gate, "--repo", self.repo, "--commit", tip, *options])
        return output.getvalue()

    def ticket_state(self):
        return cli.fleet.load_ticket_state(self.REPO_KEY, "f", "001")

    def placement(self, label, workspace):
        return {"host": label, "server_id": f"{label}-id", "workspace_id": workspace,
                "directory": f"/work/{label}/f-001", "checkout": f"/work/{label}/f-001",
                "base": "feat/f", "start": "0" * 40, "can_push": True,
                "hook_files": None}

    def land_two_ticket_pr(self):
        """Two merged tickets on feat/f, retired, and squash-merged to master."""
        first_ticket = "docs/feature/tickets/001-build.md"
        second_ticket = "docs/feature/tickets/002-docs.md"
        Path(self.repo, first_ticket).parent.mkdir(parents=True)
        self.commit("feat/f", first_ticket, "# Build ticket\n")
        self.commit("feat/f", "one.txt", "one\n")
        landed_one = gitops.output(self.repo, "rev-parse", "HEAD")
        self.commit("feat/f", second_ticket, "# Docs ticket\n")
        self.commit("feat/f", "two.txt", "two\n")
        landed_two = gitops.output(self.repo, "rev-parse", "HEAD")
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {
            "merged": {"tip": landed_one, "commit": landed_one},
            "placement": self.placement("worker-one", "ws-one"),
        })
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "002", {
            "merged": {"tip": landed_two, "commit": landed_two},
            "placement": self.placement("worker-two", "ws-two"),
        })
        gitops.git(self.repo, "rm", "--quiet", first_ticket, second_ticket)
        gitops.git(self.repo, "commit", "--quiet", "-m", "Retire feature tickets")
        pr_head = gitops.output(self.repo, "rev-parse", "HEAD")
        gitops.git(self.repo, "checkout", "--quiet", "master")
        gitops.git(self.repo, "merge", "--quiet", "--squash", "feat/f")
        gitops.git(self.repo, "commit", "--quiet", "-m", "Merge feature PR")
        return pr_head

    def write_approvals(self):
        path = cli.fleet.approvals_path(self.REPO_KEY, "f")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("approvals:\n"
                        "  - hash: sha256:" + "ab" * 32 + "\n")
        return path

    def cleanup_with_hosts(self, pr_head, fleet_hosts, run_on, tear_down):
        fleet_state = ({"agents": []}, fleet_hosts, {})
        with (mock.patch.object(cli, "merged_pr_head", return_value=pr_head),
              mock.patch.object(cli, "fleet_state", return_value=fleet_state),
              mock.patch.object(cli, "workspace_is_empty", return_value=None),
              mock.patch.object(cli.workspaces, "tear_down", side_effect=tear_down),
              mock.patch.object(cli.workspaces, "run_on", side_effect=run_on),
              redirect_stdout(io.StringIO()) as output):
            code = cli.cleanup(["f", "--repo", self.repo])
        return code, json.loads(output.getvalue())

    def test_cleanup_deletes_approvals_on_agent_node_and_each_placement_host(self):
        pr_head = self.land_two_ticket_pr()
        path = self.write_approvals()
        # worker-one's worktree goes; worker-two's is kept but still gets the delete.
        tear_down = lambda host, *args: None if host.label == "worker-one" else "kept: dirty"
        deletes = []

        def run_on(host, cwd, script):
            deletes.append((host.label, script))
            return ""

        fleet_hosts = [hosts_host("worker-one"), hosts_host("worker-two")]
        code, report = self.cleanup_with_hosts(pr_head, fleet_hosts, run_on, tear_down)

        self.assertEqual(code, 0)
        self.assertFalse(path.exists())
        self.assertEqual([host for host, _ in deletes], ["worker-one", "worker-two"])
        for _, script in deletes:
            self.assertIn("rm -f", script)
            self.assertIn(f".local/state/capstan/{self.REPO_KEY}/f", script)
        self.assertEqual(report["removed"], ["001"])
        self.assertEqual(report["kept"], [{"ticket": "002", "reason": "kept: dirty"}])

    def test_cleanup_reports_a_failing_host_and_still_cleans_the_rest(self):
        pr_head = self.land_two_ticket_pr()
        path = self.write_approvals()
        tear_down = lambda host, *args: None if host.label == "worker-one" else "kept: dirty"
        failing = {"worker-two"}

        def run_on(host, cwd, script):
            if host.label in failing:
                raise cli.fleet.FleetError(f"setup on {host.label} failed with exit 1:\nboom")
            return ""

        fleet_hosts = [hosts_host("worker-one"), hosts_host("worker-two")]
        code, report = self.cleanup_with_hosts(pr_head, fleet_hosts, run_on, tear_down)

        self.assertEqual(code, 0)
        self.assertFalse(path.exists())
        host_kept = [entry for entry in report["kept"] if "host" in entry]
        self.assertEqual([entry["host"] for entry in host_kept], ["worker-two"])
        self.assertIn("boom", host_kept[0]["reason"])
        self.assertEqual(report["removed"], ["001"])
        # A rerun retries what the last one kept.
        failing.clear()
        code, report = self.cleanup_with_hosts(pr_head, fleet_hosts, run_on, tear_down)

        self.assertEqual(code, 0)
        self.assertEqual([entry for entry in report["kept"] if "host" in entry], [])

    def test_cleanup_without_approvals_reports_nothing(self):
        pr_head = self.land_two_ticket_pr()
        tear_down = lambda host, *args: None if host.label == "worker-one" else "kept: dirty"
        deletes = []

        def run_on(host, cwd, script):
            deletes.append(host.label)
            return ""

        fleet_hosts = [hosts_host("worker-one"), hosts_host("worker-two")]
        code, report = self.cleanup_with_hosts(pr_head, fleet_hosts, run_on, tear_down)

        self.assertEqual(code, 0)
        self.assertEqual(deletes, ["worker-one", "worker-two"])
        self.assertEqual([entry for entry in report["kept"] if "host" in entry], [])

    def test_cleanup_after_the_pr_merges_with_tickets_retired(self):
        ticket = "docs/feature/tickets/001-build.md"
        Path(self.repo, ticket).parent.mkdir(parents=True)
        self.commit("feat/f", ticket, "# Build ticket\n")
        self.commit("feat/f", "notes.txt", "feature built\n")
        landed = gitops.output(self.repo, "rev-parse", "HEAD")
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {
            "merged": {"tip": landed, "commit": landed},
            "placement": {"host": "offline-builder"},
        })
        gitops.git(self.repo, "rm", "--quiet", ticket)
        gitops.git(self.repo, "commit", "--quiet", "-m", "Retire feature tickets")
        pr_head = gitops.output(self.repo, "rev-parse", "HEAD")
        gitops.git(self.repo, "checkout", "--quiet", "master")
        gitops.git(self.repo, "merge", "--quiet", "--squash", "feat/f")
        gitops.git(self.repo, "commit", "--quiet", "-m", "Merge feature PR")
        self.assertFalse(Path(self.repo, ticket).parent.exists())

        with (mock.patch.object(cli, "merged_pr_head", return_value=pr_head),
              mock.patch.object(cli, "fleet_state", return_value=({"agents": []}, [], {})),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(cli.cleanup(["f", "--repo", self.repo]), 0)

        self.assertEqual(json.loads(output.getvalue())["kept"], [
            {"ticket": "001", "reason": "offline-builder isn't connected"},
        ])

    def test_skips_34_lines_against_the_feature_merge_base_and_merges(self):
        self.push_branch("feat/f", "master", ("feature.txt", "feature side\n" * 35))
        self.push_branch(self.WIP, "master", ("notes.txt", "ticket side\n" * 33))
        tip = self.remote_ref(self.WIP)

        self.assertIn("skipped (34 changed lines)", self.gate("--skip-small"))
        self.assertEqual(self.ticket_state(), {
            "deslop_passed": tip, "deslop_skipped": {"commit": tip, "lines": 34},
        })
        self.gate(gate="qa")

        with mock.patch.object(cli, "guard_range"), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.merge(["f", "001", "--repo", self.repo,
                                        "--tickets", str(self.tickets)]), 0)
        self.assertEqual(self.ticket_state()["merged"]["tip"], tip)
        self.assertIsNone(self.remote_ref(self.WIP))

    def test_squash_guard_uses_the_merging_features_approvals(self):
        self.push_branch(self.WIP, "master", ("notes.txt", "ticket side\n"))
        self.gate(gate="qa")
        self.gate()
        tip = self.remote_ref(self.WIP)
        value_hash = "sha256:" + "a" * 64
        finding = {"rule": "generic-api-key", "file": "notes.txt", "line": 1,
                   "commit": tip, "hash": value_hash}
        args = ["f", "001", "--repo", self.repo, "--tickets", str(self.tickets)]

        with mock.patch.object(cli, "scan_range", return_value=[finding]):
            with self.assertRaisesRegex(cli.fleet.FleetError, "refusing the push"):
                cli.merge(args)
            self.assertIsNone(self.remote_ref("feat/f"))
            self.assertEqual(self.remote_ref(self.WIP), tip)

            approvals = cli.fleet.approvals_path(self.REPO_KEY, "f")
            approvals.write_text(f"approvals:\n  - hash: {value_hash}\n")
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as log:
                self.assertEqual(cli.merge(args), 0)

        self.assertEqual(self.remote_ref("feat/f"), json.loads(output.getvalue())["commit"])
        self.assertIsNone(self.remote_ref(self.WIP))
        self.assertIn(f"notes.txt:1 generic-api-key {value_hash[:19]}", log.getvalue())

    def test_skip_refuses_35_lines_on_the_default_branch(self):
        self.push_branch(self.WIP, "master", ("notes.txt", "ticket side\n" * 34))

        with self.assertRaisesRegex(gitops.GitError, "found 35 changed lines"):
            self.gate("--skip-small")
        self.assertEqual(self.ticket_state(), {})

    def test_skip_refuses_an_added_file_even_under_the_limit(self):
        self.push_branch(self.WIP, "master", ("new file.txt", "one\ntwo\nthree\n"))

        with self.assertRaisesRegex(gitops.GitError, r"(?s)found 3 changed lines.*new file\.txt"):
            self.gate("--skip-small")
        self.assertEqual(self.ticket_state(), {})

    def test_skip_refuses_a_binary_change(self):
        self.commit("master", "binary", "before\0")
        gitops.git(self.repo, "push", "--quiet", "origin", "master")
        self.push_branch(self.WIP, "master", ("binary", "after\0"))

        with self.assertRaisesRegex(gitops.GitError, "found 35 changed lines"):
            self.gate("--skip-small")

    def test_skip_refuses_a_stale_commit(self):
        self.push_branch(self.WIP, "master", ("notes.txt", "ticket side\n"))
        old = self.remote_ref("master")

        with self.assertRaisesRegex(cli.fleet.FleetError, "doesn't cover what was pushed"):
            self.gate("--skip-small", commit=old)
        self.assertEqual(self.ticket_state(), {})

    def test_skip_and_carry_are_mutually_exclusive(self):
        commit = self.remote_ref("master")
        with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            self.gate("--skip-small", "--carried-from", commit, commit=commit)
        self.assertIn("not allowed with argument", error.getvalue())

    def test_skip_is_deslop_only(self):
        with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            self.gate("--skip-small", gate="qa", commit=self.remote_ref("master"))
        self.assertIn("--skip-small is only for the deslop gate", error.getvalue())

    def test_skip_cannot_be_carried_past_the_limit(self):
        self.push_branch(self.WIP, "master", ("notes.txt", "ticket side\n" * 33))
        old = self.remote_ref(self.WIP)
        self.gate("--skip-small")
        self.push_branch(self.WIP, self.WIP, ("notes.txt", "ticket side\n" * 34))

        with self.assertRaisesRegex(cli.fleet.FleetError, "skip cannot be carried"):
            self.gate("--carried-from", old)
        self.assertEqual(self.ticket_state()["deslop_passed"], old)

    def test_conflict_aborts_and_leaves_everything_as_it_was(self):
        self.push_branch("feat/f", "master", ("notes.txt", "feature side\n"))
        self.push_branch("wip/f/001", "master", ("notes.txt", "ticket side\n"))
        head = gitops.output(self.repo, "rev-parse", "HEAD")
        feat = self.remote_ref("feat/f")

        result = self.merge()

        self.assertEqual(result, {"result": "conflict", "ticket": "001", "paths": ["notes.txt"]})
        self.assertEqual(gitops.output(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(gitops.output(self.repo, "status", "--porcelain"), "")
        self.assertEqual(len(gitops.output(self.repo, "worktree", "list").splitlines()), 1)
        self.assertEqual(self.remote_ref("feat/f"), feat)
        self.assertIsNotNone(self.remote_ref("wip/f/001"))

    def test_squashes_onto_a_new_feature_branch_and_deletes_wip(self):
        self.push_branch("wip/f/001", "master", ("a.txt", "a\n"), ("b.txt", "b\n"))

        result = self.merge(message="Add a and b")

        self.assertEqual(result["result"], "merged")
        master = gitops.output(self.repo, "rev-parse", "origin/master")
        self.assertEqual(self.guarded, [(f"{master}..HEAD", None)], "guarded before the push")
        self.assertEqual(self.remote_ref("feat/f"), result["commit"])
        log = gitops.output(self.repo, "log", "--format=%s", "origin/master..origin/feat/f")
        self.assertEqual(log, "Add a and b")
        self.assertIsNone(self.remote_ref("wip/f/001"))

    def test_preserve_commits_keeps_the_ticket_history(self):
        self.push_branch("wip/f/001", "master", ("a.txt", "a\n"), ("b.txt", "b\n"))

        self.merge(preserve_commits=True)

        log = gitops.output(self.repo, "log", "--format=%s", "origin/master..origin/feat/f")
        self.assertEqual(log.splitlines(), ["wip/f/001: b.txt", "wip/f/001: a.txt"])

    def test_a_push_after_qa_passed_is_refused(self):
        self.push_branch("wip/f/001", "master", ("a.txt", "a\n"))
        approved = self.remote_ref("wip/f/001")
        self.push_branch("wip/f/001", "wip/f/001", ("b.txt", "unreviewed\n"))

        with self.assertRaisesRegex(gitops.GitError, "QA passed"):
            self.merge(approved)
        self.assertIsNone(self.remote_ref("feat/f"))


if __name__ == "__main__":
    unittest.main()
