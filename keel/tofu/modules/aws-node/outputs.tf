output "address" {
  description = "The node's public IP address."
  value       = aws_instance.node.public_ip
}

output "admin_user" {
  description = "The user to log in as; has sudo through the wheel group."
  value       = var.execution_user
}

output "provider_id" {
  description = "The EC2 instance ID."
  value       = aws_instance.node.id
}

output "data_volume_id" {
  description = "The data volume's EBS ID. Nitro guests expose an attached volume as an NVMe device whose serial is the volume ID without its dash, so the base role can find the device on the node."
  value       = aws_ebs_volume.data.id
}
