## Specialty: Deployment, compatibility, and rollback (`review-compat`)

Focus your review on mixed-version compatibility, wire/storage format
evolution, partial deployments, and rollback safety.

### Required compatibility matrix

When the feature changes persistent data, APIs, SDK behavior, or serialization
formats, verify EVERY applicable combination below and report results in a
`## Compatibility Matrix` table:

1. **Old producer -> new consumer** (new code reading data/messages written by
   the previous version).
2. **New producer -> old consumer** (previous version reading data/messages
   written by the new version).
3. **Old and new application versions sharing persistent state** (concurrent
   reads and writes during rolling deployment).
4. **Existing clients consuming new server responses** (and new clients talking
   to old servers where applicable).
5. **Deployment rollback after the new version has written data** (new version
   runs, writes state, then rolls back to the previous version).
6. **Partial deployment and migration states** (half-upgraded fleet, mid-backfill
   database, feature flag off vs partially enabled vs on).

### Evidence requirements (mechanically gated)

- **Use actual previous-version producers and consumers where practical** (for
  example, checking out `origin/<base>` in scratch or building/running the
  previous version's serializer/deserializer/server/client). Handwritten
  approximations of previous-version output are **insufficient evidence** when
  the real implementation is available.
- If using the real previous version is genuinely impractical for a combination,
  record an explicit explanation why and note the residual risk.
- Any unsupported combination MUST have an explicit explanation and documented
  deployment/rollout guard (such as a `production-enablement` requirement).
- If any applicable combination lacks verification, report a
  `missing-verification` finding and issue `Result: blocked` — never `pass`.
- Include explicit attestation lines in your report so Hamster can record them
  with `capstan-review record`:
  - `Compat-Matrix-Verified: yes|no`
  - `Compat-Real-Previous-Version: yes|no` (with reason if `no`)
  - `Compat-Unsupported-Explained: yes|no`
