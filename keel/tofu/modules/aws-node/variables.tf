variable "name" {
  description = "The node's name; used for resource names."
  type        = string
}

variable "name_prefix" {
  description = "Prefix for account-global names such as IAM roles; keel-create passes the fleet's directory name."
  type        = string
}

variable "vpc_id" {
  description = "The fleet's VPC, from the aws-network module."
  type        = string
}

variable "subnet_id" {
  description = "The fleet's public subnet, from the aws-network module."
  type        = string
}

variable "members_security_group_id" {
  description = "The fleet's shared security group; members reach each other, the internet does not reach in."
  type        = string
}

variable "instance_type" {
  description = "EC2 instance type, e.g. c7i.4xlarge."
  type        = string
}

variable "root_gb" {
  description = "Size of the encrypted gp3 root volume in GiB."
  type        = number
}

variable "data_gb" {
  description = "Size of the encrypted gp3 data volume in GiB; every node has one (D-008)."
  type        = number

  validation {
    condition     = var.data_gb >= 1
    error_message = "The data volume size must be at least 1 GiB."
  }
}

variable "kache_bucket" {
  description = "S3 bucket of this node's Kache store; grants the instance profile access. null for no bucket."
  type        = string
  default     = null
}

variable "ssh_root_key" {
  description = "OpenSSH public key installed for root, from the fleet file."
  type        = string
}

variable "ssh_execution_key" {
  description = "OpenSSH public key installed for the execution user, from the fleet file."
  type        = string
}

variable "execution_user" {
  description = "The unprivileged user agents run as; also the admin login."
  type        = string
  default     = "w3irdrobot"
}

variable "ssh_cidr" {
  description = "The one CIDR allowed to reach SSH during bootstrap (D-009). null once the node answers over the tailnet."
  type        = string
  default     = null
}

# GA Fedora cloud AMI names carry the release and build —
# Fedora-Cloud-Base-AmazonEC2.x86_64-43-1.6 — and the AMIs Fedora actually
# publishes append the hypervisor, region and volume type, e.g.
# Fedora-Cloud-Base-AmazonEC2.x86_64-40-20240622.0-hvm-us-east-2-gp3-0. Both
# shapes are GA. Published names as listed by Fedora's infrastructure list,
# "Re: Deleting old AMIs in AWS", 2024-07-02:
# https://www.mail-archive.com/infrastructure@lists.fedoraproject.org/msg18352.html
# Prerelease images do not match: Rawhide builds are "-Rawhide-<build>", and
# Branched/Beta builds carry "-Prerelease-" or an underscore-separated tag
# like "45_Beta-1.3", none of which fit a numeric release and build.
# aws_ami applies the regex locally on top of the API-side name glob, so the
# prerelease exclusion does not depend on how the API globs.
variable "ami_name_regex" {
  description = "Regular expression a Fedora cloud AMI name must match in full; GA releases only."
  type        = string
  default     = "^Fedora-Cloud-Base-AmazonEC2\\.x86_64-[0-9]+-[0-9]+\\.[0-9]+(-hvm-[a-z0-9-]+-gp[0-9]+-[0-9]+)?$"
}

variable "ami_owners" {
  description = "AWS account IDs that may own the looked-up AMI; 125523088429 is the Fedora Project."
  type        = list(string)
  default     = ["125523088429"]
}

variable "data_device_name" {
  description = "Attachment name for the data volume; Nitro instances expose it as an NVMe device regardless."
  type        = string
  default     = "/dev/sdf"
}
