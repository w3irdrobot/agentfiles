variable "fleet_name" {
  description = "Name of the fleet; drives the network, node names, and tags."
  type        = string

  # Matches aws-kache-bucket's name rule: "<name>-kache-" must stay
  # within AWS's 37-character bucket_prefix limit without a doubled hyphen.
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,29}$", var.fleet_name)) && !endswith(var.fleet_name, "-")
    error_message = "fleet_name must start with a lowercase letter, contain only lowercase letters, digits, and hyphens, be at most 30 characters, and not end with a hyphen."
  }
}

variable "aws_region" {
  description = "AWS region for the fleet."
  type        = string
  default     = "us-east-2"
}

variable "instance_type" {
  description = "EC2 instance type for the fleet's node, matching the module's x86_64 default architecture."
  type        = string
  default     = "t3.medium"
}

variable "bootstrap_ssh_cidr" {
  description = "Single IPv4 host allowed over SSH during bootstrap. keel plan --bootstrap-ssh sets it; leave null to keep port 22 closed."
  type        = string
  default     = null
}
