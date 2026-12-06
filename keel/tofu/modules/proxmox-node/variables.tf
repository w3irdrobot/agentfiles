variable "name" {
  description = "Name of the Proxmox VM."
  type        = string
}

variable "name_prefix" {
  description = "Fleet name, used to namespace the imported image."
  type        = string
}

variable "node" {
  description = "Target Proxmox host name."
  type        = string
}

variable "storage" {
  description = "Datastore for the root and data disks."
  type        = string
}

variable "image_storage" {
  description = "Datastore with Import and ISO image content enabled."
  type        = string
}

variable "bridge" {
  description = "Proxmox bridge for the VM's network interface."
  type        = string
}

variable "cores" {
  description = "Number of virtual CPU cores."
  type        = number
}

variable "memory_mb" {
  description = "Dedicated guest memory in MiB."
  type        = number
}

variable "root_gb" {
  description = "Root disk size in GiB."
  type        = number
}

variable "data_gb" {
  description = "Separate data disk size in GiB."
  type        = number

  validation {
    condition     = var.data_gb >= 1
    error_message = "The data volume size must be at least 1 GiB."
  }
}

variable "vm_id" {
  description = "Explicit Proxmox VM ID. Leave unset to allocate the next free ID."
  type        = number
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
  description = "The user agents run as and the initial SSH login."
  type        = string
  default     = "w3irdrobot"
}
