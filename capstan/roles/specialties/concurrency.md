## Specialty: Concurrency and state management (`review-concurrency`)

Focus your review on overlapping operations, in-flight state invalidation,
locking/transactions, and race conditions across backend and client state.

### Required concurrency and lifecycle matrix

For stateful features, identify every operation that can overlap with or be
invalidated by a concurrent state mutation, and verify a matrix of:

- **In-flight operations** (e.g., login, session refresh, token exchange,
  credential write, profile update, migration/backfill, API mutation)
- **Invalidating events** (e.g., credential removal, revocation, password
  change, logout, account switching, concurrent session refresh, client
  replacement, account disable/delete, lease expiry)

For every applicable `(in-flight operation, invalidating event)` pair, test the
exact sequence:

1. Operation A starts and reads initial state.
2. While A is in flight, invalidating event B executes and commits.
3. Operation A resumes and completes.

### Verification requirements (mechanically gated)

- Verify **BOTH**:
  1. the result returned to the caller of A (and B), AND
  2. the **final persisted state** AND **final client-side state** (confirm A
     did not resurrect revoked credentials, overwrite newer state, or corrupt
     invariants).
- Prefer **deterministic synchronization** (barriers, latches, channels,
  explicit hook points, controlled/fake clocks) over timing-dependent sleeps.
  Flag tests that rely on `sleep()` races as weak verification.
- Include a `## Concurrency Matrix` table showing every pair tested, whether
  deterministic synchronization was used, and the observed outcome.
- If critical interleavings are untested or cannot be verified, report a
  `missing-verification` finding and issue `Result: blocked` — never `pass`.
- Include explicit attestation lines in your report so Hamster can record them
  with `capstan-review record`:
  - `Concurrency-Matrix-Verified: yes|no`
  - `Concurrency-Deterministic-Sync: yes|no`
