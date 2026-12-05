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

output "data_device" {
  description = "The attachment name of the data volume."
  value       = aws_volume_attachment.data.device_name
}
