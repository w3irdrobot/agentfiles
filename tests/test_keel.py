"""keel-check: fleet and node validation, through the library and the CLI."""

import base64
import importlib.util
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
FLEET_LIB = ROOT / "keel/lib/fleet.py"
CLI = ROOT / "keel/lib/cli.py"

spec = importlib.util.spec_from_file_location("keel_fleet", FLEET_LIB)
fleet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fleet)

# Built at runtime; the repo should not carry a PEM-looking literal.
PEM_MARKER = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"

ROOT_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKynvMoNdUKv+6iPMbMm7Bs8WxC3MoVk8P2XfUJyG5sr keel-example-root"
EXEC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIASPNPn5kCKNgHZOJcnPITkSfaN5IyCPEPRpxNLbOXau keel-example-execution"

FLEET = f"""\
project_id: 00000000-0000-4000-8000-000000000001
secrets:
  - github-token
ssh_keys:
  root: {ROOT_KEY}
  execution: {EXEC_KEY}
git:
  name: Alex Example
  email: alex@example.com
defaults:
  role: builder
"""

AWS_NODE = """\
name: builder-1
provider: aws
os: fedora
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex, paseo]
"""


DEFAULT_NODES = {"builder-1.yaml": AWS_NODE}
PROXMOX_FLEET = (ROOT / "keel/examples/fleet/fleet.yaml").read_text()
PROXMOX_NODE = (ROOT / "keel/examples/fleet/nodes/proxmox-1.yaml").read_text()


def write_fleet(root, fleet_yaml=FLEET, nodes=None):
    root.mkdir(parents=True, exist_ok=True)
    if fleet_yaml is not None:
        (root / "fleet.yaml").write_text(fleet_yaml)
    nodes_dir = root / "nodes"
    nodes_dir.mkdir(exist_ok=True)
    if nodes is None:
        nodes = DEFAULT_NODES
    for filename, text in nodes.items():
        (nodes_dir / filename).write_text(text)


class FleetTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name) / "fleet"

    def validate(self, fleet_yaml=FLEET, nodes=None):
        write_fleet(self.dir, fleet_yaml, nodes)
        return fleet.validate_fleet_dir(self.dir).problems

    def check(self, fleet_yaml=FLEET, nodes=None):
        problems = self.validate(fleet_yaml, nodes)
        self.assertEqual([], problems)

    def check_fails(self, needle, fleet_yaml=FLEET, nodes=None):
        problems = self.validate(fleet_yaml, nodes)
        self.assertTrue(problems, "expected problems, got none")
        self.assertTrue(
            any(needle in problem for problem in problems),
            f"no problem mentions {needle!r}: {problems}",
        )
        return problems

    def assert_problem(self, problems, *parts):
        """Assert one problem names every part: file, field, and wording."""
        self.assertTrue(
            any(all(part in problem for part in parts)
                for problem in problems),
            "no problem mentions "
            f"{' and '.join(map(repr, parts))}: {problems}")

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(CLI), "keel-check", *args],
                              capture_output=True, text=True)


