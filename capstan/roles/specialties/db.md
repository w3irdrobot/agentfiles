## Specialty: Database integrity and migrations (`review-db`)

Focus your review on persistent storage, schemas, queries, and migrations:

- **Schema and data migrations**: Expand/contract ordering, idempotency,
  lock-safety on live tables, backfill correctness, and safe handling of NULLs,
  defaults, and partially migrated rows.
- **Data integrity and constraints**: Foreign keys, uniqueness constraints,
  check constraints, transaction boundaries, isolation levels, and prevention
  of orphaned or half-written records on crash or rollback.
- **Rollback safety after new writes**: What happens if the new version writes
  rows or mutates persistent records and the deployment rolls back to the
  previous version? Verify this directly rather than assuming it works.
- **Sensitive persistent data**: Encryption at rest / envelope handling where
  required, TTL/deletion/revocation cleanup, and no sensitive material leaked
  into unencrypted indexes or audit fields.
- **Query correctness**: Pagination, ordering, index coverage, N+1 hazards, and
  parameterization against injection.
