mock_provider "aws" {}

variables {
  name              = "test-1"
  subnet_id         = "subnet-12345678"
  security_group_id = "sg-12345678"
  instance_type     = "t3.medium"
  # Skips the Fedora AMI lookup (and its postcondition) so these runs stay
  # focused on the Kache IAM resources.
  ami_id               = "ami-kachetest"
  root_ssh_public_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e/CRAz5WlDCD/V9Dsn6Vm test@example"]
  exec_ssh_public_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGR8iRDiPApHwnPHbHcqwgDkumS1eQMC10k9B/c+nYBt test@example"]
}

run "explicit_true_with_an_arn_creates_the_profile" {
  command = plan

  variables {
    kache_bucket_arn     = "arn:aws:s3:::test-kache"
    enable_kache_profile = true
  }

  assert {
    condition = alltrue([
      length(aws_iam_role.kache) == 1,
      length(aws_iam_role_policy.kache) == 1,
      length(aws_iam_instance_profile.kache) == 1,
    ])
    error_message = "Expected enable_kache_profile = true to create the role, policy, and instance profile."
  }

  assert {
    condition     = aws_instance.node.iam_instance_profile == one(aws_iam_instance_profile.kache[*].name)
    error_message = "Expected the instance to wear the Kache instance profile."
  }
}

run "explicit_false_creates_nothing_even_with_an_arn" {
  command = plan

  variables {
    kache_bucket_arn     = "arn:aws:s3:::test-kache"
    enable_kache_profile = false
  }

  assert {
    condition = alltrue([
      length(aws_iam_role.kache) == 0,
      length(aws_iam_role_policy.kache) == 0,
      length(aws_iam_instance_profile.kache) == 0,
    ])
    error_message = "Expected enable_kache_profile = false to skip the Kache IAM resources despite the ARN."
  }
}

run "null_with_an_arn_keeps_the_profile" {
  command = plan

  variables {
    kache_bucket_arn = "arn:aws:s3:::test-kache"
  }

  assert {
    condition = alltrue([
      length(aws_iam_role.kache) == 1,
      length(aws_iam_role_policy.kache) == 1,
      length(aws_iam_instance_profile.kache) == 1,
    ])
    error_message = "Expected a literal ARN alone to keep creating the Kache IAM resources."
  }
}

run "null_without_an_arn_stays_profile_free" {
  command = plan

  assert {
    condition = alltrue([
      length(aws_iam_role.kache) == 0,
      length(aws_iam_role_policy.kache) == 0,
      length(aws_iam_instance_profile.kache) == 0,
    ])
    error_message = "Expected no ARN and no switch to keep the node profile-free."
  }
}

run "true_with_a_null_arn_is_rejected" {
  command = plan

  variables {
    enable_kache_profile = true
  }

  expect_failures = [
    aws_iam_role.kache,
  ]
}
