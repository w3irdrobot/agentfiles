"""What capstan-handoff tells Hamster about where the target repository is."""

from contextlib import chdir, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "capstan/lib"))
import cli  # noqa: E402
import gitops  # noqa: E402


class HandoffTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name).resolve()
        self.repo = self.folder / "repo"
        (self.repo / "docs/designs/f").mkdir(parents=True)
        gitops.git(self.folder, "init", "--quiet", str(self.repo))
        self.launches = []
        patches = (
            mock.patch.dict(os.environ, {"PASEO_WORKSPACE_ID": "workspace-1"}),
            mock.patch.object(cli.fleet, "paseo", self.launch),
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

    def test_from_the_checkout_hamster_gets_the_repo_and_its_docs(self):
        prompt = self.handoff(self.repo)

        self.assertIn(f"checked out at {self.repo}.", prompt)
        self.assertIn(f"in {self.repo}/docs/designs/f.", prompt)
        self.assertNotIn("--repo", prompt)

    def test_from_another_folder_hamster_is_told_to_pass_the_repo(self):
        prompt = self.handoff(self.folder, "--repo", "repo", "--docs", "docs/designs/f")

        self.assertIn(f"in {self.repo}/docs/designs/f.", prompt)
        self.assertIn(f"pass `--repo {self.repo}`", prompt)

    def test_docs_that_arent_in_the_repository_are_refused(self):
        with self.assertRaisesRegex(cli.fleet.FleetError, "isn't a directory"):
            self.handoff(self.folder, "--repo", "repo", "--docs", "repo/docs/designs/f")
        self.assertEqual(self.launches, [])


if __name__ == "__main__":
    unittest.main()
