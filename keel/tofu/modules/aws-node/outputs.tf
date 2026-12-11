output "instance_id" {
  description = "EC2 instance ID."
  value       = aws_instance.node.id
}

output "public_ip" {
  description = "Public IPv4 address of the instance."
  value       = aws_instance.node.public_ip
}

output "private_ip" {
  description = "Private IPv4 address of the instance."
  value       = aws_instance.node.private_ip
}

output "admin_user" {
  description = "SSH user for node administration."
  value       = "root"
}

output "exec_user" {
  description = "SSH user for agent work."
  value       = var.exec_user
}

output "data_device_name" {
  description = "EC2 attachment device name for the data volume. The guest may expose it as an NVMe device."
  value       = aws_volume_attachment.data.device_name
}

output "data_volume_id" {
  description = "Data EBS volume ID."
  value       = aws_ebs_volume.data.id
}
