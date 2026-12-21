mock_provider "aws" {}

variables {
  name                 = "test-1"
  subnet_id            = "subnet-12345678"
  security_group_id    = "sg-12345678"
  instance_type        = "t3.medium"
  root_ssh_public_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEviS/fXQC+TwTTpTsj6Zc4e/CRAz5WlDCD/V9Dsn6Vm test@example"]
  exec_ssh_public_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGR8iRDiPApHwnPHbHcqwgDkumS1eQMC10k9B/c+nYBt test@example"]
}

run "accepts_stable_fedora_45_image_by_default" {
  command = plan

  override_data {
    target = data.aws_ami.fedora[0]
    values = {
      id   = "ami-fedora45"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-45-20261221.0"
    }
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  assert {
    condition     = aws_instance.node.ami == "ami-fedora45"
    error_message = "Expected instance to use the matched Fedora 45 AMI."
  }

  assert {
    condition     = contains(yamldecode(aws_instance.node.user_data).packages, "python3-libdnf5")
    error_message = "Expected cloud-init packages to include python3-libdnf5."
  }
}

run "accepts_stable_fedora_44_when_pinned_to_44" {
  command = plan

  variables {
    fedora_release = 44
  }

  override_data {
    target = data.aws_ami.fedora[0]
    values = {
      id   = "ami-fedora44"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-44-20261221.0"
    }
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  assert {
    condition     = aws_instance.node.ami == "ami-fedora44"
    error_message = "Expected instance to use the matched Fedora 44 AMI."
  }
}

run "rejects_eln_image_in_postcondition" {
  command = plan

  override_data {
    target = data.aws_ami.fedora[0]
    values = {
      id   = "ami-eln"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-ELN-20261221.1"
    }
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  expect_failures = [
    data.aws_ami.fedora,
  ]
}

run "rejects_rawhide_image_in_postcondition" {
  command = plan

  override_data {
    target = data.aws_ami.fedora[0]
    values = {
      id   = "ami-rawhide"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-Rawhide-20261221.0"
    }
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  expect_failures = [
    data.aws_ami.fedora,
  ]
}

run "rejects_mismatched_release_in_postcondition" {
  command = plan

  override_data {
    target = data.aws_ami.fedora[0]
    values = {
      id   = "ami-fedora44"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-44-20261221.0"
    }
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  expect_failures = [
    data.aws_ami.fedora,
  ]
}

run "rejects_zero_fedora_release" {
  command = plan

  variables {
    fedora_release = 0
  }

  expect_failures = [
    var.fedora_release,
  ]
}

run "rejects_negative_fedora_release" {
  command = plan

  variables {
    fedora_release = -1
  }

  expect_failures = [
    var.fedora_release,
  ]
}

run "rejects_fractional_fedora_release" {
  command = plan

  variables {
    fedora_release = 45.5
  }

  expect_failures = [
    var.fedora_release,
  ]
}

run "ami_id_overrides_the_lookup" {
  command = plan

  variables {
    ami_id = "ami-explicit123"
  }

  override_data {
    target = data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }

  assert {
    condition     = aws_instance.node.ami == "ami-explicit123"
    error_message = "Expected ami_id to override the Fedora AMI lookup."
  }

  assert {
    condition     = length(data.aws_ami.fedora) == 0
    error_message = "Expected ami_id override to skip the aws_ami lookup."
  }
}
