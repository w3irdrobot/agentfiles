"""node.md's data-volume section must render on a real run's variables.

The agentfiles role reads the foundation roles' defaults with include_vars,
which leaves the base role's own variable references as raw templates, and
one role's defaults are never visible to another. A real keel-configure run
passes no keel_execution_user_home — only the base role defines it — so
node.md's data layout renders only if the context tasks resolve those
references. This test drives the real context tasks with exactly the
variables keel-configure passes, renders the real template, and checks the
data-volume lines name the /srv mounts and their home symlinks.
"""

import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel" / "ansible" / "roles"

SCENARIO = """\
---
- name: Render node.md the way a real run does
  hosts: localhost
  connection: local
  gather_facts: true
  tasks:
    - name: Run the agentfiles context tasks
      ansible.builtin.import_role:
        name: agentfiles
        tasks_from: context.yml
    # main.yml derives this from an existing node.md; a fresh node has none.
    - name: Default the hand-written notes
      ansible.builtin.set_fact:
        keel_agentfiles_rendered_notes: "{{ keel_agentfiles_handwritten_default }}"
    - name: Render node.md
      ansible.builtin.copy:
        content: "{{ lookup('template', template_path) }}"
        dest: "{{ rendered }}"
        mode: "0644"
"""


def find_ansible_playbook():
    override = os.environ.get("ANSIBLE_PLAYBOOK")
    if override:
        return override
    tools = Path(os.environ.get(
        "KEEL_TOOLS", str(Path.home() / ".local/state/keel/tools")))
    candidate = tools / "bin" / "ansible-playbook"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ansible-playbook")


@unittest.skipUnless(find_ansible_playbook(), "ansible-playbook not available")
class NodeMdRenderTest(unittest.TestCase):
    def test_the_data_volume_section_names_the_srv_mounts_and_home_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            tmpdir = Path(temporary)
            rendered = tmpdir / "node.md"
            scenario = tmpdir / "scenario.yml"
            scenario.write_text(SCENARIO, encoding="utf-8")
            cfg = tmpdir / "ansible.cfg"
            cfg.write_text("[defaults]\ninterpreter_python = auto_silent\n",
                           encoding="utf-8")
            env = os.environ.copy()
            env["ANSIBLE_ROLES_PATH"] = str(ROLES)
            env["ANSIBLE_CONFIG"] = str(cfg)
            user = getpass.getuser()
            template = ROLES / "agentfiles" / "templates" / "node.md.j2"
            # The variables keel-configure passes on a real run — notably
            # no keel_execution_user_home, which only the base role defines.
            extra_args = [
                "-e", f"rendered={rendered}",
                "-e", f"template_path={template}",
                "-e", "keel_node_name=builder-1",
                "-e", "keel_provider=aws",
                "-e", f"keel_execution_user={user}",
                "-e", json.dumps({
                    "keel_agentfiles_pull_timer": False,
                    "keel_kache": {},
                    "keel_tools": ["codex"],
                }),
                "-e", "keel_git_token_configured=true",
                "-e", "keel_agentfiles_revision=main",
            ]
            result = subprocess.run(
                [find_ansible_playbook(), "-i", "localhost,", "-c", "local",
                 *extra_args, str(scenario)],
                capture_output=True, text=True, env=env, check=False)
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            text = rendered.read_text(encoding="utf-8")
            self.assertIn("Data volume: Btrfs mounted at `/srv/agent-data`",
                          text)
            home = f"/home/{user}"
            self.assertIn("`@projects` at `/srv/agent-data/projects`, "
                          f"linked from `{home}/projects`", text)
            self.assertIn("`@containers` at `/srv/agent-data/containers`, "
                          f"linked from `{home}/.local/share/containers`",
                          text)
            self.assertIn("`@nix` at `/nix`", text)
            self.assertNotIn("{{", text,
                             "node.md still carries an unrendered template")


if __name__ == "__main__":
    unittest.main()
