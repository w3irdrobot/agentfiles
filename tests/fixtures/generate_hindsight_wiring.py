#!/usr/bin/env python3
"""Regenerate Hindsight verify fixtures with Node/npm and Claude Code on PATH."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

FIXTURES = Path(__file__).resolve().parent
PIN = FIXTURES.parents[1] / "keel/ansible/roles/hindsight_client/files/hindsight"
API_URL = "http://100.64.0.10:8888"
FILES = (
    ".claude/settings.json",
    ".codex/hooks.json",
    ".gemini/config/hooks.json",
    ".gemini/config/mcp_config.json",
    ".claude.json",
    ".codex/config.toml",
    ".hindsight/coding-agent.json",
)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        for path in PIN.glob("package*.json"):
            shutil.copy(path, scratch)
        env = {
            "PATH": os.environ["PATH"],
            "npm_config_cache": str(scratch / "npm-cache"),
            "npm_config_userconfig": "/dev/null",
            "DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        for args in (["ci", "--ignore-scripts", "--no-audit", "--no-fund"], ["audit", "signatures"]):
            subprocess.run(["npm", *args], cwd=scratch, env=env, check=True)

        def generate(variant, *options):
            home = scratch / variant
            home.mkdir()
            subprocess.run(
                [str(scratch / "node_modules/.bin/hindsight-coding-agents"), "install",
                 "claude-code", "codex", "antigravity-cli", "--server", "self-hosted",
                 "--api-url", API_URL, *options],
                cwd=home, env=dict(env, HOME=str(home)), stdin=subprocess.DEVNULL, check=True,
            )
            files = {}
            for relative in FILES:
                content = (home / relative).read_text().replace(str(home), "FIXTURE_HOME")
                if relative == ".claude.json":
                    # Keep the user-scope registration, dropping Claude's input history.
                    content = json.dumps({"mcpServers": json.loads(content)["mcpServers"]})
                elif relative.endswith(".json"):
                    content = json.dumps(json.loads(content))
                files[relative] = content
            return files

        default = generate("default")
        custom = generate("custom", "--mcp-name", "keel-memory")
        fixture = {
            "default": default,
            "custom": {name: value for name, value in custom.items() if value != default[name]},
        }
        (FIXTURES / "hindsight_wiring.json").write_text(json.dumps(fixture, indent=2) + "\n")


if __name__ == "__main__":
    main()
