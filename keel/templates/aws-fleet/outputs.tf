output "nodes" {
  description = "Fleet nodes keyed by name, in the shape keel ssh and future Ansible inventory read."
  value = {
    "${var.fleet_name}-1" = {
      instance_id      = module.node_1.instance_id
      public_ip        = module.node_1.public_ip
      private_ip       = module.node_1.private_ip
      admin_user       = module.node_1.admin_user
      exec_user        = module.node_1.exec_user
      data_device_name = module.node_1.data_device_name
      data_volume_id   = module.node_1.data_volume_id
    }
  }
}
