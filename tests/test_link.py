"""link.py's links, stale-link cleanup, conflict reports, and capstan-sync's pull rule."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("link", ROOT / "link.py")
link = importlib.util.module_from_spec(spec)
spec.loader.exec_module(link)

# The rehearsal home stands in for the real one, so none of the runner's own
# tool locations apply.
CLEAN_ENVIRONMENT = {key: value for key, value in os.environ.items()
                     if key not in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME")}


def run(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        environment = patch.dict(os.environ, CLEAN_ENVIRONMENT, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def link(self, capstan=True, keel=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            link.link_all(self.home, ("maple", "claude"), capstan=capstan, keel=keel)
        return output.getvalue()

    def test_capstan_commands_and_the_global_gitignore_are_linked(self):
        self.link()

        bin_dir = self.home / ".local/bin"
        commands = sorted(path.name for path in bin_dir.iterdir())
        self.assertIn("capstan-merge", commands)
        self.assertIn("capstan-sync", commands)
        self.assertNotIn("capstan-command", commands)
        self.assertTrue((bin_dir / "capstan-merge").samefile(ROOT / "capstan/bin/capstan-merge"))
        self.assertTrue((bin_dir / "capstan-sync").samefile(ROOT / "link.py"))
        self.assertTrue((self.home / ".config/git/ignore").samefile(ROOT / "git/ignore"))

    def test_a_second_run_changes_nothing(self):
        self.link()

        second = self.link().splitlines()

        self.assertTrue(second)
        self.assertTrue(all(line.startswith("Already linked: ") for line in second), second)

    def test_a_capstan_command_removed_from_the_checkout_is_unlinked(self):
        self.link()
        stale = self.home / ".local/bin/capstan-retired"
        stale.symlink_to(os.path.relpath(ROOT / "capstan/bin/capstan-retired",
                                         stale.parent))

        output = self.link()

        self.assertFalse(os.path.lexists(stale))
        self.assertIn(f"Removed stale link: {stale}", output.splitlines())

    def test_a_skill_removed_from_the_checkout_is_unlinked(self):
        self.link()
        shared = self.home / ".agents/skills/retired-skill"
        claude = self.home / ".claude/skills/retired-skill"
        for stale in (shared, claude):
            stale.symlink_to(os.path.relpath(ROOT / "skills/retired-skill", stale.parent),
                             target_is_directory=True)

        self.link()

        self.assertFalse(os.path.lexists(shared))
        self.assertFalse(os.path.lexists(claude))

    def test_stale_links_for_tools_not_selected_are_left_alone(self):
        self.link()
        stale = self.home / ".config/opencode/skills/retired-skill"
        stale.parent.mkdir(parents=True)
        stale.symlink_to(os.path.relpath(ROOT / "skills/retired-skill", stale.parent),
                         target_is_directory=True)

        self.link()

        self.assertTrue(os.path.lexists(stale))

    def test_stale_cleanup_leaves_foreign_links_and_files_alone(self):
        self.link()
        bin_dir = self.home / ".local/bin"
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        foreign_target = outside / "capstan-retired"
        foreign_target.write_text("#!/bin/sh\n")
        foreign = bin_dir / "capstan-retired"
        foreign.symlink_to(foreign_target)
        alias = bin_dir / "capstan-alias"
        alias.symlink_to(os.path.relpath(ROOT / "capstan/bin/capstan-merge", bin_dir))
        other_tool = bin_dir / "other-tool"
        other_tool.symlink_to(os.path.relpath(ROOT / "capstan/bin/capstan-merge", bin_dir))
        regular = bin_dir / "capstan-notes"
        regular.write_text("mine\n")

        self.link()

        self.assertTrue(os.path.lexists(foreign))
        self.assertTrue(os.path.lexists(alias))
        self.assertTrue(os.path.lexists(other_tool))
        self.assertEqual(regular.read_text(), "mine\n")

    def test_a_dry_run_reports_stale_links_without_removing_them(self):
        self.link()
        stale = self.home / ".local/bin/capstan-retired"
        stale.symlink_to(os.path.relpath(ROOT / "capstan/bin/capstan-retired",
                                         stale.parent))
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            link.link_all(self.home, ("maple", "claude"), capstan=True, dry_run=True)

        self.assertTrue(os.path.lexists(stale))
        self.assertIn(f"Would remove stale link: {stale}", output.getvalue().splitlines())

    def test_capstan_commands_are_left_out_unless_asked(self):
        self.link(capstan=False)

        self.assertFalse((self.home / ".local/bin").exists())

    def test_keel_is_linked_when_asked(self):
        self.link(capstan=False, keel=True)

        commands = sorted(path.name for path in (self.home / ".local/bin").iterdir())
        self.assertEqual(commands, ["keel"])
        self.assertTrue((self.home / ".local/bin/keel").samefile(ROOT / "keel/bin/keel"))

    def test_a_second_keel_run_changes_nothing(self):
        self.link(keel=True)

        second = self.link(keel=True).splitlines()

        self.assertIn(f"Already linked: {self.home / '.local/bin/keel'}", second)
        self.assertTrue(all(line.startswith("Already linked: ") for line in second), second)

    def test_a_keel_command_removed_from_the_checkout_is_unlinked(self):
        self.link(capstan=False, keel=True)
        stale = self.home / ".local/bin/keel-retired"
        stale.symlink_to(os.path.relpath(ROOT / "keel/bin/keel-retired", stale.parent))

        output = self.link(capstan=False, keel=True)

        self.assertFalse(os.path.lexists(stale))
        self.assertIn(f"Removed stale link: {stale}", output.splitlines())

    def test_an_existing_keel_command_is_a_conflict(self):
        keel = self.home / ".local/bin/keel"
        keel.parent.mkdir(parents=True)
        keel.write_text("#!/bin/sh\n")

        with self.assertRaisesRegex(ValueError, "Conflict: .*/.local/bin/keel"):
            self.link(capstan=False, keel=True)
        self.assertEqual(keel.read_text(), "#!/bin/sh\n")

    def test_an_existing_global_gitignore_is_a_conflict(self):
        ignore = self.home / ".config/git/ignore"
        ignore.parent.mkdir(parents=True)
        ignore.write_text("*.log\n")

        with self.assertRaisesRegex(ValueError, "Conflict: .*git/ignore"):
            self.link()
        self.assertEqual(ignore.read_text(), "*.log\n")

    def test_a_configured_excludes_file_is_a_conflict(self):
        (self.home / ".gitconfig").write_text("[core]\n\texcludesFile = ~/.gitignore\n")

        with self.assertRaisesRegex(ValueError, "core.excludesFile"):
            self.link()
        self.assertFalse((self.home / ".config/git/ignore").exists())

    def test_an_excludes_file_set_through_an_include_is_a_conflict(self):
        (self.home / "extra.gitconfig").write_text("[core]\n\texcludesFile = ~/.gitignore\n")
        (self.home / ".gitconfig").write_text(f"[include]\n\tpath = {self.home}/extra.gitconfig\n")

        with self.assertRaisesRegex(ValueError, "core.excludesFile"):
            self.link()

    def test_an_excludes_file_in_the_system_config_is_a_conflict(self):
        system = self.home / "system.gitconfig"
        system.write_text("[core]\n\texcludesFile = /etc/gitignore\n")

        with patch.dict(os.environ, {"GIT_CONFIG_SYSTEM": str(system)}):
            with self.assertRaisesRegex(ValueError, "system config"):
                self.link()

    def test_sync_relinks_only_the_tools_already_linked_here(self):
        self.link()

        self.assertEqual(link.linked_tools(self.home), ("maple", "claude"))

    def test_antigravity_links_instructions_and_skills(self):
        with contextlib.redirect_stdout(io.StringIO()):
            link.link_all(self.home, ("antigravity",))

        self.assertTrue((self.home / ".gemini/config/AGENTS.md").samefile(ROOT / "instructions/AGENTS.md"))
        skill = sorted(path.name for path in (ROOT / "skills").iterdir() if (path / "SKILL.md").is_file())[0]
        self.assertTrue((self.home / ".gemini/config/skills" / skill).samefile(ROOT / "skills" / skill))
        self.assertEqual(link.linked_tools(self.home), ("maple", "antigravity"))


class PullTests(unittest.TestCase):
    """capstan-sync --pull against a real origin and clone."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.origin, self.clone, self.other = base / "origin.git", base / "clone", base / "other"
        run("git", "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin),
            cwd=base)
        for checkout in (self.clone, self.other):
            run("git", "clone", "--quiet", str(self.origin), str(checkout), cwd=base)
            run("git", "config", "user.email", "test@example.com", cwd=checkout)
            run("git", "config", "user.name", "Test", cwd=checkout)
            run("git", "config", "commit.gpgsign", "false", cwd=checkout)
            run("git", "checkout", "--quiet", "-B", "main", cwd=checkout)
        self.commit(self.other, "first")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)
        run("git", "pull", "--quiet", "origin", "main", cwd=self.clone)
        root = patch.object(link, "ROOT", self.clone)
        root.start()
        self.addCleanup(root.stop)

    def commit(self, checkout, name):
        (checkout / name).write_text(name)
        run("git", "add", name, cwd=checkout)
        run("git", "commit", "--quiet", "-m", name, cwd=checkout)

    def head(self, checkout):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=checkout, check=True,
                              capture_output=True, text=True).stdout.strip()

    def pull(self, rev=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return link.pull(rev)

    def test_a_clean_checkout_fast_forwards(self):
        self.commit(self.other, "second")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)

        self.assertTrue(self.pull()[1])
        self.assertEqual(self.head(self.clone), self.head(self.other))

    def test_a_dirty_checkout_is_refused_and_left_alone(self):
        self.commit(self.other, "second")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)
        before = self.head(self.clone)
        (self.clone / "local-note").write_text("mine")

        with self.assertRaisesRegex(ValueError, "local changes"):
            self.pull()
        self.assertEqual(self.head(self.clone), before)
        self.assertEqual((self.clone / "local-note").read_text(), "mine")

    def test_a_diverged_checkout_is_refused(self):
        self.commit(self.other, "theirs")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)
        self.commit(self.clone, "mine")
        before = self.head(self.clone)

        with self.assertRaisesRegex(ValueError, "can't fast-forward"):
            self.pull()
        self.assertEqual(self.head(self.clone), before)

    def test_a_pinned_rev_stops_short_of_origin(self):
        self.commit(self.other, "second")
        pinned = self.head(self.other)
        self.commit(self.other, "third")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)

        self.pull(pinned)

        self.assertEqual(self.head(self.clone), pinned)

    def test_an_ignored_local_file_is_not_overwritten(self):
        (self.clone / ".git/info/exclude").write_text("notes\n")
        (self.clone / "notes").write_text("mine")
        self.commit(self.other, "notes")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)

        with self.assertRaisesRegex(ValueError, "can't fast-forward"):
            self.pull()
        self.assertEqual((self.clone / "notes").read_text(), "mine")

    def test_a_pin_behind_the_checkout_is_refused(self):
        pinned = self.head(self.clone)
        self.commit(self.other, "second")
        run("git", "push", "--quiet", "origin", "main", cwd=self.other)
        self.pull()

        with self.assertRaisesRegex(ValueError, "ahead of it"):
            self.pull(pinned)

    def test_a_main_gone_from_origin_is_refused(self):
        self.commit(self.other, "second")
        run("git", "push", "--quiet", "origin", "main:trunk", cwd=self.other)
        run("git", "symbolic-ref", "HEAD", "refs/heads/trunk", cwd=self.origin)
        run("git", "push", "--quiet", "origin", "--delete", "main", cwd=self.other)

        with self.assertRaisesRegex(ValueError, "fetch failed"):
            self.pull()

    def test_a_pin_off_main_is_refused(self):
        run("git", "checkout", "--quiet", "-b", "candidate", cwd=self.other)
        self.commit(self.other, "candidate")
        run("git", "push", "--quiet", "origin", "candidate", cwd=self.other)
        run("git", "fetch", "--quiet", "origin", cwd=self.clone)

        with self.assertRaisesRegex(ValueError, "isn't on origin's main"):
            self.pull(self.head(self.other))

    def test_another_branch_is_refused(self):
        run("git", "checkout", "--quiet", "-b", "topic", cwd=self.clone)

        with self.assertRaisesRegex(ValueError, "not main"):
            self.pull()


if __name__ == "__main__":
    unittest.main()
