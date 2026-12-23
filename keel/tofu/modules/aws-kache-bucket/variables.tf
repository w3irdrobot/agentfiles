variable "name" {
  description = "Name used to identify the fleet's Kache bucket."
  type        = string

  # AWS caps bucket_prefix at 37 characters; "<name>-kache-" with a name up
  # to 30 characters fits, and a trailing hyphen would double up before the
  # generated suffix.
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,29}$", var.name)) && !endswith(var.name, "-")
    error_message = "name must start with a lowercase letter, contain only lowercase letters, digits, and hyphens, be at most 30 characters, and not end with a hyphen."
  }
}

variable "force_destroy" {
  description = "Delete the bucket and its cache objects even when non-empty, so keel destroy tears a fleet down cleanly."
  type        = bool
  default     = true
}

variable "expiration_days" {
  description = "Days before cache objects expire, or 0 to keep objects until the bucket is destroyed."
  type        = number
  default     = 30

  validation {
    condition     = var.expiration_days >= 0 && floor(var.expiration_days) == var.expiration_days
    error_message = "expiration_days must be a whole number of days, zero or greater."
  }
}

variable "abort_multipart_days" {
  description = "Days after which incomplete multipart uploads are aborted."
  type        = number
  default     = 7

  validation {
    condition     = var.abort_multipart_days >= 1 && floor(var.abort_multipart_days) == var.abort_multipart_days
    error_message = "abort_multipart_days must be a positive whole number of days."
  }
}

variable "require_tls_policy" {
  description = "Attach a bucket policy that denies any request not made over TLS. Set false only where the account forbids s3:PutBucketPolicy; the bucket stays private either way."
  type        = bool
  default     = true
}
