output "address" {
  # BPG reports addresses for the VM's configured NIC MACs only.
  description = "The node's LAN IPv4 address reported by the guest agent."
  value       = try(flatten(values(proxmox_cloudinit_bootstrap.node.ipv4_addresses))[0], null)
}

output "admin_user" {
  description = "The user to log in as; has sudo through the wheel group."
  value       = var.execution_user
}

output "provider_id" {
  description = "The Proxmox VM ID."
  value       = proxmox_virtual_environment_vm.node.id
}

output "data_device" {
  description = "Stable guest device path for the separate data disk."
  value       = "/dev/disk/by-id/virtio-${local.data_serial}"
}