class ValidFleetTests(FleetTestCase):
    def test_a_valid_fleet_passes(self):
        self.check()

    def test_the_example_fleet_passes(self):
        report = fleet.validate_fleet_dir(ROOT / "keel/examples/fleet")
        self.assertEqual([], report.problems)
        self.assertEqual(3, report.nodes)

    def test_ssh_key_comment_with_spaces_is_accepted(self):
        spaced = EXEC_KEY + " alex on laptop"
        self.check(FLEET.replace(EXEC_KEY, spaced))

    def test_adopted_node_may_omit_os(self):
        node = """\
name: fedora-1
provider: adopt
adopt:
  address: fedora-1.example.ts.net
tools: [claude]
"""
        self.check(nodes={"fedora-1.yaml": node})

    def test_adopted_node_with_fedora_os_passes(self):
        node = """\
name: fedora-1
provider: adopt
os: fedora
adopt:
  address: fedora-1.example.ts.net
tools: [claude]
"""
        self.check(nodes={"fedora-1.yaml": node})

    def test_adopted_node_with_non_fedora_os_is_rejected(self):
        node = """\
name: fedora-1
provider: adopt
os: macos
adopt:
  address: fedora-1.example.ts.net
tools: [claude]
"""
        self.check_fails("fedora-1.yaml: os:", nodes={"fedora-1.yaml": node})

    def test_defaults_os_rejects_non_fedora(self):
        fleet_yaml = FLEET.replace("role: builder\n",
                                   "role: builder\n  os: macos\n")
        self.check_fails("defaults.os:", fleet_yaml=fleet_yaml)

    def test_adopted_node_may_not_use_the_execution_user(self):
        # The name comes from the same base-role defaults keel-check reads.
        helper_problems = []
        execution_user = fleet._execution_user(helper_problems)
        self.assertIsNotNone(execution_user, helper_problems)
        node = f"""\
name: fedora-1
provider: adopt
adopt:
  address: fedora-1.example.ts.net
  user: {execution_user}
tools: [claude]
"""
        problems = self.validate(nodes={"fedora-1.yaml": node})
        self.assertTrue(
            any("fedora-1.yaml: adopt.user:" in problem for problem in problems),
            f"no adopt.user problem in {problems}")

    def test_adopted_node_may_not_use_the_execution_user_with_padding(self):
        defaults = (ROOT / "keel/ansible/roles/base/defaults/main.yml").read_text()
        match = re.search(r"^keel_execution_user:\s*(\S+)", defaults, re.MULTILINE)
        self.assertIsNotNone(match)
        for padded in (f" {match.group(1)} ", f"\t{match.group(1)}", f"{match.group(1)} "):
            with self.subTest(padded=padded):
                node = (
                    "name: fedora-1\n"
                    "provider: adopt\n"
                    "adopt:\n"
                    "  address: fedora-1.example.ts.net\n"
                    f'  user: "{padded}"\n'
                    "tools: [claude]\n"
                )
                problems = self.validate(nodes={"fedora-1.yaml": node})
                self.assertTrue(
                    any("fedora-1.yaml: adopt.user:" in problem
                        for problem in problems),
                    f"padding {padded!r} not rejected: {problems}")

    def test_adopted_node_may_use_a_separate_admin_user(self):
        node = """\
name: fedora-1
provider: adopt
adopt:
  address: fedora-1.example.ts.net
  user: alex
tools: [claude]
"""
        self.check(nodes={"fedora-1.yaml": node})

    def test_defaults_fill_in_role(self):
        node = AWS_NODE.replace("role: builder\n", "", 1)
        self.check(nodes={"builder-1.yaml": node})

    def test_defaults_fill_in_tools(self):
        fleet_yaml = FLEET + "  tools: [codex]\n"
        node = AWS_NODE.replace("tools: [codex, paseo]\n", "")
        self.check(fleet_yaml, {"builder-1.yaml": node})

    def test_node_git_overrides_fleet_git_per_field(self):
        node = AWS_NODE + "git:\n  email: work@example.com\n"
        self.check(FLEET, {"builder-1.yaml": node})
        _, nodes = fleet.load_fleet(self.dir)
        self.assertEqual(nodes["builder-1"]["git"], {
            "name": "Alex Example",
            "email": "work@example.com",
        })

    def test_fleet_may_omit_git_when_every_node_sets_it(self):
        fleet_without_git = FLEET.replace(
            "git:\n  name: Alex Example\n  email: alex@example.com\n", "")
        node = AWS_NODE + "git:\n  name: Node User\n  email: node@example.com\n"
        self.check(fleet_without_git, {"builder-1.yaml": node})
        _, nodes = fleet.load_fleet(self.dir)
        self.assertEqual(nodes["builder-1"]["git"], {
            "name": "Node User",
            "email": "node@example.com",
        })


class FleetFileTests(FleetTestCase):
    def test_missing_fleet_file(self):
        self.dir.mkdir(parents=True)
        problems = fleet.validate_fleet_dir(self.dir).problems
        self.assertTrue(any("fleet.yaml" in problem for problem in problems))

    def test_unknown_key_is_named(self):
        self.check_fails("bogus", FLEET + "bogus: true\n")

    def test_duplicate_yaml_keys_are_rejected(self):
        fleet_yaml = FLEET.replace("secrets:\n  - github-token\n",
                                   "secrets:\n  - github-token\nsecrets:\n  - other\n")
        problems = self.check_fails("secrets", fleet_yaml)
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_malformed_root_key(self):
        self.check_fails("ssh_keys.root",
                         FLEET.replace(ROOT_KEY, "ssh-ed25519 not-base64!!!"))

    def test_root_key_with_the_wrong_body(self):
        # Valid base64 with a valid inner type field that disagrees with the outer type.
        inner = b"\x00\x00\x00\x07ssh-rsa" + b"\x00\x00\x00\x03abc"
        blob = base64.b64encode(inner).decode()
        bad = f"ssh-ed25519 {blob}"
        self.check_fails("ssh_keys.root", FLEET.replace(ROOT_KEY, bad))

    def test_private_key_material_is_refused(self):
        node = AWS_NODE.replace("role: builder\n",
                                "role: " + PEM_MARKER + "\n")
        problems = self.check_fails("private key", nodes={"builder-1.yaml": node})
        self.assertTrue(any("nodes/builder-1.yaml" in problem for problem in problems))

    def test_token_shaped_value_in_secrets_list_is_refused(self):
        fleet_yaml = FLEET.replace("- github-token",
                                   "- github_pat_" + "a" * 30)
        self.check_fails("private key or token", fleet_yaml)

    def test_missing_project_id(self):
        fleet_yaml = FLEET.replace("project_id: 00000000-0000-4000-8000-000000000001\n", "")
        self.check_fails("project_id", fleet_yaml)

    def test_a_bitwarden_machine_token_in_project_id_is_refused(self):
        token = ("0.11111111-2222-3333-4444-555555555555."
                 + "a" * 26 + ":" + "b" * 43)
        problem = FLEET.replace(
            "project_id: 00000000-0000-4000-8000-000000000001",
            f'project_id: "{token}"')
        problems = self.check_fails("project_id", problem)
        self.assertTrue(all(token not in p for p in problems))

    def test_a_refused_token_is_never_echoed(self):
        node = AWS_NODE.replace("tools: [codex, paseo]", f"tools: [ghp_{'a' * 36}]")
        problems = self.check_fails("tools", nodes={"builder-1.yaml": node})
        self.assertTrue(all("ghp_" not in p for p in problems))

    def test_a_refused_os_value_is_never_echoed(self):
        node = AWS_NODE.replace("os: fedora", f"os: ghp_{'a' * 36}")
        problems = self.check_fails("os", nodes={"builder-1.yaml": node})
        self.assertTrue(all("ghp_" not in p for p in problems))


