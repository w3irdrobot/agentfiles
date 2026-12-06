terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

module "network" {
  source = "__KEEL_AWS_NETWORK_SOURCE__"

  name_prefix = var.fleet_name
}

module "aws_nodes" {
  for_each = var.aws_nodes
  source   = "__KEEL_AWS_NODE_SOURCE__"

  name                      = each.key
  name_prefix               = var.fleet_name
  subnet_id                 = module.network.subnet_id
  vpc_id                    = module.network.vpc_id
  members_security_group_id = module.network.members_security_group_id

  instance_type = each.value.instance_type
  root_gb       = each.value.root_gb
  data_gb       = each.value.data_gb
  kache_bucket  = each.value.kache_bucket

  ssh_root_key      = var.ssh_root_key
  ssh_execution_key = var.ssh_execution_key
  ssh_cidr          = lookup(var.bootstrap_cidrs, each.key, null)
}

variable "aws_region" {
  description = "AWS region for the fleet's nodes; one region per fleet for now."
  type        = string
}

variable "aws_nodes" {
  description = "The fleet's AWS nodes, from the generated nodes.auto.tfvars.json. Adopted machines never enter OpenTofu."
  type = map(object({
    instance_type = string
    root_gb       = number
    data_gb       = number
    kache_bucket  = optional(string)
  }))
}

variable "bootstrap_cidrs" {
  description = "Node name to the one CIDR allowed to reach its SSH during bootstrap (D-009); keel-configure clears a node's entry once it answers over the tailnet."
  type        = map(string)
  default     = {}
}

output "aws_nodes" {
  description = "The fleet's AWS nodes: address, admin user, provider ID, data volume ID."
  value = { for name, node in module.aws_nodes : name => {
    address        = node.address
    admin_user     = node.admin_user
    data_volume_id = node.data_volume_id
    provider_id    = node.provider_id
  } }
}
