"""Check Keel's AWS module contracts without OpenTofu or network access."""

from pathlib import Path
import re
import unittest


MODULES = Path(__file__).resolve().parents[1] / "keel/tofu/modules"
NETWORK = MODULES / "aws-network"
NODE = MODULES / "aws-node"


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
        node = self.block(NODE, "main.tf", 'resource "aws_instance" "node"')
        self.assertIn("var.ami_id == null ? data.aws_ami.fedora[0].id : var.ami_id", node)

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
