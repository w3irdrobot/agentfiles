variable "state_passphrase" {
  description = "Passphrase for OpenTofu state and plan encryption. Supplied through the environment by keel-create; never in a file."
  sensitive   = true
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

variable "fleet_name" {
  description = "The fleet's directory name; prefixes provider resource names."
  type        = string
}
