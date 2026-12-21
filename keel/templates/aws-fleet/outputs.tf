output "kache_bucket" {
  description = "Fleet Kache S3 bucket coordinates read by keel configure and keel verify."
  value = {
    name   = module.kache_bucket.bucket_name
    arn    = module.kache_bucket.bucket_arn
    region = module.kache_bucket.bucket_region
  }
}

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