class NodeFileTests(FleetTestCase):
    def test_unknown_key_is_named(self):
        node = AWS_NODE + "bogus: true\n"
        problems = self.check_fails("bogus", nodes={"builder-1.yaml": node})
        self.assertTrue(any("nodes/builder-1.yaml" in p for p in problems))

    def test_missing_provider_block(self):
        node = """\
name: builder-1
provider: aws
os: fedora
role: builder
tools: [codex]
"""
        self.check_fails("aws", nodes={"builder-1.yaml": node})

    def test_foreign_provider_block_with_a_null_value_is_rejected(self):
        node = AWS_NODE + "adopt:\n"
        problems = self.check_fails("different provider", nodes={"builder-1.yaml": node})
        self.assertTrue(any("adopt" in p for p in problems))

    def test_own_provider_block_left_empty_is_rejected(self):
        node = AWS_NODE.replace("aws:\n  region: us-east-2\n  instance_type: c7i.4xlarge\n"
                                "  root_gb: 40\n  data_gb: 500\n", "aws:\n")
        self.check_fails("aws", nodes={"builder-1.yaml": node})

    def test_provider_block_for_a_different_provider(self):
        node = AWS_NODE + "proxmox:\n  node: pve\n  storage: local-lvm\n  cores: 8\n" \
                          "  memory_mb: 32768\n  root_gb: 40\n  data_gb: 500\n"
        problems = self.check_fails("different provider", nodes={"builder-1.yaml": node})
        self.assertTrue(any("proxmox" in p for p in problems))

    def test_aws_data_gb_may_not_be_zero(self):
        # D-008: every created node has a data volume, so zero is not a size.
        node = AWS_NODE.replace("data_gb: 500", "data_gb: 0")
        problems = self.check_fails("aws.data_gb", nodes={"builder-1.yaml": node})
        self.assertTrue(any("nodes/builder-1.yaml" in p for p in problems))

    def test_proxmox_data_gb_may_not_be_zero(self):
        node = PROXMOX_NODE.replace("data_gb: 500", "data_gb: 0")
        problems = self.validate(PROXMOX_FLEET, {"proxmox-1.yaml": node})

        self.assertEqual(1, len(problems))
        self.assertIn("proxmox-1.yaml: proxmox.data_gb:", problems[0])

    def test_proxmox_vm_id_must_be_in_range(self):
        node = PROXMOX_NODE.replace("  cores: 8", "  vm_id: 42\n  cores: 8")
        problems = self.validate(PROXMOX_FLEET, {"proxmox-1.yaml": node})

        self.assertEqual(1, len(problems))
        self.assertIn("proxmox-1.yaml: proxmox.vm_id:", problems[0])

    def test_proxmox_endpoint_does_not_accept_credentials(self):
        settings = PROXMOX_FLEET.replace(
            "https://pve.example.com:8006", "https://user:example@pve.example.com:8006")
        problems = self.validate(settings, {"proxmox-1.yaml": PROXMOX_NODE})

        self.assertEqual(1, len(problems))
        self.assertIn("fleet.yaml: proxmox.endpoint:", problems[0])
        self.assertNotIn("user:example", problems[0])

    def test_proxmox_token_value_is_rejected_in_the_secrets_list(self):
        token = "keel@pve!provider=" + "00000000-0000-4000-8000-000000000001"
        settings = PROXMOX_FLEET.replace("- github-token", f"- {token}")
        problems = self.validate(settings, {"proxmox-1.yaml": PROXMOX_NODE})

        self.assertEqual(1, len(problems))
        self.assertIn("fleet.yaml: secrets[2]:", problems[0])
        self.assertNotIn(token, problems[0])

    def test_node_name_must_match_the_file(self):
        node = AWS_NODE.replace("name: builder-1", "name: other-name")
        self.check_fails("other-name", nodes={"builder-1.yaml": node})

    def test_node_name_rejects_uppercase(self):
        node = AWS_NODE.replace("name: builder-1", "name: Builder-1")
        problems = self.validate(nodes={"Builder-1.yaml": node})
        self.assert_problem(problems, "Builder-1.yaml: name:", "lowercase")

    def test_node_name_accepts_a_single_letter(self):
        node = AWS_NODE.replace("name: builder-1", "name: a")
        self.check(nodes={"a.yaml": node})

    def test_node_name_rejects_a_single_digit(self):
        node = AWS_NODE.replace("name: builder-1", "name: '1'")
        problems = self.validate(nodes={"1.yaml": node})
        self.assert_problem(
            problems, "1.yaml: name:", "starting with a letter")

    def test_node_name_rejects_a_leading_digit(self):
        node = AWS_NODE.replace("name: builder-1", "name: 1builder")
        problems = self.validate(nodes={"1builder.yaml": node})
        self.assert_problem(
            problems, "1builder.yaml: name:", "starting with a letter")

    def test_node_name_rejects_a_trailing_hyphen(self):
        node = AWS_NODE.replace("name: builder-1", "name: builder-")
        problems = self.validate(nodes={"builder-.yaml": node})
        self.assert_problem(
            problems, "builder-.yaml: name:", "starting with a letter",
            "ending with a letter or digit", "got 'builder-'")

    def test_node_name_rejects_underscores(self):
        node = AWS_NODE.replace("name: builder-1", "name: builder_1")
        problems = self.validate(nodes={"builder_1.yaml": node})
        self.assert_problem(problems, "builder_1.yaml: name:", "hyphens")

    def test_node_name_rejects_64_characters(self):
        node = AWS_NODE.replace("name: builder-1", "name: " + "a" * 64)
        problems = self.validate(nodes={"a" * 64 + ".yaml": node})
        self.assert_problem(problems, "name:", "63")

    def test_node_name_accepts_maximum_kache_role_length(self):
        # Fleet directory "fleet" is 5 chars: 5 + 1 + 52 + 6 = 64.
        name = "a" * 50 + "-1"
        node = AWS_NODE.replace("name: builder-1", f"name: {name}")
        self.check(nodes={f"{name}.yaml": node})

    def test_node_name_rejects_kache_role_over_64_characters(self):
        # One more character: 5 + 1 + 53 + 6 = 65.
        name = "a" * 51 + "-1"
        node = AWS_NODE.replace("name: builder-1", f"name: {name}")
        problems = self.validate(nodes={f"{name}.yaml": node})
        self.assert_problem(
            problems, f"{name}.yaml: name:",
            "IAM role name", "${fleet}-${node}-kache", "64")
        self.assertTrue(
            all("instance profile" not in problem for problem in problems),
            problems)

    def test_node_name_fits_a_45_character_fleet_directory(self):
        # 45 + 1 + 12 + 6 ("-kache") = 64, the IAM role-name limit.
        self.dir = Path(self.temp.name) / ("f" * 45)
        name = "n" * 12
        node = AWS_NODE.replace("name: builder-1", f"name: {name}")
        self.check(nodes={f"{name}.yaml": node})

    def test_node_name_rejects_a_role_one_character_too_long(self):
        # The same fleet directory: 45 + 1 + 13 + 6 = 65.
        self.dir = Path(self.temp.name) / ("f" * 45)
        name = "n" * 13
        node = AWS_NODE.replace("name: builder-1", f"name: {name}")
        problems = self.validate(nodes={f"{name}.yaml": node})
        self.assert_problem(
            problems, f"{name}.yaml: name:", "-kache", "at most 12")

    def test_overlong_fleet_directory_leaves_no_room_for_node_name(self):
        # 58 + 1 + 1 + 6 = 66, so even a one-letter node name is too long.
        self.dir = Path(self.temp.name) / ("f" * 58)
        node = AWS_NODE.replace("name: builder-1", "name: a")
        problems = self.validate(nodes={"a.yaml": node})
        self.assert_problem(
            problems, "a.yaml: name:", "-kache",
            "leaves no room for a node name")

    def test_duplicate_names_across_extensions(self):
        self.check_fails("more than one node file",
                         nodes={"builder-1.yaml": AWS_NODE, "builder-1.yml": AWS_NODE})

    def test_created_nodes_must_run_fedora(self):
        node = AWS_NODE.replace("os: fedora", "os: debian")
        self.check_fails("fedora", nodes={"builder-1.yaml": node})

    def test_paseo_needs_a_provider_tool(self):
        node = AWS_NODE.replace("tools: [codex, paseo]", "tools: [paseo]")
        self.check_fails("paseo", nodes={"builder-1.yaml": node})

    def test_unknown_tool_is_rejected(self):
        node = AWS_NODE.replace("tools: [codex, paseo]", "tools: [emacs]")
        self.check_fails("emacs", nodes={"builder-1.yaml": node})

    def test_kache_requires_a_region(self):
        node = AWS_NODE + "kache:\n  bucket: example-build-cache\n"
        self.check_fails("kache.region", nodes={"builder-1.yaml": node})

    def test_kache_bucket_accepts_dots_and_hyphens(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: my.build-cache-1\n"
            "  region: us-east-2\n"
        )
        self.check(nodes={"builder-1.yaml": node})

    def test_kache_bucket_rejects_a_glob(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: \"*\"\n"
            "  region: us-east-2\n"
        )
        problems = self.check_fails(
            "kache.bucket", nodes={"builder-1.yaml": node})
        self.assert_problem(
            problems, "kache.bucket", "S3 bucket name", "got '*'")

    def test_kache_bucket_rejects_uppercase(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: Example-Cache\n"
            "  region: us-east-2\n"
        )
        self.check_fails("kache.bucket", nodes={"builder-1.yaml": node})

    def test_kache_bucket_rejects_two_characters(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: ab\n"
            "  region: us-east-2\n"
        )
        self.check_fails("kache.bucket", nodes={"builder-1.yaml": node})

    def test_kache_bucket_rejects_64_characters(self):
        node = AWS_NODE + (
            "kache:\n"
            f"  bucket: {'a' * 64}\n"
            "  region: us-east-2\n"
        )
        self.check_fails("kache.bucket", nodes={"builder-1.yaml": node})

    def test_kache_bucket_rejects_a_leading_hyphen(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: -example\n"
            "  region: us-east-2\n"
        )
        self.check_fails("kache.bucket", nodes={"builder-1.yaml": node})

    def test_kache_bucket_rejects_a_trailing_hyphen(self):
        node = AWS_NODE + (
            "kache:\n"
            "  bucket: example-\n"
            "  region: us-east-2\n"
        )
        self.check_fails("kache.bucket", nodes={"builder-1.yaml": node})

    def test_template_syntax_in_a_node_string_is_rejected(self):
        node = AWS_NODE.replace(
            "role: builder", "role: \"{{ lookup('env', 'HOME') }}\"")
        problems = self.check_fails(
            "template syntax", nodes={"builder-1.yaml": node})
        self.assert_problem(
            problems, "builder-1.yaml: role:", "template syntax")

    def test_template_syntax_in_a_nested_node_value_is_rejected(self):
        node = AWS_NODE.replace(
            "region: us-east-2", "region: '{% raw %}x{% endraw %}'")
        problems = self.check_fails(
            "template syntax", nodes={"builder-1.yaml": node})
        self.assert_problem(
            problems, "builder-1.yaml: aws.region:", "template syntax")

    def test_template_syntax_in_a_list_item_is_rejected(self):
        node = AWS_NODE.replace(
            "tools: [codex, paseo]", 'tools: ["{# comment #}"]')
        problems = self.check_fails(
            "template syntax", nodes={"builder-1.yaml": node})
        self.assert_problem(
            problems, "builder-1.yaml: tools[0]:", "template syntax")

    def test_template_syntax_in_a_fleet_string_is_rejected(self):
        fleet_yaml = FLEET.replace(
            "role: builder\n", 'role: "{{ ansible_hostname }}"\n')
        problems = self.check_fails("template syntax", fleet_yaml=fleet_yaml)
        self.assert_problem(
            problems, "fleet.yaml: defaults.role:", "template syntax")

    def test_a_lone_brace_is_not_template_syntax(self):
        node = AWS_NODE + "git:\n  name: Alex {curly}\n"
        self.check(nodes={"builder-1.yaml": node})

    def test_agentfiles_rejects_non_boolean_pull_timer(self):
        node = AWS_NODE + "agentfiles:\n  pull_timer: yes please\n"
        self.check_fails("pull_timer", nodes={"builder-1.yaml": node})

    def test_agentfiles_accepts_a_branch_tag_or_commit_revision(self):
        for revision in ("main", "v1.2.3", "feature/node-config", "0123abcd"):
            with self.subTest(revision=revision):
                node = AWS_NODE + f"agentfiles:\n  revision: {revision}\n"
                self.check(nodes={"builder-1.yaml": node})

    def test_agentfiles_rejects_a_revision_git_could_read_as_an_option(self):
        node = AWS_NODE + "agentfiles:\n  revision: --upload-pack=evil\n"
        self.check_fails("agentfiles.revision",
                         nodes={"builder-1.yaml": node})

    def test_agentfiles_rejects_a_revision_with_whitespace(self):
        node = AWS_NODE + "agentfiles:\n  revision: feature branch\n"
        self.check_fails("agentfiles.revision",
                         nodes={"builder-1.yaml": node})

    def test_missing_git_identity_is_rejected(self):
        fleet_without_git = FLEET.replace(
            "git:\n  name: Alex Example\n  email: alex@example.com\n", "")
        problems = self.validate(fleet_without_git)
        self.assertTrue(any("git.name" in p for p in problems), problems)
        self.assertTrue(any("git.email" in p for p in problems), problems)

    def test_git_email_with_spaces_is_rejected(self):
        node = AWS_NODE + "git:\n  email: alex example@example.com\n"
        self.check_fails("git.email", nodes={"builder-1.yaml": node})

    def test_git_name_spanning_two_lines_is_rejected(self):
        node = AWS_NODE + "git:\n  name: |\n    Alex\n    Example\n"
        self.check_fails("git.name", nodes={"builder-1.yaml": node})

    def test_git_unknown_key_is_rejected(self):
        node = AWS_NODE + "git:\n  signing_key: /tmp/key\n"
        self.check_fails("signing_key", nodes={"builder-1.yaml": node})


