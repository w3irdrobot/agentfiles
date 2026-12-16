"""Workspace hooks against real Git, with examples/capstan-workspace-hook.sh as the hook.

Paseo is the only stand-in: scripts meant for a host's terminal run in a local
bash, and opening or archiving a Paseo workspace is recorded.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "capstan/lib"))
import fleet  # noqa: E402
import gitops  # noqa: E402
import hosts  # noqa: E402
import workspaces  # noqa: E402


EXAMPLE_HOOK = ROOT / "examples/capstan-workspace-hook.sh"
REPO_KEY = "example.invalid/test/repo"
WIP = "wip/f/001"
ISOLATED_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def host(is_self=True):
    return hosts.Host(server_id="server", label="node", online=True, agents_known=True,
                      os="linux", max_heavy=2, reserve_for=None, is_self=is_self,
                      tags={"checkout_root": "/unused"})


def run_in_local_bash(host, cwd, script):
    result = subprocess.run(["bash", "-c", script], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise fleet.FleetError(result.stderr)
    return result.stdout.strip()


class HookWorkspaceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name).resolve()
        self.repo = str(self.scratch / "repo")
        self.hooks_path = self.scratch / "workspaces.yaml"
        self.paseo_calls = []
        self.patch(mock.patch.dict(os.environ, {
            **ISOLATED_GIT,
            "EXAMPLE_CLONE": self.repo,
            "EXAMPLE_WORKSPACES": str(self.scratch / "workspaces"),
        }))
        self.patch(mock.patch.object(fleet, "WORKSPACE_HOOKS_PATH", self.hooks_path))
        self.patch(mock.patch.object(workspaces, "run_on", run_in_local_bash))
        self.patch(mock.patch.object(fleet, "paseo", self.paseo))

        origin = str(self.scratch / "origin.git")
        gitops.git(self.scratch, "init", "--quiet", "--bare", "-b", "master", origin)
        gitops.git(self.scratch, "clone", "--quiet", origin, self.repo)
        # The example hook writes a `.env`. The test repo stands in for both
        # ignore sources at once: the project's own build directories, and the
        # key-like files a node's global gitignore covers.
        Path(self.repo, ".gitignore").write_text(".env*\n*.pem\ntarget/\nnode_modules/\n")
        gitops.git(self.repo, "add", ".gitignore")
        gitops.git(self.repo, "commit", "--quiet", "-m", "base")
        gitops.git(self.repo, "push", "--quiet", "origin", "master")
        self.base_commit = gitops.output(self.repo, "rev-parse", "HEAD")
        self.use_hook(f"{EXAMPLE_HOOK} set-up", f"{EXAMPLE_HOOK} tear-down")

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def paseo(self, command, *args, prompt=None):
        self.paseo_calls.append((command, *args))
        return {"workspaceId": "workspace-1"}

    def use_hook(self, set_up, tear_down):
        self.hooks_path.write_text(
            f"{REPO_KEY}:\n"
            f"  clone: {self.repo}\n"
            f"  set_up: {set_up}\n"
            f"  tear_down: {tear_down}\n")

    def set_up(self):
        return workspaces.set_up(host(), self.repo, REPO_KEY, "f", "001", "master", "f 001")

    def tear_down(self, workspace):
        placement = {"workspace_id": workspace.id, "directory": workspace.directory,
                     "checkout": workspace.checkout, "hook_files": workspace.hook_files}
        return workspaces.tear_down(host(), REPO_KEY, "f", "001", placement, workspace.start)

    def test_set_up_opens_the_hooks_folder_with_the_branch_at_origins_base(self):
        workspace = self.set_up()

        directory = str(self.scratch / "workspaces/f-001")
        self.assertEqual((workspace.directory, workspace.checkout, workspace.start),
                         (directory, f"{directory}/repo", self.base_commit))
        self.assertEqual(gitops.output(workspace.checkout, "symbolic-ref", "--short", "HEAD"),
                         WIP)
        self.assertEqual(gitops.output(workspace.checkout, "rev-parse", "HEAD"),
                         self.base_commit)
        self.assertEqual(self.paseo_calls,
                         [("directory", "--path", directory, "--title", "f 001")])

    def test_tear_down_removes_the_folder_and_branch_despite_the_hooks_own_env_file(self):
        workspace = self.set_up()
        self.assertEqual(workspace.hook_files, [".env"])

        self.assertIsNone(self.tear_down(workspace))

        self.assertFalse(Path(workspace.directory).exists())
        self.assertFalse(gitops.ref_exists(self.repo, f"refs/heads/{WIP}"))
        self.assertEqual(self.paseo_calls[-1],
                         ("archive-workspace", "--workspace", "workspace-1"))

    def test_uncommitted_work_keeps_the_workspace(self):
        workspace = self.set_up()
        Path(workspace.checkout, "notes.txt").write_text("not committed\n")

        self.assertEqual(self.tear_down(workspace), f"{workspace.checkout} on node is dirty")
        self.assertTrue(Path(workspace.checkout, "notes.txt").exists())

    def test_a_local_file_added_after_set_up_keeps_the_workspace(self):
        workspace = self.set_up()
        Path(workspace.checkout, ".env.local").write_text("TOKEN=from-a-worker\n")

        self.assertEqual(self.tear_down(workspace),
                         f"{workspace.checkout} on node is local files")
        self.assertTrue(Path(workspace.checkout, ".env.local").exists())

    def test_local_files_under_build_directories_leave_the_workspace_clean(self):
        workspace = self.set_up()
        for path in ("target/debug/approval-key.pem", "node_modules/pkg/key.pem",
                     "vendor/node_modules/pkg/key.pem"):
            Path(workspace.checkout, path).parent.mkdir(parents=True, exist_ok=True)
            Path(workspace.checkout, path).write_text("public key copy\n")

        self.assertIsNone(self.tear_down(workspace))
        self.assertFalse(Path(workspace.directory).exists())

    def test_local_files_outside_build_directories_still_keep_the_workspace(self):
        workspace = self.set_up()
        for path in ("approval-key.pem", "keys/approval-key.pem", "deploy/.env"):
            Path(workspace.checkout, path).parent.mkdir(parents=True, exist_ok=True)
            Path(workspace.checkout, path).write_text("private\n")

        self.assertEqual(self.tear_down(workspace),
                         f"{workspace.checkout} on node is local files")
        self.assertTrue(Path(workspace.checkout, "approval-key.pem").exists())

    def test_a_directory_whose_name_only_contains_target_still_keeps_the_workspace(self):
        workspace = self.set_up()
        key = Path(workspace.checkout, "src/target_config/key.pem")
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text("private\n")

        self.assertEqual(self.tear_down(workspace),
                         f"{workspace.checkout} on node is local files")
        self.assertTrue(key.exists())

    def test_the_hooks_snapshot_skips_files_under_build_directories(self):
        workspace = self.set_up()
        build_output = Path(workspace.checkout, "target/debug/approval-key.pem")
        build_output.parent.mkdir(parents=True, exist_ok=True)
        build_output.write_text("public key copy\n")

        self.assertEqual(workspaces.local_files_in(workspace.checkout), [".env"])

    def test_a_failed_tear_down_command_keeps_the_workspace_and_says_why(self):
        workspace = self.set_up()
        Path(workspace.directory, "left-by-a-worker.txt").write_text("outside the checkout\n")

        reason = self.tear_down(workspace)

        self.assertIn("Directory not empty", reason)
        self.assertTrue(Path(workspace.directory, "left-by-a-worker.txt").exists())
        self.assertNotIn("archive-workspace", [call[0] for call in self.paseo_calls])

    def test_a_failed_set_up_command_stops_the_dispatch_with_what_it_said(self):
        self.set_up()

        with self.assertRaisesRegex(fleet.FleetError, "f-001 already exists"):
            self.set_up()

    def test_a_checkout_off_the_expected_branch_is_refused_before_paseo_opens_it(self):
        wrong_hook = self.scratch / "wrong-hook"
        # Reports the clone itself, which is on master rather than the wip branch.
        wrong_hook.write_text(
            "#!/bin/sh\n"
            f"printf '{{\"directory\": \"%s\", \"checkout\": \"%s\"}}' "
            f"{self.scratch} {self.repo}\n")
        wrong_hook.chmod(0o755)
        self.use_hook(wrong_hook, wrong_hook)

        with self.assertRaisesRegex(fleet.FleetError, f"couldn't confirm .* on {WIP}"):
            self.set_up()
        self.assertEqual(self.paseo_calls, [])

    def test_push_access_is_asked_in_the_hooks_clone(self):
        with mock.patch.object(workspaces, "run_on", return_value="yes") as run_on:
            self.assertTrue(workspaces.can_push(host(), REPO_KEY))

        script = run_on.call_args.args[2]
        self.assertIn(f"git -C {self.repo} push --dry-run", script)
        self.assertNotIn("gh repo clone", script)

    def test_a_repo_without_a_hook_gets_a_plain_worktree(self):
        with mock.patch.object(workspaces, "plain_worktree") as plain_worktree:
            workspaces.set_up(host(), self.repo, "example.invalid/test/other", "f", "001",
                              "master", "f 001")

        plain_worktree.assert_called_once()

    def test_another_host_gets_a_plain_worktree_since_hooks_only_run_here(self):
        with mock.patch.object(workspaces, "plain_worktree") as plain_worktree:
            workspaces.set_up(host(is_self=False), self.repo, REPO_KEY, "f", "001",
                              "master", "f 001")

        plain_worktree.assert_called_once()


class HookConfigTests(unittest.TestCase):
    def test_a_command_line_is_split_and_its_home_expanded(self):
        hooks = {REPO_KEY: {"clone": "~/repos/repo", "set_up": "~/hooks/repo set-up",
                            "tear_down": "'/opt/my hooks/x'"}}

        hook = workspaces.hook_from_config(hooks, REPO_KEY)

        home = Path.home()
        self.assertEqual(hook, workspaces.Hook(clone=str(home / "repos/repo"),
                                               set_up=[str(home / "hooks/repo"), "set-up"],
                                               tear_down=["/opt/my hooks/x"]))

    def test_an_entry_missing_a_setting_is_refused(self):
        hooks = {REPO_KEY: {"clone": "/repos/repo", "set_up": "hook set-up"}}

        with self.assertRaisesRegex(fleet.FleetError, "needs tear_down"):
            workspaces.hook_from_config(hooks, REPO_KEY)


class RunOnTests(unittest.TestCase):
    def test_run_on_passes_a_timeout_to_paseo(self):
        with mock.patch.object(workspaces.fleet, "paseo",
                               return_value={"exitCode": 0, "output": "ok"}) as paseo:
            output = workspaces.run_on(host(), "/tmp", "true", timeout=2.5)

        self.assertEqual(output, "ok")
        paseo.assert_called_once_with(
            "run", "--cwd", "/tmp", "--script", "true", timeout=2.5)


class HookReplyTests(unittest.TestCase):
    def test_reads_the_folder_and_the_checkout_inside_it(self):
        reply = '{"directory": "/work/f-001/", "checkout": "/work/f-001/repo"}\n'

        self.assertEqual(workspaces.hook_reply(["hook"], reply),
                         ("/work/f-001", "/work/f-001/repo"))

    def test_output_that_isnt_the_json_reply_is_refused(self):
        for stdout in ("created /work/f-001\n", '{"directory": "/work/f-001"}',
                       '{"directory": "f-001", "checkout": "f-001/repo"}'):
            with self.subTest(stdout=stdout):
                with self.assertRaisesRegex(fleet.FleetError, "must print one JSON object"):
                    workspaces.hook_reply(["hook"], stdout)

    def test_a_checkout_outside_the_folder_is_refused(self):
        reply = '{"directory": "/work/f-001", "checkout": "/work/f-0012/repo"}'

        with self.assertRaisesRegex(fleet.FleetError, "outside its workspace"):
            workspaces.hook_reply(["hook"], reply)


if __name__ == "__main__":
    unittest.main()
