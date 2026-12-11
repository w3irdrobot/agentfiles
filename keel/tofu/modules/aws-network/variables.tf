variable "name" {
  description = "Name used to identify the fleet's network resources."
  type        = string
}

variable "vpc_cidr" {
  description = "IPv4 CIDR block for the VPC."
  type        = string
}

variable "subnet_cidr" {
  description = "IPv4 CIDR block for the public subnet, within the VPC CIDR."
  type        = string
}

variable "bootstrap_ssh_cidr" {
  description = "Single IPv4 host allowed to connect over SSH during bootstrap, or null to keep public SSH closed."
  type        = string
  default     = null

  validation {
    condition     = var.bootstrap_ssh_cidr == null || try(cidrnetmask(var.bootstrap_ssh_cidr) == "255.255.255.255", false)
    error_message = "bootstrap_ssh_cidr must be an IPv4 /32 CIDR or null."
  }
}