class CliTests(FleetTestCase):
    def test_ok_run_exits_zero(self):
        write_fleet(self.dir)

        result = self.run_cli(str(self.dir))

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.startswith("ok"))

    def test_problems_are_printed_and_fail(self):
        write_fleet(self.dir, nodes={"builder-1.yaml": AWS_NODE.replace("provider: aws\n", "")})

        result = self.run_cli(str(self.dir))

        self.assertEqual(1, result.returncode)
        self.assertIn("nodes/builder-1.yaml", result.stderr)
        self.assertIn("provider", result.stderr)

    def test_missing_directory_fails(self):
        result = self.run_cli(str(self.dir / "nope"))

        self.assertEqual(1, result.returncode)
        self.assertIn("not a directory", result.stderr)


# CLI cases for every rejection path. Each case gets a fresh fleet directory;
# each must exit non-zero, and some stderr line must name the file and the
# field together. Forbidden substrings (token-shaped values) may appear in
# neither stream. fleet_yaml=None omits fleet.yaml; nodes=None writes one valid
# builder-1.yaml.
FLEET_NO_DEFAULTS = FLEET.replace("defaults:\n  role: builder\n", "")
GH_TOKEN = "ghp_" + "a" * 36
BW_TOKEN = ("0.11111111-2222-3333-4444-555555555555." + "a" * 26 + ":" + "b" * 43)

