provider "proxmox" {
  endpoint = var.proxmox_endpoint
}

module "proxmox_nodes" {
  for_each = var.proxmox_nodes
  source   = "__KEEL_PROXMOX_NODE_SOURCE__"

  name          = each.key
  name_prefix   = var.fleet_name
  node          = each.value.node
  storage       = each.value.storage
  image_storage = each.value.image_storage
  bridge        = each.value.bridge
  cores         = each.value.cores
  memory_mb     = each.value.memory_mb
  root_gb       = each.value.root_gb
  data_gb       = each.value.data_gb
  vm_id         = each.value.vm_id

  ssh_root_key      = var.ssh_root_key
  ssh_execution_key = var.ssh_execution_key
}

variable "proxmox_endpoint" {
  description = "Proxmox VE API server URL, from fleet.yaml."
  type        = string
}

variable "proxmox_nodes" {
  description = "The fleet's Proxmox nodes, from the generated nodes.auto.tfvars.json."
  type = map(object({
    node          = string
    storage       = string
    image_storage = string
    bridge        = string
    cores         = number
    memory_mb     = number
    root_gb       = number
    data_gb       = number
    vm_id         = optional(number)
  }))
}

output "proxmox_nodes" {
  description = "The fleet's Proxmox nodes: address, admin user, provider ID, data device."
  value = { for name, node in module.proxmox_nodes : name => {
    address     = node.address
    admin_user  = node.admin_user
    data_device = node.data_device
    provider_id = node.provider_id
  } }
}
