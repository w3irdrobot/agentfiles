output "vpc_id" {
  description = "Fleet VPC ID."
  value       = aws_vpc.fleet.id
}

output "subnet_id" {
  description = "Public subnet ID."
  value       = aws_subnet.public.id
}

output "security_group_id" {
  description = "Fleet node security group ID."
  value       = aws_security_group.nodes.id
}

output "s3_endpoint_id" {
  description = "S3 gateway endpoint ID."
  value       = aws_vpc_endpoint.s3.id
}