# (name, fleet_yaml, nodes, file, fragments, forbidden)
# file is the node or fleet file the message must name; None accepts any file.
CLI_CASES = [
    ("fleet file missing", None, None, "fleet.yaml", [], []),
    ("fleet file is not a mapping", "- not\n- a mapping\n", None, "fleet.yaml", ["mapping"], []),
    ("fleet yaml syntax error", "project_id: [unclosed\n", None,
     "fleet.yaml", ["invalid YAML"], []),
    ("yaml error carries a token-shaped tag",
     f'project_id: !<{GH_TOKEN}> 1\n', None,
     "fleet.yaml", ["invalid YAML", "line 1", "column"], [GH_TOKEN]),
    ("duplicate yaml key", FLEET.replace("secrets:\n  - github-token\n",
                                         "secrets:\n  - github-token\nsecrets:\n  - other\n"),
     None, "fleet.yaml", ["duplicate"], []),
    ("unknown top-level key", FLEET + "bogus: true\n", None, "fleet.yaml", ["bogus"], []),
    ("project_id missing",
     FLEET.replace("project_id: 00000000-0000-4000-8000-000000000001\n", ""),
     None, "fleet.yaml", ["project_id"], []),
    ("project_id holds a Bitwarden token",
     FLEET.replace("project_id: 00000000-0000-4000-8000-000000000001",
                   f'project_id: "{BW_TOKEN}"'),
     None, "fleet.yaml", ["project_id"], [BW_TOKEN]),
    ("secrets is not a list", FLEET.replace("secrets:\n  - github-token\n",
                                            "secrets: github-token\n"),
     None, "fleet.yaml", ["secrets"], []),
    ("secrets has an empty entry", FLEET.replace("  - github-token\n", "  - ''\n"),
     None, "fleet.yaml", ["secrets[0]"], []),
    ("duplicate secret names", FLEET.replace("  - github-token\n",
                                             "  - github-token\n  - github-token\n"),
     None, "fleet.yaml", ["secrets", "duplicate"], []),
    ("a secret that is a token value", FLEET.replace("  - github-token\n",
                                                     f"  - {GH_TOKEN}\n"),
     None, "fleet.yaml", ["secrets[0]"], [GH_TOKEN]),
    ("ssh_keys missing", FLEET.replace(
        f"ssh_keys:\n  root: {ROOT_KEY}\n  execution: {EXEC_KEY}\n", ""),
     None, "fleet.yaml", ["ssh_keys"], []),
    ("ssh_keys.root missing", FLEET.replace(f"  root: {ROOT_KEY}\n", ""),
     None, "fleet.yaml", ["ssh_keys.root"], []),
    ("unknown ssh_keys key", FLEET.replace(f"  execution: {EXEC_KEY}\n",
                                           f"  execution: {EXEC_KEY}\n  backup: {EXEC_KEY}\n"),
     None, "fleet.yaml", ["ssh_keys", "backup"], []),
    ("malformed ssh key", FLEET.replace(ROOT_KEY, "ssh-ed25519 not-base64!!!"),
     None, "fleet.yaml", ["ssh_keys.root"], []),
    ("ssh key body disagrees with its type",
     FLEET.replace(ROOT_KEY,
                   "ssh-ed25519 " + base64.b64encode(
                       b"\x00\x00\x00\x07ssh-rsa" + b"\x00\x00\x00\x03abc").decode()),
     None, "fleet.yaml", ["ssh_keys.root"], []),
    ("private key material as a value", FLEET,
     {"builder-1.yaml": AWS_NODE + "kache:\n  bucket: " + PEM_MARKER
                        + "\n  region: us-east-2\n"},
     "builder-1.yaml", ["kache.bucket"], [PEM_MARKER]),
    ("a mapping inside tools is not echoed", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]",
                                         f"tools: [{{access_token: \"{GH_TOKEN}\"}}]")},
     "builder-1.yaml", ["tools", "mapping"], [GH_TOKEN]),
    ("a flow mapping in a node is not echoed", FLEET,
     {"builder-1.yaml": '{"access_token": "' + GH_TOKEN + '"}\n'},
     "builder-1.yaml", ["access_token"], [GH_TOKEN]),
    ("defaults has an unknown key", FLEET + "  bogus: x\n", None, "fleet.yaml",
     ["defaults", "bogus"], []),
    ("defaults is not a mapping",
     FLEET.replace("defaults:\n  role: builder\n", "defaults: 5\n"),
     None, "fleet.yaml", ["defaults"], []),
    ("node is missing its name", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("name: builder-1\n", "")},
     "builder-1.yaml", ["name"], []),
    ("node name does not match the file", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("name: builder-1", "name: other-name")},
     "builder-1.yaml", ["name", "does not match"], []),
    ("node name with uppercase letters", FLEET,
     {"Builder-1.yaml": AWS_NODE.replace(
         "name: builder-1", "name: Builder-1")},
     "Builder-1.yaml", ["name", "lowercase"], []),
    ("node name with an underscore", FLEET,
     {"builder_1.yaml": AWS_NODE.replace(
         "name: builder-1", "name: builder_1")},
     "builder_1.yaml", ["name", "hyphens"], []),
    ("node name that is too long", FLEET,
     {"a" * 64 + ".yaml": AWS_NODE.replace(
         "name: builder-1", "name: " + "a" * 64)},
     None, ["name", "63"], []),
    ("node name whose kache role exceeds 64 characters", FLEET,
     {"a" * 52 + ".yaml": AWS_NODE.replace(
         "name: builder-1", "name: " + "a" * 52)},
     "a" * 52 + ".yaml", ["name", "-kache", "64"], []),
    ("node has an unknown key", FLEET,
     {"builder-1.yaml": AWS_NODE + "bogus: true\n"},
     "builder-1.yaml", ["bogus"], []),
    ("provider missing", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("provider: aws\n", "")},
     "builder-1.yaml", ["provider"], []),
    ("provider not a known provider", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("provider: aws", "provider: vmware")},
     "builder-1.yaml", ["provider"], []),
    ("created node without os", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("os: fedora\n", "")},
     "builder-1.yaml", ["os"], []),
    ("created node with a non-fedora os", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("os: fedora", "os: debian")},
     "builder-1.yaml", ["os"], []),
    ("node without role and no default", FLEET_NO_DEFAULTS,
     {"builder-1.yaml": AWS_NODE.replace("role: builder\n", "")},
     "builder-1.yaml", ["role"], []),
    ("provider block missing", FLEET,
     {"builder-1.yaml": "name: builder-1\nprovider: aws\nos: fedora\nrole: builder\n"
                        "tools: [codex]\n"},
     "builder-1.yaml", ["aws"], []),
    ("provider block present but empty", FLEET,
     {"builder-1.yaml": AWS_NODE.replace(
         "aws:\n  region: us-east-2\n  instance_type: c7i.4xlarge\n  root_gb: 40\n  data_gb: 500\n",
         "aws:\n")},
     "builder-1.yaml", ["aws"], []),
    ("foreign provider block left empty", FLEET,
     {"builder-1.yaml": AWS_NODE + "adopt:\n"},
     "builder-1.yaml", ["adopt", "different provider"], []),
    ("foreign provider block with contents", FLEET,
     {"builder-1.yaml": AWS_NODE +
        "proxmox:\n  node: pve\n  storage: local-lvm\n  cores: 8\n"
        "  memory_mb: 32768\n  root_gb: 40\n  data_gb: 500\n"},
     "builder-1.yaml", ["proxmox", "different provider"], []),
    ("aws block has an unknown key", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("  region: us-east-2\n",
                                         "  region: us-east-2\n  jail: yes\n")},
     "builder-1.yaml", ["jail"], []),
    ("aws root_gb not an integer", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("root_gb: 40", "root_gb: forty")},
     "builder-1.yaml", ["aws.root_gb"], []),
    ("tools missing", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]\n", "")},
     "builder-1.yaml", ["tools"], []),
    ("tools empty", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]", "tools: []")},
     "builder-1.yaml", ["tools"], []),
    ("unknown tool", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]", "tools: [emacs]")},
     "builder-1.yaml", ["tools", "emacs"], []),
    ("a token in tools is not echoed", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]", f"tools: [{GH_TOKEN}]")},
     "builder-1.yaml", ["tools"], [GH_TOKEN]),
    ("duplicate tool", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]", "tools: [codex, codex]")},
     "builder-1.yaml", ["tools", "duplicate"], []),
    ("paseo without a provider tool", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("tools: [codex, paseo]", "tools: [paseo]")},
     "builder-1.yaml", ["tools", "paseo"], []),
    ("os value that is a token is not echoed", FLEET,
     {"builder-1.yaml": AWS_NODE.replace("os: fedora", f"os: {GH_TOKEN}")},
     "builder-1.yaml", ["os"], [GH_TOKEN]),
    ("kache block is not a mapping", FLEET,
     {"builder-1.yaml": AWS_NODE + "kache: yes\n"},
     "builder-1.yaml", ["kache"], []),
    ("kache missing its region", FLEET,
     {"builder-1.yaml": AWS_NODE + "kache:\n  bucket: example-build-cache\n"},
     "builder-1.yaml", ["kache.region"], []),
    ("kache bucket that is a glob", FLEET,
     {"builder-1.yaml": AWS_NODE + (
         "kache:\n"
         "  bucket: \"*\"\n"
         "  region: us-east-2\n")},
     "builder-1.yaml", ["kache.bucket", "S3 bucket name", "got '*'"], []),
    ("kache bucket with uppercase letters", FLEET,
     {"builder-1.yaml": AWS_NODE + (
         "kache:\n"
         "  bucket: Example-Cache\n"
         "  region: us-east-2\n")},
     "builder-1.yaml", ["kache.bucket"], []),
    ("template syntax in a node value", FLEET,
     {"builder-1.yaml": AWS_NODE.replace(
         "role: builder", "role: \"{{ lookup('env', 'HOME') }}\"")},
     "builder-1.yaml", ["role", "template syntax"], []),
    ("template syntax in a fleet value",
     FLEET.replace("role: builder\n", 'role: "{{ ansible_hostname }}"\n'),
     None, "fleet.yaml", ["defaults.role", "template syntax"], []),
    ("agentfiles pull_timer not a boolean", FLEET,
     {"builder-1.yaml": AWS_NODE + "agentfiles:\n  pull_timer: yes please\n"},
     "builder-1.yaml", ["pull_timer"], []),
    ("a node file that is empty", FLEET,
     {"builder-1.yaml": ""},
     "builder-1.yaml", ["empty"], []),
    ("duplicate node names across extensions", FLEET,
     {"builder-1.yaml": AWS_NODE, "builder-1.yml": AWS_NODE},
     None, ["name", "more than one node file", "builder-1.yaml", "builder-1.yml"], []),
    ("ssh key spanning two lines",
     FLEET.replace(f"  root: {ROOT_KEY}\n",
                   f"  root: |\n    {ROOT_KEY}\n    {EXEC_KEY}\n"),
     None, "fleet.yaml", ["ssh_keys.root", "single-line"], []),
    ("git block is not a mapping",
     FLEET.replace("git:\n  name: Alex Example\n  email: alex@example.com\n",
                   "git: Alex\n"),
     None, "fleet.yaml", ["git", "mapping"], []),
    ("node git email is malformed", FLEET,
     {"builder-1.yaml": AWS_NODE + "git:\n  email: not-an-email\n"},
     "builder-1.yaml", ["git.email"], []),
    ("node missing git when fleet omits it",
     FLEET.replace("git:\n  name: Alex Example\n  email: alex@example.com\n", ""),
     None, "builder-1.yaml", ["git.name", "missing"], []),
]


