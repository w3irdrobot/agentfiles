output "aws_nodes" {
  description = "The fleet's AWS nodes: address, admin user, provider ID, data device."
  value = { for name, node in module.aws_nodes : name => {
    address     = node.address
    admin_user  = node.admin_user
    data_device = node.data_device
    provider_id = node.provider_id
  } }
}
