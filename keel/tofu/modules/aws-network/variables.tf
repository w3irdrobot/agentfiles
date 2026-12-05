variable "name_prefix" {
  description = "Prefix for resource names; keel-create passes the fleet's directory name."
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR block for the fleet's VPC."
  type        = string
  default     = "10.0.0.0/16"
}

variable "subnet_cidr" {
  description = "CIDR block for the fleet's public subnet."
  type        = string
  default     = "10.0.1.0/24"
}