class CliRejectionTests(FleetTestCase):
    def setUp(self):
        super().setUp()
        self.case_counter = 0

    def run_case(self, fleet_yaml, nodes):
        # Every case gets its own directory; fleet_yaml=None omits fleet.yaml.
        self.case_counter += 1
        case_dir = Path(self.temp.name) / f"case-{self.case_counter}"
        write_fleet(case_dir, fleet_yaml, nodes)
        return self.run_cli(str(case_dir))

    def test_rejections(self):
        for name, fleet_yaml, nodes, file_name, fragments, forbidden in CLI_CASES:
            with self.subTest(case=name):
                node_files = DEFAULT_NODES if nodes is None else nodes
                result = self.run_case(fleet_yaml, node_files)
                self.assertNotEqual(0, result.returncode)
                lines = result.stderr.splitlines()
                found = any(
                    (file_name is None or file_name in line)
                    and all(fragment in line for fragment in fragments)
                    for line in lines
                )
                self.assertTrue(
                    found,
                    f"no stderr line names {file_name} and {fragments}:\n{result.stderr}")
                combined = result.stdout + result.stderr
                for secret in forbidden:
                    self.assertNotIn(secret, combined)

    def test_nodes_directory_missing(self):
        self.dir.mkdir(parents=True)
        (self.dir / "fleet.yaml").write_text(FLEET)

        result = self.run_cli(str(self.dir))

        self.assertEqual(1, result.returncode)
        self.assertIn("nodes", result.stderr)


if __name__ == "__main__":
    unittest.main()
