# The bucket holds rebuildable compiler artifacts only: it is private,
# encrypted, TLS-only, and bounded by lifecycle rules so it never grows
# without end. force_destroy defaults to true so keel destroy can tear a
# fleet down without emptying the bucket first.
resource "aws_s3_bucket" "kache" {
  bucket_prefix = "${var.name}-kache-"
  force_destroy = var.force_destroy

  tags = {
    Name = "${var.name}-kache"
  }
}

resource "aws_s3_bucket_ownership_controls" "kache" {
  bucket = aws_s3_bucket.kache.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "kache" {
  bucket = aws_s3_bucket.kache.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "kache" {
  bucket = aws_s3_bucket.kache.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }

    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "kache" {
  bucket = aws_s3_bucket.kache.id

  rule {
    id     = "kache-cache-retention"
    status = "Enabled"

    # AWS provider v5 requires filter, even for a rule matching every object.
    filter {}

    dynamic "expiration" {
      for_each = var.expiration_days > 0 ? [var.expiration_days] : []

      content {
        days = expiration.value
      }
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = var.abort_multipart_days
    }
  }
}

resource "aws_s3_bucket_policy" "kache" {
  count  = var.require_tls_policy ? 1 : 0
  bucket = aws_s3_bucket.kache.id

  # The public access block must exist before a policy can attach.
  depends_on = [aws_s3_bucket_public_access_block.kache]

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Deny"
        Action    = "s3:*"
        Principal = "*"
        Resource = [
          aws_s3_bucket.kache.arn,
          "${aws_s3_bucket.kache.arn}/*",
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      }
    ]
  })
}

# The policy gained a count; keep existing fleets' policy in place.
moved {
  from = aws_s3_bucket_policy.kache
  to   = aws_s3_bucket_policy.kache[0]
}
