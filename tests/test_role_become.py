"""Tasks that read paths under the execution user's control must run as the
execution user, like the rest of their roles.

The listed tasks stat or slurp files a hostile execution user could symlink
to something only root may read. Run as root they would follow the link and
leak the target into facts, diffs, and logs. This is a structural check on
the task files, mirroring test_ansible_no_log: the failure mode is cheap to
spot when a task loses its become switch in an edit.
"""

from pathlib import Path
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
ROLES = REPO / "keel" / "ansible" / "roles"

# (file, task name, expected become variable). Names are the exact task
# names, so a rename has to update this list deliberately.
SWITCHED_TASKS = [
    ("agentfiles/tasks/main.yml", "Check for an existing node.md",
     "keel_agentfiles_become"),
    ("agentfiles/tasks/main.yml", "Read the existing node.md",
     "keel_agentfiles_become"),
    ("agentfiles/tasks/timer.yml", "Check the installed timer unit",
     "keel_agentfiles_become"),
    ("git/tasks/signing.yml", "Check whether the private signing key already exists",
     "keel_git_become"),
    ("git/tasks/signing.yml", "Check whether the public signing key already exists",
     "keel_git_become"),
    ("git/tasks/signing.yml", "Read the existing public signing key",
     "keel_git_become"),
    ("git/tasks/signing.yml", "Read the active signing public key",
     "keel_git_become"),
    ("runtime/tasks/main.yml", "Create the container storage directories",
     "keel_runtime_become"),
    ("runtime/tasks/main.yml", "Create ~/.config/kache",
     "keel_runtime_become"),
    ("runtime/tasks/main.yml", "Write the Kache configuration",
     "keel_runtime_become"),
    ("runtime/tasks/main.yml", "Create ~/.cargo",
     "keel_runtime_become"),
    ("runtime/tasks/main.yml", "Write the Cargo configuration",
     "keel_runtime_become"),
    ("runtime/tasks/credentials.yml", "Create ~/.aws for the execution user",
     "keel_runtime_become"),
    ("runtime/tasks/credentials.yml", "Write the cache credentials profile",
     "keel_runtime_become"),
    ("runtime/tasks/credentials.yml", "Check for an existing credentials file",
     "keel_runtime_become"),
    ("runtime/tasks/credentials.yml",
     "Remove the cache credentials profile when no bucket uses it",
     "keel_runtime_become"),
]


def iter_tasks(document):
    """Yield every task mapping in a parsed playbook, through blocks."""
    if isinstance(document, list):
        for item in document:
            yield from iter_tasks(item)
        return
    if not isinstance(document, dict):
        return
    for key in ("block", "always", "rescue"):
        children = document.get(key)
        if isinstance(children, list):
            yield from iter_tasks(children)
    if any(key.startswith("ansible.") for key in document):
        yield document


def tasks_named(path, name):
    documents = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    for document in documents:
        for task in iter_tasks(document):
            if task.get("name") == name:
                yield task


class BecomeTest(unittest.TestCase):
    def test_reads_of_user_controlled_paths_switch_user(self):
        problems = []
        for relative, task_name, become_var in SWITCHED_TASKS:
            path = ROLES / relative
            found = list(tasks_named(path, task_name))
            if not found:
                problems.append(f"{relative}: no task named {task_name!r}")
                continue
            for task in found:
                if str(task.get("become", "")).strip() != "{{ " + become_var + " }}":
                    problems.append(
                        f"{relative}: {task_name!r} has become "
                        f"{task.get('become')!r}, expected {{{{ {become_var} }}}}")
                if str(task.get("become_user", "")).strip() != "{{ keel_execution_user }}":
                    problems.append(
                        f"{relative}: {task_name!r} has become_user "
                        f"{task.get('become_user')!r}, expected "
                        "'{{ keel_execution_user }}'")
        self.assertEqual([], problems)


if __name__ == "__main__":
    unittest.main()
