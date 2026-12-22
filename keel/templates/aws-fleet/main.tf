provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      "keel:fleet"      = var.fleet_name
      "keel:managed-by" = "keel"
    }
  }
}

locals {
  root_ssh_public_keys = [
    for key_file in sort(fileset(path.module, "keys/root/*.pub")) :
    trimspace(file("${path.module}/${key_file}"))
  ]
  exec_ssh_public_keys = [
    for key_file in sort(fileset(path.module, "keys/agent/*.pub")) :
    trimspace(file("${path.module}/${key_file}"))
  ]
}

module "network" {
  source = "git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/aws-network?ref=@KEEL_REF@"

  name               = var.fleet_name
  vpc_cidr           = "10.0.0.0/16"
  subnet_cidr        = "10.0.1.0/24"
  bootstrap_ssh_cidr = var.bootstrap_ssh_cidr
}

module "kache_bucket" {
  source = "git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/aws-kache-bucket?ref=@KEEL_REF@"

  name = var.fleet_name
}

module "node_1" {
  source = "git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/aws-node?ref=@KEEL_REF@"

  name                 = "${var.fleet_name}-1"
  subnet_id            = module.network.subnet_id
  security_group_id    = module.network.security_group_id
  instance_type        = var.instance_type
  kache_bucket_arn     = module.kache_bucket.bucket_arn
  enable_kache_profile = true
  root_ssh_public_keys = local.root_ssh_public_keys
  exec_ssh_public_keys = local.exec_ssh_public_keys
}
