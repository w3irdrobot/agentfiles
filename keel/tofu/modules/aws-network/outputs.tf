output "vpc_id" {
  description = "The fleet's VPC."
  value       = aws_vpc.fleet.id
}

output "subnet_id" {
  description = "The fleet's public subnet."
  value       = aws_subnet.public.id
}

output "members_security_group_id" {
  description = "The security group shared by the fleet's nodes; members reach each other, the internet does not reach in."
  value       = aws_security_group.members.id
}
