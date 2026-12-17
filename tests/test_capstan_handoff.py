"""What capstan-handoff tells Hamster about where the target repository is."""

from contextlib import chdir, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "capstan/lib"))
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
REPO_FILES_CLOSE_OUT = "Retire the tickets in the repository at close-out."
EXTERNAL_CLOSE_OUT = (
    "Close the feature through its ticket backend with `capstan-ticket close`."
)


class HandoffTests(unittest.TestCase):
    KEY = "example.invalid/test/repo"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name).resolve()
        self.repo = self.folder / "repo"
        (self.repo / "docs/designs/f").mkdir(parents=True)
        gitops.git(self.folder, "init", "--quiet", str(self.repo))
        self.config = {}
        self.launches = []
        patches = (
            mock.patch.dict(os.environ, {"PASEO_WORKSPACE_ID": "workspace-1", **ISOLATED_GIT}),
            mock.patch.object(cli.fleet, "paseo", self.launch),
            mock.patch.object(cli.fleet, "load_backends_config", return_value=self.config),
            mock.patch.object(cli.fleet, "STATE_ROOT", self.folder / "state"),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def launch(self, command, *args, prompt=None):
        self.launches.append(prompt)
        return {"agentId": "agent-1"}

    def handoff(self, cwd, *options):
        with chdir(cwd), redirect_stdout(io.StringIO()):
            cli.handoff(["f", *options])
        return self.launches[-1]

    def push_parent_feature(self):
        """Give the repo a local origin, as KEY, holding feat/parent."""
        origin = self.folder / "origin.git"
        gitops.git(self.folder, "init", "--quiet", "--bare", str(origin))
        gitops.git(self.repo, "remote", "add", "origin", f"https://{self.KEY}.git")
        gitops.git(self.repo, "config", f"url.{origin}.insteadOf", f"https://{self.KEY}.git")
        gitops.git(self.repo, "commit", "--quiet", "--allow-empty", "-m", "Parent feature")
        gitops.git(self.repo, "push", "--quiet", "origin", "HEAD:refs/heads/feat/parent")

    def test_base_is_saved_for_hamster_and_named_in_its_prompt(self):
        self.push_parent_feature()

        prompt = self.handoff(self.repo, "--docs", "docs/designs/f", "--base", "feat/parent")

        self.assertEqual(cli.fleet.load_feature_state(self.KEY, "f"), {"base": "feat/parent"})
        self.assertEqual(cli.stacked_on(self.KEY, "f"), "feat/parent")
        self.assertIn("The feature stacks on `feat/parent`", prompt)

    def test_a_base_missing_from_origin_stops_the_handoff(self):
        self.push_parent_feature()

        with self.assertRaisesRegex(gitops.GitError, "origin has no feat/gone for f to stack on"):
            self.handoff(self.repo, "--docs", "docs/designs/f", "--base", "feat/gone")
        self.assertEqual(self.launches, [])
        self.assertFalse(cli.fleet.feature_state_path(self.KEY, "f").exists())

    def test_without_a_base_nothing_is_saved_or_said(self):
        prompt = self.handoff(self.repo, "--docs", "docs/designs/f")

        self.assertFalse(cli.fleet.feature_state_path(self.KEY, "f").exists())
        self.assertIsNone(cli.stacked_on(self.KEY, "f"))
        self.assertNotIn("stacks on", prompt)

    def test_from_the_checkout_hamster_gets_the_repo_and_its_docs(self):
        prompt = self.handoff(self.repo)

        self.assertIn(f"checked out at {self.repo}.", prompt)
        self.assertIn(f"in {self.repo}/docs/designs/f.", prompt)
        self.assertIn(REPO_FILES_CLOSE_OUT, prompt)
        self.assertNotIn("--repo", prompt)

    def test_from_another_folder_hamster_is_told_to_pass_the_repo(self):
        gitops.git(self.repo, "remote", "add", "origin", f"https://{self.KEY}.git")
        self.config["repos"] = {self.KEY: {"backend": "unavailable"}}
        prompt = self.handoff(self.folder, "--repo", "repo", "--docs", "docs/designs/f")

        self.assertIn(f"in {self.repo}/docs/designs/f.", prompt)
        self.assertIn(f"pass `--repo {self.repo}`", prompt)

    def test_docs_that_arent_in_the_repository_are_refused(self):
        with self.assertRaisesRegex(cli.fleet.FleetError, "isn't a directory"):
            self.handoff(self.folder, "--repo", "repo", "--docs", "repo/docs/designs/f")
        self.assertEqual(self.launches, [])

    def test_external_docs_reference_is_rendered_without_a_local_directory(self):
        gitops.git(self.repo, "remote", "add", "origin", f"https://{self.KEY}.git")
        self.config["repos"] = {self.KEY: {"backend": "stub"}}
        backend = mock.create_autospec(cli.backends.TicketBackend, instance=True)
        backend.retires_in_repo = False
        backend.docs_ref.return_value = "the Personal Space"
        with mock.patch.dict(cli.backends.BUILTINS, {"stub": lambda *_: backend}):
            prompt = self.handoff(self.repo)

        backend.docs_ref.assert_called_once_with(self.KEY, "f")
        self.assertIn("Its design and tickets are in the Personal Space.", prompt)
        self.assertIn(EXTERNAL_CLOSE_OUT, prompt)

    def test_close_out_sentences_are_the_ones_the_hamster_skill_quotes(self):
        repo_files = cli.hamster_prompt(
            "f", self.repo, self.repo / "docs/designs/f",
            starts_in_repo=True, retires_in_repo=True)
        external = cli.hamster_prompt(
            "f", self.repo, "the Personal Space",
            starts_in_repo=True, retires_in_repo=False)

        self.assertIn(REPO_FILES_CLOSE_OUT, repo_files)
        self.assertNotIn("Close the feature through its ticket backend", repo_files)
        self.assertIn(EXTERNAL_CLOSE_OUT, external)
        self.assertNotIn("Retire the tickets in the repository", external)

        skill = (ROOT / "skills/capstan-hamster/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(REPO_FILES_CLOSE_OUT, skill)
        self.assertIn(EXTERNAL_CLOSE_OUT, skill)


if __name__ == "__main__":
    unittest.main()
