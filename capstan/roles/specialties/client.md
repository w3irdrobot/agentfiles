## Specialty: SDK and client credential lifecycle (`review-client`)

Focus your review on SDKs, CLIs, desktop/mobile/web clients, and client-side
credential and session state:

- **Credential storage and isolation**: Secure storage boundaries, per-account
  or per-profile isolation, zero cross-account token/cache leakage, and safe
  handling of corrupted or legacy local credential stores.
- **Lifecycle transitions**: Explicitly verify behavior during credential
  removal, revocation, password change, logout, account switching, session
  refresh, token expiry, and client replacement.
- **In-flight requests and retries**: When a request starts with credential A
  and logout, revocation, account switch, or refresh happens before it finishes,
  verify the stale response cannot overwrite newer client state or re-persist a
  revoked credential.
- **SDK compatibility and ergonomics**: Existing SDK callers and serialized
  local state keep working or degrade safely with clear, actionable errors.
- **Verify both return values and final client-side state** (in-memory caches,
  disk stores, keyrings/mock stores, and active handles).
