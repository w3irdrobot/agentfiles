output "bucket_name" {
  description = "Generated Kache bucket name."
  value       = aws_s3_bucket.kache.bucket
}

output "bucket_arn" {
  description = "Kache bucket ARN, ready to pass as a node's kache_bucket_arn."
  value       = aws_s3_bucket.kache.arn
}

output "bucket_region" {
  description = "Region hosting the Kache bucket."
  value       = aws_s3_bucket.kache.region
}
