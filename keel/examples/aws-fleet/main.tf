provider "aws" {
  region = var.aws_region
}

module "network" {
  source = "../../tofu/modules/aws-network"

  name               = "keel-example"
  vpc_cidr           = "10.0.0.0/16"
  subnet_cidr        = "10.0.1.0/24"
  bootstrap_ssh_cidr = var.bootstrap_ssh_cidr
}

module "builder_1" {
  source = "../../tofu/modules/aws-node"

  name              = "builder-1"
  subnet_id         = module.network.subnet_id
  security_group_id = module.network.security_group_id
  instance_type     = var.instance_type
  ssh_public_keys   = var.ssh_public_keys
}
