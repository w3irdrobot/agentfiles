# One AWS node: a Fedora instance with an encrypted gp3 root volume, a
# separate encrypted gp3 data volume (one Btrfs filesystem once configured,
# per D-008), an instance profile for the node's Kache bucket, and cloud-init
# that installs the fleet's SSH public keys. No secret is an input or output.

# The AMI lookup has not been run against a live account, so the owner and
# name regex are variables a caller can override. The coarse name filter
# keeps the API response small; name_regex is what excludes prerelease
# Fedora images (the API has no regex filter of its own).
data "aws_ami" "fedora" {
  most_recent = true
  owners      = var.ami_owners
  name_regex  = var.ami_name_regex

  filter {
    name   = "name"
    values = ["Fedora-Cloud-Base-AmazonEC2.x86_64-*"]
  }
}

resource "aws_security_group" "bootstrap" {
  description = "Bootstrap SSH for ${var.name}; removed once the node answers over the tailnet (D-009)"
  name        = "${var.name}-bootstrap"
  vpc_id      = var.vpc_id

  egress {
    cidr_blocks = ["0.0.0.0/0"]
    description = "All outbound"
    from_port   = 0
    protocol    = "-1"
    to_port     = 0
  }

  tags = {
    Name = "${var.name}-bootstrap"
  }
}

# The rule exists only while a bootstrap CIDR is set; keel-configure clears
# the node's entry and the rule disappears from the plan.
resource "aws_security_group_rule" "bootstrap_ssh" {
  cidr_blocks       = [var.ssh_cidr]
  count             = var.ssh_cidr == null ? 0 : 1
  description       = "SSH from the operator address during bootstrap"
  from_port         = 22
  protocol          = "tcp"
  security_group_id = aws_security_group.bootstrap.id
  to_port           = 22
  type              = "ingress"
}

# The instance profile grants access to the node's Kache bucket, so the node
# carries no cache credentials on disk. No bucket, no profile. IAM names
# are account-global, so they carry the fleet's prefix to keep two fleets
# with the same node name from colliding.
resource "aws_iam_role" "node" {
  count = var.kache_bucket == null ? 0 : 1

  assume_role_policy = jsonencode({
    Statement = [{
      Action = "sts:AssumeRole"
      Effect = "Allow"
      Principal = {
        Service = "ec2.amazonaws.com"
      }
    }]
    Version = "2012-10-17"
  })
  name = "${var.name_prefix}-${var.name}-kache"
}

resource "aws_iam_role_policy" "kache" {
  count = var.kache_bucket == null ? 0 : 1

  name = "kache-bucket"
  policy = jsonencode({
    Statement = [
      {
        Action   = "s3:ListBucket"
        Effect   = "Allow"
        Resource = "arn:aws:s3:::${var.kache_bucket}"
      },
      {
        Action = [
          "s3:DeleteObject",
          "s3:GetObject",
          "s3:PutObject",
        ]
        Effect   = "Allow"
        Resource = "arn:aws:s3:::${var.kache_bucket}/*"
      },
    ]
    Version = "2012-10-17"
  })
  role = aws_iam_role.node[count.index].id
}

resource "aws_iam_instance_profile" "node" {
  count = var.kache_bucket == null ? 0 : 1

  name = "${var.name_prefix}-${var.name}-kache"
  role = aws_iam_role.node[count.index].name
}

# Cloud-init does the least it can: accounts for root and the execution
# user, each with the fleet's public key for that role, and nothing secret.
# Its behavior on a booted instance is unverified. The rest of the setup is
# left to the configure step.
locals {
  cloud_init = "#cloud-config\n${yamlencode({
    disable_root = false
    ssh_pwauth   = false
    users = [
      {
        name                = "root"
        ssh_authorized_keys = [var.ssh_root_key]
      },
      {
        name                = var.execution_user
        shell               = "/bin/bash"
        ssh_authorized_keys = [var.ssh_execution_key]
        sudo                = false
      },
    ]
  })}"
}

resource "aws_instance" "node" {
  ami                         = data.aws_ami.fedora.id
  associate_public_ip_address = true
  instance_type               = var.instance_type
  iam_instance_profile        = var.kache_bucket == null ? null : aws_iam_instance_profile.node[0].name
  subnet_id                   = var.subnet_id
  user_data                   = local.cloud_init

  # A node keeps the image it was built from; a newer Fedora AMI must not
  # replace it on the next plan. New nodes still get the current image.
  lifecycle {
    ignore_changes = [ami]
  }

  vpc_security_group_ids = [
    var.members_security_group_id,
    aws_security_group.bootstrap.id,
  ]

  root_block_device {
    encrypted   = true
    volume_size = var.root_gb
    volume_type = "gp3"
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = {
    Name = var.name
  }
}

# Every node has a data volume (D-008); it lands in the instance's
# availability zone. On Nitro instances the volume shows up as an NVMe
# device whatever name we attach it under — the guest never sees the
# attachment name, only the volume ID as the device's NVMe serial — so the
# module outputs the volume ID and the base role resolves it to a device
# on the node.
resource "aws_ebs_volume" "data" {
  availability_zone = aws_instance.node.availability_zone
  encrypted         = true
  size              = var.data_gb
  type              = "gp3"

  tags = {
    Name = "${var.name}-data"
  }
}

resource "aws_volume_attachment" "data" {
  device_name = var.data_device_name
  instance_id = aws_instance.node.id
  volume_id   = aws_ebs_volume.data.id
}
