variable "aws_region" {
  description = "AWS region for the example fleet."
  type        = string
  default     = "us-east-2"
}

variable "instance_type" {
  description = "EC2 instance type for the example node, matching the module's x86_64 default architecture."
  type        = string
  default     = "t3.medium"
}

variable "ssh_public_keys" {
  description = "OpenSSH public keys authorized for root and the execution user. Set with TF_VAR_ssh_public_keys or a terraform.tfvars file in the fleet directory."
  type        = list(string)
}

variable "bootstrap_ssh_cidr" {
  description = "Single IPv4 host allowed over SSH during bootstrap. keel plan/apply --bootstrap-ssh sets it; leave null to keep port 22 closed."
  type        = string
  default     = null
}
