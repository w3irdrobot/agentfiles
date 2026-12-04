"""capstan-merge against real Git: a throwaway clone with a local bare origin."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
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
    def setUp(self):
        patcher = mock.patch.dict(os.environ, ISOLATED_GIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)

        origin, self.repo = f"{scratch.name}/origin.git", f"{scratch.name}/repo"
        gitops.git(scratch.name, "init", "--quiet", "--bare", "-b", "master", origin)
        gitops.git(scratch.name, "clone", "--quiet", origin, self.repo)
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
