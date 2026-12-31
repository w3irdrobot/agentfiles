"""Tests for the keel-check skill and its read-only node inspection script."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills/keel-check"
INSPECT_SCRIPT = SKILL_DIR / "scripts/inspect_node.py"
QUICK_VALIDATE = ROOT / "skills/skill-creator/scripts/quick_validate.py"

spec = importlib.util.spec_from_file_location("inspect_node", INSPECT_SCRIPT)
inspect_node = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inspect_node)


def run(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def make_agentfiles_repo(base, with_origin=True):
    """Create a realistic agentfiles checkout (and optional bare origin)."""
    checkout = base / "projects/github.com/w3irdrobot/agentfiles"
    origin = base / "origin.git"

    if with_origin:
        run("git", "init", "--quiet", "--bare", "--initial-branch=main", str(origin), cwd=base)
        run("git", "clone", "--quiet", str(origin), str(checkout), cwd=base)
    else:
        checkout.mkdir(parents=True)
        run("git", "init", "--quiet", "--initial-branch=main", str(checkout), cwd=base)

    run("git", "config", "user.email", "test@example.com", cwd=checkout)
    run("git", "config", "user.name", "Test", cwd=checkout)
    run("git", "config", "commit.gpgsign", "false", cwd=checkout)
    run("git", "checkout", "--quiet", "-B", "main", cwd=checkout)

    (checkout / "instructions").mkdir(parents=True, exist_ok=True)
    (checkout / "instructions/AGENTS.md").write_text("# Shared agent instructions\n", encoding="utf-8")
    for skill_name in ("keel-check", "rust-conventions"):
        skill_dir = checkout / "skills" / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {skill_name}\ndescription: test\n---\n",
            encoding="utf-8",
        )

    run("git", "add", ".", cwd=checkout)
    run("git", "commit", "--quiet", "-m", "initial", cwd=checkout)
    if with_origin:
        run("git", "push", "--quiet", "origin", "main", cwd=checkout)

    return checkout, origin


def write_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SkillValidationTests(unittest.TestCase):
    def test_keel_check_skill_passes_quick_validate(self):
        proc = subprocess.run(
            [sys.executable, str(QUICK_VALIDATE), str(SKILL_DIR)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class InspectNodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()

    def test_healthy_node_reports_links_skills_mcps_hindsight_and_backends(self):
        checkout, _ = make_agentfiles_repo(self.home)

        for rel in (
            ".agents/AGENTS.md",
            ".claude/CLAUDE.md",
            ".codex/AGENTS.md",
            ".gemini/config/AGENTS.md",
        ):
            dest = self.home / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(checkout / "instructions/AGENTS.md")

        for rel_dir in (".agents/skills", ".claude/skills", ".gemini/config/skills"):
            skill_dir = self.home / rel_dir
            skill_dir.mkdir(parents=True, exist_ok=True)
            for name in ("keel-check", "rust-conventions"):
                (skill_dir / name).symlink_to(checkout / "skills" / name, target_is_directory=True)

        # Extra non-agentfiles skill installed in ~/.agents/skills
        extra_skill = self.home / ".agents/skills/hindsight-coding-agent"
        extra_skill.mkdir(parents=True)
        (extra_skill / "SKILL.md").write_text("---\nname: hindsight-coding-agent\n---\n", encoding="utf-8")

        write_file(self.home / ".config/agent-config/node.md", "# node\n")
        write_file(
            self.home / ".paseo/config.json",
            json.dumps({
                "daemon": {"auth": {"password": "super-secret-password-hash"}},
                "agents": {
                    "providers": {
                        "claude": {"command": ["/home/agent/.local/bin/claude"]},
                        "codex": {"command": ["/home/agent/.local/bin/codex"], "enabled": True},
                        "antigravity": {"enabled": True},
                        "maple": {"extends": "acp", "command": ["/home/agent/.local/bin/maple-agent", "acp"]},
                        "opencode": {"enabled": False},
                    }
                },
            }),
        )
        write_file(
            self.home / ".claude.json",
            json.dumps({"mcpServers": {"hindsight": {"env": {"TOKEN": "secret-claude"}}, "doop": {}}}),
        )
        write_file(
            self.home / ".codex/config.toml",
            '[mcp_servers.hindsight]\ncommand = "node"\n[mcp_servers.doop]\ncommand = "doop"\n',
        )
        write_file(
            self.home / ".gemini/config/mcp_config.json",
            json.dumps({"mcpServers": {"hindsight": {"command": "node"}}}),
        )
        write_file(
            self.home / ".hindsight/coding-agent.json",
            json.dumps({
                "serverMode": "self-hosted",
                "apiUrl": "http://100.64.0.1:8888",
                "apiToken": "secret-hindsight-token-12345",
                "autoUpdate": False,
            }),
        )
        write_file(
            self.home / ".config/capstan/backends.yaml",
            "repos:\n  github.com/w3irdrobot/*:\n    backend: anytype\n    space: Personal\n",
        )
        # Sensitive file beside backends.yaml must never be read or leaked.
        write_file(
            self.home / ".config/capstan/anytype.yaml",
            'spaces:\n  Personal:\n    api_key: "secret-anytype-key-99999"\n',
        )

        report = inspect_node.inspect_node(self.home, check_remote=True)
        serialized = json.dumps(report)

        # No secrets may ever appear anywhere in the output.
        for secret in (
            "super-secret-password-hash",
            "secret-claude",
            "secret-hindsight-token-12345",
            "secret-anytype-key-99999",
        ):
            self.assertNotIn(secret, serialized)

        self.assertTrue(report["agentfiles"]["exists"])
        self.assertEqual(report["agentfiles"]["git"]["branch"], "main")
        self.assertFalse(report["agentfiles"]["git"]["dirty"])
        self.assertEqual(report["agentfiles"]["git"]["up_to_date"], "yes")
        self.assertTrue(report["agentfiles"]["node_md_present"])
        self.assertEqual(report["agentfiles"]["expected_skills"], ["keel-check", "rust-conventions"])
        self.assertEqual(report["agentfiles"]["instruction_links"]["claude"]["status"], "ok")
        self.assertEqual(report["agentfiles"]["instruction_links"]["codex"]["status"], "ok")
        self.assertEqual(report["agentfiles"]["instruction_links"]["antigravity"]["status"], "ok")
        self.assertEqual(report["agentfiles"]["instruction_links"]["opencode"]["status"], "missing")
        self.assertEqual(report["agentfiles"]["skill_dirs"]["shared"]["missing_agentfiles_skills"], [])
        self.assertEqual(report["agentfiles"]["skill_dirs"]["shared"]["extra_skills"], ["hindsight-coding-agent"])

        self.assertEqual(
            report["paseo"]["enabled_providers"],
            ["antigravity", "claude", "codex", "maple"],
        )
        self.assertEqual(report["paseo"]["disabled_providers"], ["opencode"])

        self.assertEqual(report["configured_mcps"]["claude"]["servers"], ["doop", "hindsight"])
        self.assertEqual(report["configured_mcps"]["codex"]["servers"], ["doop", "hindsight"])
        self.assertEqual(report["configured_mcps"]["antigravity"]["servers"], ["hindsight"])

        self.assertTrue(report["hindsight"]["configured"])
        self.assertFalse(report["hindsight"]["disabled"])
        self.assertTrue(report["hindsight"]["has_api_token"])
        self.assertEqual(report["hindsight"]["wired_providers"], ["claude", "codex", "antigravity"])

        self.assertTrue(report["capstan_backends"]["present"])
        self.assertEqual(
            report["capstan_backends"]["repos"],
            {"github.com/w3irdrobot/*": {"backend": "anytype", "space": "Personal"}},
        )

    def test_origin_ahead_is_detected_without_mutating_local_checkout(self):
        checkout, origin = make_agentfiles_repo(self.home)
        other = self.home / "other-clone"
        run("git", "clone", "--quiet", str(origin), str(other), cwd=self.home)
        run("git", "config", "user.email", "test@example.com", cwd=other)
        run("git", "config", "user.name", "Test", cwd=other)
        run("git", "config", "commit.gpgsign", "false", cwd=other)
        (other / "instructions/AGENTS.md").write_text("# updated\n", encoding="utf-8")
        run("git", "commit", "--quiet", "-am", "update", cwd=other)
        run("git", "push", "--quiet", "origin", "main", cwd=other)

        head_before = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        remote_ref_before = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "refs/remotes/origin/main"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        report = inspect_node.inspect_node(self.home, agentfiles_override=checkout, check_remote=True)

        self.assertEqual(report["agentfiles"]["git"]["up_to_date"], "no")
        self.assertNotEqual(
            report["agentfiles"]["git"]["head"],
            report["agentfiles"]["git"]["origin_main"],
        )
        # Verify strictly read-only: neither HEAD nor origin/main tracking ref moved.
        head_after = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        remote_ref_after = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "refs/remotes/origin/main"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(head_before, head_after)
        self.assertEqual(remote_ref_before, remote_ref_after)

    def test_empty_and_malformed_mcp_configs_do_not_crash(self):
        make_agentfiles_repo(self.home, with_origin=False)
        write_file(self.home / ".gemini/config/mcp_config.json", "")
        write_file(self.home / ".claude.json", "{not json")
        write_file(self.home / ".codex/config.toml", "[broken")

        report = inspect_node.inspect_node(self.home, check_remote=False)

        self.assertEqual(report["configured_mcps"]["antigravity"]["servers"], [])
        self.assertEqual(report["configured_mcps"]["antigravity"]["note"], "empty file")
        self.assertIn("invalid JSON", report["configured_mcps"]["claude"]["error"])
        self.assertIn("invalid TOML", report["configured_mcps"]["codex"]["error"])

    def test_broken_links_missing_skills_and_regular_file_instruction_are_reported(self):
        checkout, _ = make_agentfiles_repo(self.home, with_origin=False)

        # Regular file instead of symlink for Claude instructions
        write_file(self.home / ".claude/CLAUDE.md", "local copy\n")
        # Broken symlink for Codex instructions
        codex_link = self.home / ".codex/AGENTS.md"
        codex_link.parent.mkdir(parents=True)
        codex_link.symlink_to(self.home / "does-not-exist.md")
        # Shared skills missing rust-conventions and containing a dangling link
        shared_skills = self.home / ".agents/skills"
        shared_skills.mkdir(parents=True)
        (shared_skills / "keel-check").symlink_to(checkout / "skills/keel-check", target_is_directory=True)
        (shared_skills / "stale-skill").symlink_to(checkout / "skills/retired", target_is_directory=True)

        report = inspect_node.inspect_node(self.home, agentfiles_override=checkout, check_remote=False)

        self.assertEqual(report["agentfiles"]["instruction_links"]["claude"]["status"], "regular_file")
        self.assertEqual(report["agentfiles"]["instruction_links"]["codex"]["status"], "broken_link")
        self.assertEqual(
            report["agentfiles"]["skill_dirs"]["shared"]["missing_agentfiles_skills"],
            ["rust-conventions"],
        )
        self.assertEqual(report["agentfiles"]["skill_dirs"]["shared"]["broken_links"], ["stale-skill"])

    def test_cli_entry_point_outputs_valid_json(self):
        make_agentfiles_repo(self.home, with_origin=False)
        proc = subprocess.run(
            [sys.executable, str(INSPECT_SCRIPT), "--home", str(self.home), "--no-remote"],
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["home"], str(self.home))
        self.assertFalse(parsed["capstan_backends"]["present"])


if __name__ == "__main__":
    unittest.main()
