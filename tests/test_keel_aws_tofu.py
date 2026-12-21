"""Check Keel's AWS module contracts.

The HCL contract tests run offline without OpenTofu. The OpenTofu test suite
under aws-node/tests/ runs when KEEL_TOOLS provides tofu.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml


MODULES = Path(__file__).resolve().parents[1] / "keel/tofu/modules"
NETWORK = MODULES / "aws-network"
NODE = MODULES / "aws-node"


def keel_tools_tofu():
    tools = os.environ.get("KEEL_TOOLS")
    if not tools:
        return None
    binary = Path(tools) / "bin" / "tofu"
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary.resolve()
    return None


KEEL_TOFU = keel_tools_tofu()

# Observed in us-east-2 on 2026-12-21 via aws ec2 describe-images --owners 125523088429.
OBSERVED_FEDORA_AMI_NAMES = (
    "Fedora-Cloud-Base-AmazonEC2.x86_64-ELN-20261221.1",
    "Fedora-Cloud-Base-AmazonEC2.x86_64-ELN-20261221.0",
    "Fedora-Cloud-Base-AmazonEC2.x86_64-Rawhide-20261221.0",
    "Fedora-Cloud-Base-AmazonEC2.x86_64-45-20261221.0",
    "Fedora-Cloud-Base-AmazonEC2.x86_64-44-20261221.0",
)


class AwsTofuTests(unittest.TestCase):
    def block(self, module, filename, header):
        """Return the body of a top-level block, up to its closing brace."""
        source = (module / filename).read_text()
        start = f"{header} {{\n"
        self.assertIn(start, source)
        return source.split(start, 1)[1].split("\n}", 1)[0]

    def test_network_defaults_to_self_only_ingress(self):
        bootstrap = self.block(NETWORK, "variables.tf", 'variable "bootstrap_ssh_cidr"')
        self.assertRegex(bootstrap, r"(?m)^\s*default\s*= null$")

        group = self.block(NETWORK, "main.tf", 'resource "aws_security_group" "nodes"')
        ingress = re.findall(r"(?ms)^  ingress \{\n(.*?)^  \}", group)
        self.assertEqual(len(ingress), 1)
        self.assertRegex(ingress[0], r"\bself\s*= true")
        self.assertNotRegex(ingress[0], r"\b(?:ipv6_)?cidr_blocks\b")

        self.assertRegex(group, r'(?m)^  dynamic "ingress" \{$')
        self.assertIn("var.bootstrap_ssh_cidr == null ? [] : [var.bootstrap_ssh_cidr]", group)

    def test_bootstrap_ssh_accepts_only_a_single_ipv4_host(self):
        bootstrap = self.block(NETWORK, "variables.tf", 'variable "bootstrap_ssh_cidr"')
        self.assertIn('cidrnetmask(var.bootstrap_ssh_cidr) == "255.255.255.255"', bootstrap)

        group = self.block(NETWORK, "main.tf", 'resource "aws_security_group" "nodes"')
        ssh = group.split('dynamic "ingress" {\n', 1)[1].split("\n  }", 1)[0]
        self.assertRegex(ssh, r"\bfrom_port\s*= 22\b")
        self.assertRegex(ssh, r"\bto_port\s*= 22\b")
        self.assertRegex(ssh, r'\bprotocol\s*= "tcp"')
        self.assertRegex(ssh, r"\bcidr_blocks\s*= \[ingress.value\]")
        self.assertNotIn("0.0.0.0/0", ssh)

    def test_node_requires_imdsv2(self):
        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertRegex(node, r'metadata_options \{\s+http_tokens\s*= "required"')

    def test_node_uses_encrypted_gp3_volumes(self):
        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        root = node.split("root_block_device {\n", 1)[1].split("\n  }", 1)[0]
        self.assertRegex(root, r"\bencrypted\s*= true")
        self.assertRegex(root, r'\bvolume_type\s*= "gp3"')

        data = self.block(NODE, "main.tf", 'resource "aws_ebs_volume" "data"')
        self.assertRegex(data, r"\bencrypted\s*= true")
        self.assertRegex(data, r'\btype\s*= "gp3"')

    def test_kache_identity_is_disabled_by_default(self):
        bucket = self.block(NODE, "variables.tf", 'variable "kache_bucket_arn"')
        self.assertRegex(bucket, r"(?m)^\s*default\s*= null$")

        locals_block = self.block(NODE, "main.tf", "locals")
        self.assertRegex(locals_block, r"manage_kache_profile\s*= var.kache_bucket_arn != null")

    def test_kache_identity_resources_follow_the_bucket(self):
        for resource_type in ("aws_iam_role", "aws_iam_role_policy", "aws_iam_instance_profile"):
            with self.subTest(resource_type=resource_type):
                resource = self.block(NODE, "main.tf", f'resource "{resource_type}" "kache"')
                self.assertRegex(resource, r"\bcount\s*= local.manage_kache_profile \? 1 : 0")

        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertRegex(
            node,
            r"iam_instance_profile\s*= one\(aws_iam_instance_profile.kache\[\*\].name\)",
        )

    def test_kache_policy_is_scoped_to_the_bucket(self):
        policy = self.block(NODE, "main.tf", 'resource "aws_iam_role_policy" "kache"')
        self.assertRegex(policy, r"(?m)^\s*Resource\s*= var.kache_bucket_arn$")
        self.assertRegex(policy, r'(?m)^\s*Resource\s*= "\$\{var.kache_bucket_arn\}/\*"$')

    def test_node_exec_user_defaults_to_agent(self):
        exec_user = self.block(NODE, "variables.tf", 'variable "exec_user"')
        self.assertRegex(exec_user, r'(?m)^\s*default\s*= "agent"$')
        self.assertIn('!contains(["root", "default"], var.exec_user)', exec_user)
        self.assertIn('can(regex("^[a-z_][a-z0-9_-]{0,31}$", var.exec_user))', exec_user)

    def test_node_requires_non_empty_root_and_exec_ssh_key_lists(self):
        variables = (NODE / "variables.tf").read_text()
        self.assertNotIn('variable "ssh_public_keys"', variables)

        for name in ("root_ssh_public_keys", "exec_ssh_public_keys"):
            with self.subTest(variable=name):
                block = self.block(NODE, "variables.tf", f'variable "{name}"')
                self.assertRegex(block, r"(?m)^\s*type\s*= list\(string\)$")
                self.assertRegex(block, rf"(?m)^\s*condition\s*= length\(var\.{name}\) > 0$")

    def test_node_tags_include_node_os_and_optional_purpose(self):
        purpose = self.block(NODE, "variables.tf", 'variable "purpose"')
        self.assertRegex(purpose, r"(?m)^\s*type\s*= string$")
        self.assertRegex(purpose, r"(?m)^\s*default\s*= null$")

        locals_block = self.block(NODE, "main.tf", "locals")
        self.assertRegex(locals_block, r'(?m)^\s*"keel:node"\s*= var\.name$')
        self.assertRegex(locals_block, r'(?m)^\s*"keel:os"\s*= "fedora"$')
        self.assertIn(
            'var.purpose == null ? {} : { "keel:purpose" = var.purpose }',
            locals_block,
        )

    def test_node_resources_carry_name_and_node_tags(self):
        tagged_resources = (
            ("aws_instance", "node", "var.name"),
            ("aws_ebs_volume", "data", '"${var.name}-data"'),
            ("aws_iam_role", "kache", '"${var.name}-kache"'),
            ("aws_iam_instance_profile", "kache", '"${var.name}-kache"'),
        )
        for resource_type, name, expected_name_tag in tagged_resources:
            with self.subTest(resource=f"{resource_type}.{name}"):
                resource = self.block(NODE, "main.tf", f'resource "{resource_type}" "{name}"')
                expected_tags = f"tags = merge(local.node_tags, {{ Name = {expected_name_tag} }})"
                self.assertIn(expected_tags, resource)

    def test_node_keeps_its_ami_and_user_data_after_creation(self):
        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertNotIn("user_data_replace_on_change", node)

        lifecycle = re.findall(r"(?ms)^  lifecycle \{\n(.*?)^  \}", node)
        self.assertEqual(len(lifecycle), 1)
        self.assertRegex(lifecycle[0], r"(?m)^\s*ignore_changes\s*= \[ami, user_data\]$")

    def test_node_keeps_the_ami_id_override(self):
        ami_id = self.block(NODE, "variables.tf", 'variable "ami_id"')
        self.assertIn("fedora_release", ami_id)

        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertIn("var.ami_id == null ? data.aws_ami.fedora[0].id : var.ami_id", node)

    def test_node_pins_fedora_release_to_45_with_positive_integer_validation(self):
        release = self.block(NODE, "variables.tf", 'variable "fedora_release"')
        self.assertRegex(release, r"(?m)^\s*type\s*= number$")
        self.assertRegex(release, r"(?m)^\s*default\s*= 45$")
        self.assertIn(
            "var.fedora_release >= 1 && floor(var.fedora_release) == var.fedora_release",
            release,
        )

    def test_node_ami_lookup_filters_and_postconditions_the_fedora_release(self):
        ami = self.block(NODE, "main.tf", 'data "aws_ami" "fedora"')
        self.assertRegex(ami, r"(?m)^\s*most_recent\s*= true$")
        self.assertRegex(ami, r'(?m)^\s*owners\s*= \["125523088429"\]$')
        self.assertRegex(ami, r"(?m)^\s*name_regex\s*= local\.fedora_ami_name_regex$")
        self.assertIn('values = ["Fedora-Cloud-Base-AmazonEC2.*-${var.fedora_release}-*"]', ami)
        self.assertIn("values = [var.architecture]", ami)

        postcondition = ami.split("postcondition {\n", 1)[1].split("\n    }", 1)[0]
        self.assertRegex(
            postcondition,
            r"(?m)^\s*condition\s*= can\(regex\(local\.fedora_ami_name_regex, self\.name\)\)$",
        )
        self.assertIn("${var.fedora_release}", postcondition)
        self.assertIn("${self.name}", postcondition)

    def test_node_ami_regex_matches_only_the_pinned_fedora_release(self):
        locals_block = self.block(NODE, "main.tf", "locals")
        match = re.search(r'(?m)^\s*fedora_ami_name_regex\s*= "([^"]+)"$', locals_block)
        self.assertIsNotNone(match)
        hcl_pattern = match.group(1).replace("\\\\", "\\")

        pattern_45 = re.compile(hcl_pattern.replace("${var.fedora_release}", "45"))
        matched_45 = [name for name in OBSERVED_FEDORA_AMI_NAMES if pattern_45.match(name)]
        self.assertEqual(matched_45, ["Fedora-Cloud-Base-AmazonEC2.x86_64-45-20261221.0"])
        self.assertIsNone(
            pattern_45.match("Fedora-Cloud-Base-AmazonEC2.x86_64-45_Beta-20261221.0")
        )
        self.assertIsNotNone(
            pattern_45.match("Fedora-Cloud-Base-AmazonEC2.aarch64-45-20261221.0")
        )

        pattern_44 = re.compile(hcl_pattern.replace("${var.fedora_release}", "44"))
        matched_44 = [name for name in OBSERVED_FEDORA_AMI_NAMES if pattern_44.match(name)]
        self.assertEqual(matched_44, ["Fedora-Cloud-Base-AmazonEC2.x86_64-44-20261221.0"])

    def test_cloud_init_installs_python3_libdnf5(self):
        template = (NODE / "templates/cloud-init.yaml.tftpl").read_text()
        rendered = (
            template
            .replace("${jsonencode(exec_user)}", json.dumps("agent"))
            .replace("${jsonencode(root_ssh_public_keys)}", json.dumps(["ssh-ed25519 AAAA root"]))
            .replace("${jsonencode(exec_ssh_public_keys)}", json.dumps(["ssh-ed25519 BBBB agent"]))
            .replace("${exec_user}", "agent")
        )
        parsed = yaml.safe_load(rendered)
        self.assertIn("python3-libdnf5", parsed["packages"])

    def test_node_passes_split_ssh_keys_to_cloud_init(self):
        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertRegex(node, r"(?m)^\s*exec_user\s*= var\.exec_user$")
        self.assertRegex(node, r"(?m)^\s*root_ssh_public_keys\s*= var\.root_ssh_public_keys$")
        self.assertRegex(node, r"(?m)^\s*exec_ssh_public_keys\s*= var\.exec_ssh_public_keys$")
        self.assertNotIn("var.ssh_public_keys", node)

    def test_cloud_init_enables_key_only_ssh_for_both_users(self):
        config = (NODE / "templates/cloud-init.yaml.tftpl").read_text()
        self.assertIn("\nssh_pwauth: false\n", config)
        self.assertIn("\ndisable_root: false\n", config)
        self.assertIn("\nallow_public_ssh_keys: false\n", config)
        self.assertIn("AuthenticationMethods publickey", config)
        self.assertIn("PermitRootLogin prohibit-password", config)

        users = config.split("\nusers:\n", 1)[1].split("\n\n", 1)[0]
        user_entries = re.findall(r"(?m)^  - name: ", users)
        self.assertEqual(len(user_entries), 2)

        root, execution = users.split("  - name: ${jsonencode(exec_user)}\n", 1)
        self.assertIn("  - name: root\n", root)
        self.assertIn("ssh_authorized_keys: ${jsonencode(root_ssh_public_keys)}", root)
        self.assertNotIn("exec_ssh_public_keys", root)
        self.assertIn("ssh_authorized_keys: ${jsonencode(exec_ssh_public_keys)}", execution)
        self.assertNotIn("root_ssh_public_keys", execution)
        self.assertNotIn("jsonencode(ssh_public_keys)", config)

    def test_cloud_init_creates_unprivileged_execution_user(self):
        config = (NODE / "templates/cloud-init.yaml.tftpl").read_text()
        execution = config.split("  - name: ${jsonencode(exec_user)}\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("    sudo: false\n", execution)
        self.assertIn("    lock_passwd: true\n", execution)
        self.assertIn("    shell: /bin/bash", execution)
        self.assertNotIn("groups:", execution)

    def test_cloud_init_sets_ssh_permissions_for_both_users(self):
        config = (NODE / "templates/cloud-init.yaml.tftpl").read_text()
        self.assertIn("[chmod, '0700', /root/.ssh, /home/${exec_user}/.ssh]", config)
        self.assertIn(
            "[chmod, '0600', /root/.ssh/authorized_keys, /home/${exec_user}/.ssh/authorized_keys]",
            config,
        )


@unittest.skipUnless(KEEL_TOFU, "tofu not available in KEEL_TOOLS")
class AwsNodeTofuTestSuite(unittest.TestCase):
    """Run aws-node's .tftest.hcl suite in a temporary copy of the module."""

    def test_aws_node_tofu_tests_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            module_copy = Path(tmp) / "aws-node"
            shutil.copytree(
                NODE,
                module_copy,
                ignore=shutil.ignore_patterns(".terraform", ".terraform.lock.hcl"),
            )

            init = subprocess.run(
                [str(KEEL_TOFU), "init", "-backend=false", "-input=false", "-no-color"],
                cwd=module_copy,
                capture_output=True,
                text=True,
            )
            self.assertEqual(init.returncode, 0, msg=init.stdout + init.stderr)

            test = subprocess.run(
                [str(KEEL_TOFU), "test", "-no-color"],
                cwd=module_copy,
                capture_output=True,
                text=True,
            )
            self.assertEqual(test.returncode, 0, msg=test.stdout + test.stderr)
