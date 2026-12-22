# Plans a freshly scaffolded fleet the way `keel plan --bootstrap-ssh` does on
# day one: the Kache bucket does not exist yet, so its ARN is unknown. The
# provider is the real hashicorp/aws configured with mock credentials and
# skip_* validation flags (patched into main.tf by tests/test_keel_aws_tofu.py)
# so the plan runs offline, and the data sources are overridden because they
# would otherwise call AWS.
#
# The plan is the assertion: on the pre-fix aws-node this run fails with
# "Invalid count argument", because the profile count was derived from the
# still-unknown bucket ARN. Test files cannot reach into a child module's
# resources, and no fleet output exposes the profile, so there is nothing
# further to assert on.

variables {
  fleet_name         = "fleet-plan"
  bootstrap_ssh_cidr = "192.0.2.1/32"
}

run "plan_new_fleet_with_unknown_bucket_arn" {
  command = plan

  override_data {
    target = module.network.data.aws_vpc_endpoint_service.s3
    values = {
      service_name = "com.amazonaws.us-east-2.s3"
    }
  }

  override_data {
    target = module.node_1.data.aws_ami.fedora[0]
    values = {
      id   = "ami-fedora45"
      name = "Fedora-Cloud-Base-AmazonEC2.x86_64-45-20261221.0"
    }
  }

  override_data {
    target = module.node_1.data.aws_subnet.node
    values = {
      availability_zone = "us-east-2a"
    }
  }
}
