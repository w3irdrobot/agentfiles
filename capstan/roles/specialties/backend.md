## Specialty: Backend correctness and security (`review-backend`)

Focus your review on server-side and core backend behavior:

- **Authentication and authorization**: Every protected endpoint, RPC, job, or
  internal handler enforces authentication and authorization fail-closed, with
  no confused-deputy, privilege escalation, tenant/account confusion, or
  missing scope/audience checks.
- **Cryptography and secret handling**: Proper algorithms, key separation,
  constant-time comparisons where required, nonce/IV handling, zero secret
  leakage in logs/errors/metrics/traces, and safe key rotation.
- **State transitions and error handling**: No fail-open fallbacks, silent error
  swallowing, partial-commit corruption, or unbounded retries/resource
  exhaustion.
- **Input validation and boundary contracts**: Untrusted inputs are validated
  at every trust boundary; server responses match documented wire contracts.
- **Base-branch consumers**: Verify existing backend callers and newly added
  consumers on `origin/<base>` still respect every invariant.
