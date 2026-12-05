variable "state_passphrase" {
  description = "Passphrase for OpenTofu state and plan encryption. Supplied through the environment by keel-create; never in a file."
  sensitive   = true
  type        = string
}

variable "fleet_name" {
  description = "The fleet's directory name; prefixes AWS resource names."
  type        = string
}

variable "aws_region" {
  description = "AWS region for the fleet's nodes; one region per fleet for now."
  type        = string
}

variable "ssh_root_key" {
  description = "OpenSSH public key installed for root, from the fleet file."
  type        = string
}

variable "ssh_execution_key" {
  description = "OpenSSH public key installed for the execution user, from the fleet file."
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
