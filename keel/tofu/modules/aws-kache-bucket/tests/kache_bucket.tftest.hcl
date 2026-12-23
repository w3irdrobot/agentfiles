mock_provider "aws" {}

variables {
  name = "test"
}

run "defaults_create_a_locked_down_cache_bucket" {
  command = plan

  assert {
    condition     = aws_s3_bucket.kache.bucket_prefix == "test-kache-"
    error_message = "Expected bucket_prefix to be \"<name>-kache-\"."
  }

  assert {
    condition     = aws_s3_bucket.kache.force_destroy
    error_message = "Expected force_destroy to default to true."
  }

  assert {
    condition     = one(aws_s3_bucket_ownership_controls.kache.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "Expected BucketOwnerEnforced object ownership."
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.kache.block_public_acls,
      aws_s3_bucket_public_access_block.kache.block_public_policy,
      aws_s3_bucket_public_access_block.kache.ignore_public_acls,
      aws_s3_bucket_public_access_block.kache.restrict_public_buckets,
    ])
    error_message = "Expected all four public access block flags to be true."
  }

  assert {
    condition = alltrue([
      one(one(aws_s3_bucket_server_side_encryption_configuration.kache.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256",
      one(aws_s3_bucket_server_side_encryption_configuration.kache.rule).bucket_key_enabled,
    ])
    error_message = "Expected SSE-S3 (AES256) with bucket keys enabled."
  }

  assert {
    condition = alltrue([
      one(aws_s3_bucket_lifecycle_configuration.kache.rule).id == "kache-cache-retention",
      one(aws_s3_bucket_lifecycle_configuration.kache.rule).status == "Enabled",
      length(one(aws_s3_bucket_lifecycle_configuration.kache.rule).expiration) == 1,
      one(one(aws_s3_bucket_lifecycle_configuration.kache.rule).expiration).days == 30,
      one(one(aws_s3_bucket_lifecycle_configuration.kache.rule).abort_incomplete_multipart_upload).days_after_initiation == 7,
    ])
    error_message = "Expected a 30-day object expiry and a 7-day incomplete multipart abort."
  }

  assert {
    condition     = jsondecode(aws_s3_bucket_policy.kache[0].policy).Statement[0].Condition.Bool["aws:SecureTransport"] == "false"
    error_message = "Expected the bucket policy to deny non-TLS requests."
  }

  assert {
    condition     = jsondecode(aws_s3_bucket_policy.kache[0].policy).Statement[0].Action == "s3:*"
    error_message = "Expected the deny to cover every s3 action."
  }

  assert {
    condition = alltrue([
      contains(jsondecode(aws_s3_bucket_policy.kache[0].policy).Statement[0].Resource, aws_s3_bucket.kache.arn),
      contains(jsondecode(aws_s3_bucket_policy.kache[0].policy).Statement[0].Resource, "${aws_s3_bucket.kache.arn}/*"),
    ])
    error_message = "Expected the deny to cover the bucket and every object in it."
  }
}

run "require_tls_policy_false_skips_the_bucket_policy" {
  command = plan

  variables {
    require_tls_policy = false
  }

  assert {
    condition     = length(aws_s3_bucket_policy.kache) == 0
    error_message = "Expected require_tls_policy = false to skip the bucket policy."
  }

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.kache.block_public_acls,
      aws_s3_bucket_public_access_block.kache.block_public_policy,
      aws_s3_bucket_public_access_block.kache.ignore_public_acls,
      aws_s3_bucket_public_access_block.kache.restrict_public_buckets,
    ])
    error_message = "Expected the public access block to stay fully on without the bucket policy."
  }
}

run "expiration_days_zero_omits_the_expiration_block" {
  command = plan

  variables {
    expiration_days = 0
  }

  assert {
    condition     = length(one(aws_s3_bucket_lifecycle_configuration.kache.rule).expiration) == 0
    error_message = "Expected expiration_days = 0 to drop the expiration block."
  }

  assert {
    condition     = one(one(aws_s3_bucket_lifecycle_configuration.kache.rule).abort_incomplete_multipart_upload).days_after_initiation == 7
    error_message = "Expected the multipart abort to stay at its default."
  }
}

run "rejects_names_over_30_characters" {
  command = plan

  variables {
    name = "a234567890123456789012345678901"
  }

  expect_failures = [
    var.name,
  ]
}

run "rejects_trailing_hyphen_in_name" {
  command = plan

  variables {
    name = "test-"
  }

  expect_failures = [
    var.name,
  ]
}

run "rejects_uppercase_name" {
  command = plan

  variables {
    name = "Test"
  }

  expect_failures = [
    var.name,
  ]
}

run "rejects_negative_expiration_days" {
  command = plan

  variables {
    expiration_days = -1
  }

  expect_failures = [
    var.expiration_days,
  ]
}

run "rejects_fractional_expiration_days" {
  command = plan

  variables {
    expiration_days = 1.5
  }

  expect_failures = [
    var.expiration_days,
  ]
}

run "rejects_zero_abort_multipart_days" {
  command = plan

  variables {
    abort_multipart_days = 0
  }

  expect_failures = [
    var.abort_multipart_days,
  ]
}

run "rejects_negative_abort_multipart_days" {
  command = plan

  variables {
    abort_multipart_days = -1
  }

  expect_failures = [
    var.abort_multipart_days,
  ]
}

run "rejects_fractional_abort_multipart_days" {
  command = plan

  variables {
    abort_multipart_days = 0.5
  }

  expect_failures = [
    var.abort_multipart_days,
  ]
}
