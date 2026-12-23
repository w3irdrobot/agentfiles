locals {
  fedora_ami_name_regex = "^Fedora-Cloud-Base-AmazonEC2\\.[a-z0-9_]+-${var.fedora_release}-[0-9]{8}\\.[0-9]+$"
  # enable_kache_profile, when set, decides the count at plan time so a fleet
  # whose bucket ARN is still unknown (bucket created in the same apply)
  # can plan in one pass. Null keeps the ARN-derived rule for existing fleets.
  manage_kache_profile = var.enable_kache_profile != null ? var.enable_kache_profile : var.kache_bucket_arn != null
  node_tags = merge(
    {
      "keel:node" = var.name
      "keel:os"   = "fedora"
    },
    var.purpose == null ? {} : { "keel:purpose" = var.purpose },
  )
}

data "aws_ami" "fedora" {
  count       = var.ami_id == null ? 1 : 0
  most_recent = true
  owners      = ["125523088429"]
  name_regex  = local.fedora_ami_name_regex

  filter {
    name   = "name"
    values = ["Fedora-Cloud-Base-AmazonEC2.*-${var.fedora_release}-*"]
  }

  filter {
    name   = "architecture"
    values = [var.architecture]
  }

  lifecycle {
    postcondition {
      condition     = can(regex(local.fedora_ami_name_regex, self.name))
      error_message = "Expected a stable Fedora ${var.fedora_release} AMI name, got ${self.name}."
    }
  }
}

data "aws_subnet" "node" {
  id = var.subnet_id
}

resource "aws_instance" "node" {
  ami                    = var.ami_id == null ? data.aws_ami.fedora[0].id : var.ami_id
  instance_type          = var.instance_type
  subnet_id              = var.subnet_id
  vpc_security_group_ids = [var.security_group_id]
  iam_instance_profile   = one(aws_iam_instance_profile.kache[*].name)

  # Cloud-init creates users and installs keys on first boot.
  user_data = templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
    exec_user            = var.exec_user
    root_ssh_public_keys = var.root_ssh_public_keys
    exec_ssh_public_keys = var.exec_ssh_public_keys
  })

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    volume_size = var.root_gb
  }

  tags = merge(local.node_tags, { Name = var.name })

  # AMI and user data apply at creation only. A newer Fedora image or a change
  # to keys/ must not replace a running node; keel configure syncs keys, and
  # replacing a node takes an explicit -replace.
  lifecycle {
    ignore_changes = [ami, user_data]
  }
}

resource "aws_ebs_volume" "data" {
  # Keep the volume tied to the subnet's zone across instance replacements.
  availability_zone = data.aws_subnet.node.availability_zone
  encrypted         = true
  type              = "gp3"
  size              = var.data_gb

  tags = merge(local.node_tags, { Name = "${var.name}-data" })
}

resource "aws_volume_attachment" "data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.node.id
}

resource "aws_iam_role" "kache" {
  count = local.manage_kache_profile ? 1 : 0

  path                 = var.iam_path
  permissions_boundary = var.iam_permissions_boundary

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })

  tags = merge(local.node_tags, { Name = "${var.name}-kache" })

  lifecycle {
    precondition {
      condition     = var.kache_bucket_arn != null
      error_message = "enable_kache_profile = true requires kache_bucket_arn; pass the fleet's Kache bucket ARN or leave enable_kache_profile null."
    }
  }
}

resource "aws_iam_role_policy" "kache" {
  count = local.manage_kache_profile ? 1 : 0
  name  = "kache-s3"
  role  = aws_iam_role.kache[count.index].name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:GetBucketLocation",
          "s3:ListBucket",
        ]
        Resource = var.kache_bucket_arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:AbortMultipartUpload",
        ]
        Resource = "${var.kache_bucket_arn}/*"
      }
    ]
  })
}

resource "aws_iam_instance_profile" "kache" {
  count = local.manage_kache_profile ? 1 : 0
  path  = var.iam_path
  role  = aws_iam_role.kache[count.index].name

  tags = merge(local.node_tags, { Name = "${var.name}-kache" })
}
