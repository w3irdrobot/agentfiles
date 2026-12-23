"""Check Keel's AWS module contracts.

The HCL contract tests run offline without OpenTofu. The OpenTofu test
suites under aws-node/tests/ and aws-kache-bucket/tests/, plus an offline
plan of the aws-fleet template, run when KEEL_TOOLS provides tofu.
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
TEMPLATE_FLEET = Path(__file__).resolve().parents[1] / "keel/templates/aws-fleet"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
NETWORK = MODULES / "aws-network"
NODE = MODULES / "aws-node"
KACHE_BUCKET = MODULES / "aws-kache-bucket"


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

    def test_kache_profile_count_is_known_at_plan_time(self):
        bucket = self.block(NODE, "variables.tf", 'variable "kache_bucket_arn"')
        self.assertRegex(bucket, r"(?m)^\s*default\s*= null$")

        switch = self.block(NODE, "variables.tf", 'variable "enable_kache_profile"')
        self.assertRegex(switch, r"(?m)^\s*type\s*= bool$")
        self.assertRegex(switch, r"(?m)^\s*default\s*= null$")

        # A set switch must decide the count on its own, so an unknown bucket
        # ARN on a fresh fleet's first plan cannot make the count unknown.
        locals_block = self.block(NODE, "main.tf", "locals")
        self.assertIn(
            "manage_kache_profile = var.enable_kache_profile != null"
            " ? var.enable_kache_profile : var.kache_bucket_arn != null",
            locals_block,
        )

        role = self.block(NODE, "main.tf", 'resource "aws_iam_role" "kache"')
        precondition = role.split("precondition {\n", 1)[1].split("\n    }", 1)[0]
        self.assertRegex(
            precondition, r"(?m)^\s*condition\s*= var\.kache_bucket_arn != null$"
        )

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

    def test_kache_identity_takes_an_iam_path_and_boundary(self):
        path = self.block(NODE, "variables.tf", 'variable "iam_path"')
        self.assertRegex(path, r'(?m)^\s*default\s*= "/"$')
        boundary = self.block(NODE, "variables.tf", 'variable "iam_permissions_boundary"')
        self.assertRegex(boundary, r"(?m)^\s*default\s*= null$")

        role = self.block(NODE, "main.tf", 'resource "aws_iam_role" "kache"')
        self.assertRegex(role, r"(?m)^\s*path\s*= var\.iam_path$")
        self.assertRegex(role, r"(?m)^\s*permissions_boundary = var\.iam_permissions_boundary$")
        profile = self.block(NODE, "main.tf", 'resource "aws_iam_instance_profile" "kache"')
        self.assertRegex(profile, r"(?m)^\s*path\s*= var\.iam_path$")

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

    def test_kache_bucket_name_stays_a_valid_bucket_prefix(self):
        name = self.block(KACHE_BUCKET, "variables.tf", 'variable "name"')
        self.assertIn(
            'can(regex("^[a-z][a-z0-9-]{0,29}$", var.name)) && !endswith(var.name, "-")',
            name,
        )

    def test_kache_bucket_defaults_to_destroyable_30_day_cache(self):
        force_destroy = self.block(KACHE_BUCKET, "variables.tf", 'variable "force_destroy"')
        self.assertRegex(force_destroy, r"(?m)^\s*type\s*= bool$")
        self.assertRegex(force_destroy, r"(?m)^\s*default\s*= true$")

        expiration = self.block(KACHE_BUCKET, "variables.tf", 'variable "expiration_days"')
        self.assertRegex(expiration, r"(?m)^\s*default\s*= 30$")
        self.assertIn(
            "var.expiration_days >= 0 && floor(var.expiration_days) == var.expiration_days",
            expiration,
        )

        abort = self.block(KACHE_BUCKET, "variables.tf", 'variable "abort_multipart_days"')
        self.assertRegex(abort, r"(?m)^\s*default\s*= 7$")
        self.assertIn(
            "var.abort_multipart_days >= 1 && floor(var.abort_multipart_days) == var.abort_multipart_days",
            abort,
        )

    def test_kache_bucket_is_named_by_prefix_and_destroyable(self):
        bucket = self.block(KACHE_BUCKET, "main.tf", 'resource "aws_s3_bucket" "kache"')
        self.assertIn('bucket_prefix = "${var.name}-kache-"', bucket)
        self.assertIn("force_destroy = var.force_destroy", bucket)
        self.assertIn('tags = {\n    Name = "${var.name}-kache"\n  }', bucket)

    def test_kache_bucket_locks_itself_down(self):
        ownership = self.block(
            KACHE_BUCKET, "main.tf", 'resource "aws_s3_bucket_ownership_controls" "kache"'
        )
        self.assertIn('object_ownership = "BucketOwnerEnforced"', ownership)

        public_block = self.block(
            KACHE_BUCKET, "main.tf", 'resource "aws_s3_bucket_public_access_block" "kache"'
        )
        for flag in (
            "block_public_acls",
            "block_public_policy",
            "ignore_public_acls",
            "restrict_public_buckets",
        ):
            with self.subTest(flag=flag):
                self.assertRegex(public_block, rf"(?m)^\s*{flag}\s+= true$")

    def test_kache_bucket_encrypts_with_sse_s3_and_bucket_keys(self):
        sse = self.block(
            KACHE_BUCKET,
            "main.tf",
            'resource "aws_s3_bucket_server_side_encryption_configuration" "kache"',
        )
        self.assertIn('sse_algorithm = "AES256"', sse)
        self.assertIn("bucket_key_enabled = true", sse)

    def test_kache_bucket_bounds_its_cache_with_lifecycle_rules(self):
        lifecycle = self.block(
            KACHE_BUCKET, "main.tf", 'resource "aws_s3_bucket_lifecycle_configuration" "kache"'
        )
        self.assertIn('id     = "kache-cache-retention"', lifecycle)
        self.assertIn('status = "Enabled"', lifecycle)
        self.assertIn("filter {}", lifecycle)
        self.assertIn("for_each = var.expiration_days > 0 ? [var.expiration_days] : []", lifecycle)
        self.assertIn("days = expiration.value", lifecycle)
        self.assertIn("days_after_initiation = var.abort_multipart_days", lifecycle)

    def test_kache_bucket_policy_denies_non_tls_requests(self):
        policy = self.block(KACHE_BUCKET, "main.tf", 'resource "aws_s3_bucket_policy" "kache"')
        self.assertIn("count  = var.require_tls_policy ? 1 : 0", policy)
        self.assertIn("depends_on = [aws_s3_bucket_public_access_block.kache]", policy)
        self.assertIn('Effect    = "Deny"', policy)
        self.assertIn('Action    = "s3:*"', policy)
        self.assertIn('Principal = "*"', policy)
        self.assertIn('"aws:SecureTransport" = "false"', policy)
        self.assertIn(
            "Resource = [\n          aws_s3_bucket.kache.arn,\n          \"${aws_s3_bucket.kache.arn}/*\",\n        ]",
            policy,
        )

    def test_kache_bucket_tls_policy_defaults_on_and_keeps_its_address(self):
        switch = self.block(KACHE_BUCKET, "variables.tf", 'variable "require_tls_policy"')
        self.assertRegex(switch, r"(?m)^\s*type\s*= bool$")
        self.assertRegex(switch, r"(?m)^\s*default\s*= true$")

        moved = self.block(KACHE_BUCKET, "main.tf", "moved")
        self.assertIn("from = aws_s3_bucket_policy.kache\n", moved)
        self.assertIn("to   = aws_s3_bucket_policy.kache[0]", moved)

    def test_kache_bucket_exports_its_coordinates(self):
        for output, attribute in (
            ("bucket_name", "bucket"),
            ("bucket_arn", "arn"),
            ("bucket_region", "region"),
        ):
            with self.subTest(output=output):
                block = self.block(KACHE_BUCKET, "outputs.tf", f'output "{output}"')
                self.assertIn(f"value       = aws_s3_bucket.kache.{attribute}", block)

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
class AwsTofuTestSuites(unittest.TestCase):
    """Run the .tftest.hcl suites offline against tofu from KEEL_TOOLS."""

    def run_tofu(self, directory):
        init = subprocess.run(
            [str(KEEL_TOFU), "init", "-backend=false", "-input=false", "-no-color"],
            cwd=directory,
            capture_output=True,
            text=True,
        )
        self.assertEqual(init.returncode, 0, msg=init.stdout + init.stderr)

        test = subprocess.run(
            [str(KEEL_TOFU), "test", "-no-color"],
            cwd=directory,
            capture_output=True,
            text=True,
        )
        self.assertEqual(test.returncode, 0, msg=test.stdout + test.stderr)

    def run_module_suite(self, module):
        with tempfile.TemporaryDirectory() as tmp:
            module_copy = Path(tmp) / module.name
            shutil.copytree(
                module,
                module_copy,
                ignore=shutil.ignore_patterns(".terraform", ".terraform.lock.hcl"),
            )
            self.run_tofu(module_copy)

    def test_aws_node_tofu_tests_pass(self):
        self.run_module_suite(NODE)

    def test_aws_kache_bucket_tofu_tests_pass(self):
        self.run_module_suite(KACHE_BUCKET)

    def test_fleet_template_plans_with_an_unknown_bucket_arn(self):
        """A fleet scaffolded today plans in one pass: the bucket ARN is
        unknown on the first plan, and the profile count must not be."""
        with tempfile.TemporaryDirectory() as tmp:
            fleet = self.offline_fleet(Path(tmp) / "fleet")
            self.run_tofu(fleet)

    def offline_fleet(self, target):
        """Copy the fleet template rewired for an offline plan: module
        sources point at this checkout, and the aws provider gets mock
        credentials with skip_* flags so planning touches no AWS API."""
        target.mkdir()
        for name in ("main.tf", "variables.tf", "versions.tf", "outputs.tf"):
            shutil.copy(TEMPLATE_FLEET / name, target / name)

        main = (target / "main.tf").read_text()
        for module in ("aws-network", "aws-kache-bucket", "aws-node"):
            git_source = (
                'source = "git::https://github.com/w3irdrobot/agentfiles.git'
                f'//keel/tofu/modules/{module}?ref=@KEEL_REF@"'
            )
            self.assertIn(git_source, main)
            main = main.replace(git_source, f'source = "{MODULES / module}"')
        provider = 'provider "aws" {\n'
        self.assertIn(provider, main)
        main = main.replace(
            provider,
            provider
            + '  access_key                  = "mock"\n'
            '  secret_key                  = "mock"\n'
            '  skip_credentials_validation = true\n'
            '  skip_requesting_account_id  = true\n'
            '  skip_metadata_api_check     = true\n',
            1,
        )
        (target / "main.tf").write_text(main)

        # The template reads its SSH keys from keys/<user>/*.pub.
        for user in ("root", "agent"):
            keys = target / "keys" / user
            keys.mkdir(parents=True)
            (keys / "alex.pub").write_text(
                "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e"
                "/CRAz5WlDCD/V9Dsn6Vm test@example\n"
            )

        tests = target / "tests"
        tests.mkdir()
        fixture = FIXTURES / "aws_fleet_plan.tftest.hcl"
        shutil.copy(fixture, tests / fixture.name)
        return target
