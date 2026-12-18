"""capstan-merge against real Git: a throwaway clone with a local bare origin."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import gitops  # noqa: E402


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
        return gitops.merge_ticket(self.repo, "f", "001", qa_commit=approved,
                                   deslop_commit=approved, **options)

    def gate(self, *options, gate="deslop", commit=None):
        tip = commit or self.remote_ref(self.WIP)
        with redirect_stdout(io.StringIO()) as output:
            cli.gate(["f", "001", gate, "--repo", self.repo, "--commit", tip, *options])
        return output.getvalue()

    def ticket_state(self):
        return cli.fleet.load_ticket_state(self.REPO_KEY, "f", "001")

    def gh_answers(self, pr):
        """Patch gh to answer with `pr`; every other command runs for real.

        Returns the patcher and the gh commands it saw, so a test can check
        which PR cleanup asked GitHub about.
        """
        real_run = subprocess.run
        gh_commands = []

        def run(command, *args, **kwargs):
            if command[0] != "gh":
                return real_run(command, *args, **kwargs)
            gh_commands.append(command)
            return mock.Mock(returncode=0, stdout=json.dumps(pr))

        return mock.patch.object(cli.subprocess, "run", side_effect=run), gh_commands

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
        gitops.git(self.repo, "checkout", "--quiet", "master")
        gitops.git(self.repo, "merge", "--quiet", "--squash", "feat/f")
        gitops.git(self.repo, "commit", "--quiet", "-m", "Merge feature PR")
        self.assertFalse(Path(self.repo, ticket).parent.exists())

        merged_pr = {"state": "MERGED", "headRefName": "feat/f", "number": 7}
        gh, _ = self.gh_answers(merged_pr)
        with (gh,
              mock.patch.object(cli, "fleet_state", return_value=({"agents": []}, [], {})),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(cli.cleanup(["f", "--pr", "7", "--repo", self.repo]), 0)

        self.assertEqual(json.loads(output.getvalue())["kept"], [
            {"ticket": "001", "reason": "offline-builder isn't connected"},
        ])

    def test_cleanup_tears_down_when_feat_was_rewritten_after_the_merge(self):
        # A close-out squash rewrote feat/f: the ticket's merge commit is no
        # longer an ancestor of the branch, and cleanup no longer cares.
        start = gitops.output(self.repo, "rev-parse", "master")
        self.push_branch("feat/f", "master", ("feature.txt", "feature side\n"))
        landed = self.remote_ref("feat/f")
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {
            "merged": {"tip": landed, "commit": landed},
            "placement": {"host": "builder", "workspace_id": "wks_1", "start": start},
        })
        gitops.git(self.repo, "checkout", "--quiet", "master")
        gitops.git(self.repo, "merge", "--quiet", "--squash", "feat/f")
        gitops.git(self.repo, "commit", "--quiet", "-m", "Squash the feature")
        gitops.git(self.repo, "branch", "-f", "feat/f", "HEAD")
        ancestor_check = gitops.git(self.repo, "merge-base", "--is-ancestor",
                                    landed, "feat/f", check=False)
        self.assertNotEqual(ancestor_check.returncode, 0)

        host = mock.Mock(label="builder", online=True)
        torn_down = []

        def tear_down(host, key, feature, ticket_id, placement, tip):
            torn_down.append((ticket_id, tip))

        merged_pr = {"state": "MERGED", "headRefName": "feat/f", "number": 1234}
        gh, gh_commands = self.gh_answers(merged_pr)
        with (gh,
              mock.patch.object(cli, "fleet_state", return_value=({"agents": []}, [host], {})),
              mock.patch.object(cli, "workspace_is_empty", return_value=None),
              mock.patch.object(cli.workspaces, "tear_down", side_effect=tear_down),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(cli.cleanup(["f", "--pr", "1234", "--repo", self.repo]), 0)

        self.assertEqual(gh_commands, [
            ["gh", "pr", "view", "1234", "--repo", self.REPO_KEY,
             "--json", "state,headRefName,number"],
        ])
        self.assertEqual(torn_down, [("001", landed)])
        report = json.loads(output.getvalue())
        self.assertEqual(report["removed"], ["001"])
        self.assertEqual(report["kept"], [])

    def test_cleanup_refuses_an_open_pr_removing_and_archiving_nothing(self):
        start = gitops.output(self.repo, "rev-parse", "master")
        self.push_branch("feat/f", "master", ("feature.txt", "feature side\n"))
        landed = self.remote_ref("feat/f")
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {
            "merged": {"tip": landed, "commit": landed},
            "placement": {"host": "builder", "workspace_id": "wks_1", "start": start},
        })

        open_pr = {"state": "OPEN", "headRefName": "feat/f", "number": 7}
        gh, _ = self.gh_answers(open_pr)
        with (gh,
              mock.patch.object(cli, "fleet_state") as fleet_state,
              self.assertRaisesRegex(cli.fleet.FleetError, "not merged or closed")):
            cli.cleanup(["f", "--pr", "7", "--repo", self.repo])

        fleet_state.assert_not_called()
        self.assertIn("placement", self.ticket_state())

    def test_cleanup_without_pr_or_abandon_is_a_usage_error(self):
        with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            cli.cleanup(["f", "--repo", self.repo])
        self.assertIn("one of the arguments --pr --abandon is required", error.getvalue())

    def test_cleanup_refuses_pr_and_abandon_together(self):
        with redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            cli.cleanup(["f", "--pr", "7", "--abandon", "--repo", self.repo])
        self.assertIn("not allowed with argument", error.getvalue())

    def test_abandon_cleans_up_without_a_pr_against_the_pushed_tip(self):
        start = gitops.output(self.repo, "rev-parse", "master")
        self.push_branch(self.WIP, "master", ("notes.txt", "unfinished\n"))
        pushed = self.remote_ref(self.WIP)
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {
            "placement": {"host": "builder", "workspace_id": "wks_1", "start": start},
        })
        host = mock.Mock(label="builder", online=True)
        torn_down = []

        def tear_down(host, key, feature, ticket_id, placement, tip):
            torn_down.append((ticket_id, tip))

        with (mock.patch.object(cli, "check_pr_finished") as pr_check,
              mock.patch.object(cli, "fleet_state", return_value=({"agents": []}, [host], {})),
              mock.patch.object(cli, "workspace_is_empty", return_value=None),
              mock.patch.object(cli.workspaces, "tear_down", side_effect=tear_down),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(cli.cleanup(["f", "--abandon", "--repo", self.repo]), 0)

        pr_check.assert_not_called()
        self.assertEqual(torn_down, [("001", pushed)])
        report = json.loads(output.getvalue())
        self.assertEqual(report["removed"], ["001"])
        self.assertEqual(report["kept"], [
            {"branch": self.WIP, "reason": "still on origin, never merged"},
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
            '# Merge a skipped ticket\n'
        )
        config = {"repos": {self.REPO_KEY: {"backend": "unavailable"}}}
        with (redirect_stdout(io.StringIO()),
              mock.patch.object(cli.fleet, "load_backends_config", return_value=config)):
            self.assertEqual(cli.merge(["f", "001", "--repo", self.repo,
                                        "--tickets", str(self.tickets)]), 0)
        self.assertEqual(self.ticket_state()["merged"]["tip"], tip)
        self.assertIsNone(self.remote_ref(self.WIP))

    def test_merge_uses_preserve_commits_from_the_configured_plan(self):
        backend = mock.create_autospec(cli.backends.TicketBackend, instance=True)
        metadata = {"id": "ENG-142", "status": "planned", "depends_on": [], "blockers": [],
                    "preserve_commits": True}
        backend.read_plan.return_value = ([(None, "Keep commits", metadata)], [])
        approved = "a" * 40
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "ENG-142",
                                    {"qa_passed": approved, "deslop_passed": approved})
        config = {"repos": {self.REPO_KEY: {"backend": "stub"}}}
        with (mock.patch.dict(cli.backends.BUILTINS, {"stub": lambda *_: backend}),
              mock.patch.object(cli.fleet, "load_backends_config", return_value=config),
              mock.patch.object(gitops, "merge_ticket", return_value={
                  "result": "merged", "tip": approved, "commit": approved}) as merge,
              redirect_stdout(io.StringIO())):
            self.assertEqual(cli.merge(["f", "ENG-142", "--repo", self.repo]), 0)

        backend.read_plan.assert_called_once_with(self.REPO_KEY, "f")
        merge.assert_called_once_with(Path(self.repo).resolve(), "f", "ENG-142",
                                      qa_commit=approved, deslop_commit=approved,
                                      preserve_commits=True, message=None, stacked_on=None)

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

    def stack_on_parent(self):
        """Push feat/parent, 40 lines and a new file past master, and stack f on it."""
        self.push_branch("feat/parent", "master", ("parent.txt", "parent side\n" * 40))
        cli.record_base(self.repo, "f", "feat/parent")

    def test_a_stacked_feature_starts_from_its_base_until_its_branch_exists(self):
        self.stack_on_parent()
        stacked_on = cli.stacked_on(self.REPO_KEY, "f")

        self.assertEqual(stacked_on, "feat/parent")
        self.assertEqual(gitops.feature_base(self.repo, "f", stacked_on), "feat/parent")
        self.push_branch("feat/f", "feat/parent", ("feature.txt", "feature side\n"))
        self.assertEqual(gitops.feature_base(self.repo, "f", stacked_on), "feat/f")

    def test_a_feature_without_a_recorded_base_uses_the_default_branch(self):
        # Features handed off before stacking existed have ticket state and nothing else.
        cli.fleet.save_ticket_state(self.REPO_KEY, "f", "001", {"agents": []})
        self.push_branch("feat/parent", "master", ("parent.txt", "parent side\n"))
        stacked_on = cli.stacked_on(self.REPO_KEY, "f")

        self.assertIsNone(stacked_on)
        self.assertEqual(gitops.feature_base(self.repo, "f", stacked_on), "master")
        self.push_branch(self.WIP, "master", ("a.txt", "a\n"))
        self.merge(stacked_on=stacked_on)
        self.assertEqual(gitops.output(self.repo, "rev-parse", "origin/feat/f^"),
                         self.remote_ref("master"))

    def test_merge_starts_a_stacked_feature_branch_from_its_base(self):
        self.stack_on_parent()
        self.push_branch(self.WIP, "feat/parent", ("a.txt", "a\n"))

        result = self.merge(stacked_on="feat/parent")

        self.assertEqual(result["result"], "merged")
        self.assertEqual(gitops.output(self.repo, "rev-parse", "origin/feat/f^"),
                         self.remote_ref("feat/parent"))
        log = gitops.output(self.repo, "log", "--format=%s", "origin/feat/parent..origin/feat/f")
        self.assertEqual(log, f"{self.WIP}: a.txt")

    def test_skip_counts_only_the_ticket_on_a_stacked_feature(self):
        self.push_branch("feat/parent", "master", ("parent.txt", "parent side\n" * 40))
        self.push_branch(self.WIP, "feat/parent", ("notes.txt", "ticket side\n"))
        # Counted from master, the parent's 40 lines and new file come along.
        with self.assertRaisesRegex(gitops.GitError, "found 42 changed lines"):
            self.gate("--skip-small")

        cli.record_base(self.repo, "f", "feat/parent")

        self.assertIn("skipped (2 changed lines)", self.gate("--skip-small"))

    def test_a_base_missing_from_origin_is_refused(self):
        self.push_branch(self.WIP, "master", ("a.txt", "a\n"))
        missing = "origin has no feat/gone for f to stack on"

        with self.assertRaisesRegex(gitops.GitError, missing):
            cli.record_base(self.repo, "f", "feat/gone")
        self.assertFalse(cli.fleet.feature_state_path(self.REPO_KEY, "f").exists())
        with self.assertRaisesRegex(gitops.GitError, missing):
            gitops.feature_base(self.repo, "f", "feat/gone")
        with self.assertRaisesRegex(gitops.GitError, missing):
            self.merge(stacked_on="feat/gone")
        self.assertIsNone(self.remote_ref("feat/f"))
        self.assertIsNotNone(self.remote_ref(self.WIP))

    def test_a_stacked_tickets_workspace_starts_from_the_base(self):
        self.stack_on_parent()
        builder = cli.hosts.Host(server_id=None, label="builder", online=True,
                                 agents_known=True, os="linux", max_heavy=2,
                                 reserve_for=None, is_self=True,
                                 tags={"os": "linux", "max_heavy": "2"})
        ticket = mock.Mock(id="001", os="any")
        workspace = cli.workspaces.Workspace("wks_1", "/work/f-001", "/work/f-001", "abc")
        with (mock.patch.object(cli, "fleet_state", return_value=({}, [builder], {})),
              mock.patch.object(cli.workspaces, "node_hook", return_value=None),
              mock.patch.object(cli.workspaces, "can_push", return_value=True),
              mock.patch.object(cli.workspaces, "set_up", return_value=workspace) as set_up):
            _, placement, _ = cli.place_ticket(self.repo, self.REPO_KEY, "f", ticket,
                                               "implementer", lambda label: {})

        # The hook's `--base`, or a plain worktree's start, comes from this argument.
        set_up.assert_called_once_with(builder, self.repo, self.REPO_KEY, "f", "001",
                                       "feat/parent", "f 001")
        self.assertEqual(placement["base"], "feat/parent")


class PrCheckTests(unittest.TestCase):
    """Which PRs cleanup's --pr check accepts, with gh stubbed out."""

    KEY = "example.invalid/test/repo"

    def check(self, returncode, pr):
        result = mock.Mock(returncode=returncode, stdout=json.dumps(pr))
        with mock.patch.object(cli.subprocess, "run", return_value=result) as gh:
            cli.check_pr_finished("/repo", self.KEY, "f", 7)
        gh.assert_called_once_with(
            ["gh", "pr", "view", "7", "--repo", self.KEY,
             "--json", "state,headRefName,number"],
            cwd="/repo", capture_output=True, text=True)

    def test_a_merged_or_closed_pr_for_the_feature_branch_passes(self):
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                self.check(0, {"state": state, "headRefName": "feat/f", "number": 7})

    def test_an_open_or_missing_pr_refuses(self):
        for returncode, pr in ((0, {"state": "OPEN", "headRefName": "feat/f", "number": 7}),
                               (1, {})):
            with self.subTest(pr=pr), self.assertRaisesRegex(
                    cli.fleet.FleetError, "nothing cleaned up"):
                self.check(returncode, pr)

    def test_a_pr_for_another_branch_refuses(self):
        pr = {"state": "MERGED", "headRefName": "feat/other-feature", "number": 7}
        with self.assertRaisesRegex(cli.fleet.FleetError, "not feat/f"):
            self.check(0, pr)


if __name__ == "__main__":
    unittest.main()
