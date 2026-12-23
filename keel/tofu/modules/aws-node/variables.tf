variable "name" {
  description = "Name used to identify the node's AWS resources."
  type        = string
}

variable "subnet_id" {
  description = "Public subnet ID from the fleet network."
  type        = string
}

variable "security_group_id" {
  description = "Node security group ID from the fleet network."
  type        = string
}

variable "instance_type" {
  description = "EC2 instance type compatible with the selected AMI architecture."
  type        = string
}

variable "architecture" {
  description = "EC2 architecture for the Fedora Cloud AMI lookup."
  type        = string
  default     = "x86_64"

  validation {
    condition     = contains(["x86_64", "arm64"], var.architecture)
    error_message = "architecture must be x86_64 or arm64."
  }
}

variable "fedora_release" {
  description = "Fedora release number for the Fedora Cloud AMI lookup."
  type        = number
  default     = 45

  validation {
    condition     = var.fedora_release >= 1 && floor(var.fedora_release) == var.fedora_release
    error_message = "fedora_release must be a positive whole number."
  }
}

variable "ami_id" {
  description = "Fedora Cloud AMI ID override, or null to look up the latest stable image for fedora_release."
  type        = string
  default     = null
}

variable "root_gb" {
  description = "Root EBS volume size in GiB."
  type        = number
  default     = 40
}

variable "data_gb" {
  description = "Data EBS volume size in GiB."
  type        = number
  default     = 200
}

variable "exec_user" {
  description = "Linux username for the unprivileged execution user created by cloud-init."
  type        = string
  default     = "agent"

  validation {
    condition = (
      !contains(["root", "default"], var.exec_user) &&
      can(regex("^[a-z_][a-z0-9_-]{0,31}$", var.exec_user))
    )
    error_message = "exec_user must be a lowercase Linux username other than root or default."
  }
}

variable "root_ssh_public_keys" {
  description = "OpenSSH public keys authorized for root."
  type        = list(string)

  validation {
    condition     = length(var.root_ssh_public_keys) > 0
    error_message = "Provide at least one SSH public key for root."
  }
}

variable "exec_ssh_public_keys" {
  description = "OpenSSH public keys authorized for the execution user."
  type        = list(string)

  validation {
    condition     = length(var.exec_ssh_public_keys) > 0
    error_message = "Provide at least one SSH public key for the execution user."
  }
}

variable "purpose" {
  description = "Optional purpose tag value (keel:purpose), or null to omit the tag."
  type        = string
  default     = null
}

variable "kache_bucket_arn" {
  description = "S3 bucket ARN for Kache, or null to create the node without an IAM instance profile."
  type        = string
  default     = null
}

variable "enable_kache_profile" {
  description = "Plan-time switch for the Kache IAM role, policy, and instance profile. When non-null it decides whether they exist; when null they follow kache_bucket_arn. Set true so a fleet whose bucket ARN is unknown on the first plan still gets its profile."
  type        = bool
  default     = null
}

variable "iam_path" {
  description = "IAM path for the Kache role and instance profile. Restricted AWS accounts often only allow IAM creation under a path such as \"/sandbox/<user>/\"."
  type        = string
  default     = "/"

  validation {
    condition     = startswith(var.iam_path, "/") && endswith(var.iam_path, "/")
    error_message = "iam_path must start and end with \"/\", such as \"/\" or \"/sandbox/alex/\"."
  }
}

variable "iam_permissions_boundary" {
  description = "ARN of a managed policy to set as the Kache role's permissions boundary, or null for none. Restricted AWS accounts may require one before they allow iam:CreateRole."
  type        = string
  default     = null
}
