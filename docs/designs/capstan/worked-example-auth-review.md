# Worked example: high-risk authentication feature (`session-tokens`)

This walkthrough shows how a hypothetical multi-component authentication feature
(`session-tokens`: rotating refresh tokens + server session revocation + client
SDK credential store migration) progresses through Capstan's risk-tiered QA and
review workflow, including a failed review, remediation, base-branch drift,
re-verification, and approval.

All components, paths, and findings below are generic synthetic examples.

## 1. Risk configuration and independent design review

The Architect drafts `docs/designs/session-tokens/design.md` (including
**Boundaries and trust**, **Risk tier and invariants**, **Compatibility matrix**,
**Concurrency and lifecycle matrix**, and **Merge vs. production-enablement
gates**) and four tickets (`001`–`004`), then configures the review policy:

```bash
capstan-review configure session-tokens \
  --risk high \
  --risk-area auth \
  --risk-area credentials \
  --risk-area migration \
  --risk-area compatibility \
  --risk-area concurrency \
  --component backend=src/auth/ \
  --component db=migrations/ \
  --component client=sdk/auth/ \
  --component compat=deploy/ \
  --expected-lines 3400
```

Capstan computes:

- Risk tier: `high` (areas: `auth`, `compatibility`, `concurrency`,
  `credentials`, `large_cross_component`, `migration`)
- Required design check: `design-review`
- Required QA checks: `qa-linux`, `qa-macos`
- Required independent reviews: `adversarial-review`, `review-backend`,
  `review-db`, `review-client`, `review-compat`, `review-concurrency`
- Required consolidation: `review-consolidation`
- Required matrices: `compatibility`, `concurrency`

Attempting `capstan-handoff session-tokens` before design review fails
mechanically:

```text
capstan-handoff: handoff blocked (BLOCKED): required independent design-review has not been completed.
```

The Architect dispatches an independent Design Reviewer on another model family:

```bash
capstan-dispatch session-tokens design-review --role design-reviewer
```

The Design Reviewer challenges the draft and reports two findings:

- `DR-001` (`blocking`, `source-inspection`, `in-scope`): design specifies
  revocation on logout, but does not define what happens when an in-flight
  `refresh()` started before `logout()` and returns afterward.
- `DR-002` (`high`, `missing-verification`, `in-scope`): rollback-after-writes
  compatibility row is missing from the compatibility matrix.

```bash
capstan-review finding-add session-tokens --id DR-001 --phase design-review \
  --reviewer design-review --severity blocking \
  --title "Missing invariant for in-flight refresh vs logout race" \
  --impact "A concurrent refresh completing after logout could re-persist a valid session" \
  --prerequisites "User logs out while a background refresh request is in flight" \
  --evidence-kind source-inspection --evidence "design.md#concurrency-matrix omits refresh/logout pair" \
  --component concurrency --owner architect

capstan-review finding-add session-tokens --id DR-002 --phase design-review \
  --reviewer design-review --severity high \
  --title "Rollback after new token writes unspecified" \
  --impact "Rolling back app version after migration could reject active sessions" \
  --prerequisites "New server writes v2 session rows, then rolls back to v1" \
  --evidence-kind missing-verification --evidence "design.md#compatibility-matrix missing rollback row" \
  --component compat --owner architect

capstan-review record session-tokens design-review --result fail
```

The Architect updates `design.md` with the monotonic session-generation
invariant and the rollback compatibility row, adds deterministic barrier test
and real-v1 rollback acceptance criteria to tickets `002` and `004`, commits
the updated plan (`<design-sha-2>`), resolves `DR-001` and `DR-002`, and runs
`design-review-2`:

```bash
capstan-dispatch session-tokens design-review-2 --role design-reviewer
# design-review-2 passes on <design-sha-2>
capstan-review finding-update session-tokens DR-001 --disposition fixed \
  --fixed-in <design-sha-2> --verification-status verified --verified-at <design-sha-2> \
  --regression-coverage "Ticket 002 AC + concurrency matrix row 3"
capstan-review finding-update session-tokens DR-002 --disposition fixed \
  --fixed-in <design-sha-2> --verification-status verified --verified-at <design-sha-2> \
  --regression-coverage "Ticket 004 AC + compatibility matrix row 5"
capstan-review record session-tokens design-review-2 --result pass --commit <design-sha-2>
capstan-review check session-tokens --stage design
# -> Gate (design) for session-tokens: PASS
```

Now `capstan-handoff session-tokens --docs docs/designs/session-tokens`
succeeds and launches Hamster.

## 2. Ticket pipeline (existing ticket-level gates unchanged)

Tickets `001`–`004` run through the normal per-ticket pipeline on fleet hosts:

1. `capstan-dispatch session-tokens 001 --role implementer`
2. `capstan-dispatch session-tokens 001 --role deslop` -> `capstan-gate session-tokens 001 deslop --commit <wip>`
3. `capstan-dispatch session-tokens 001 --role ticket-qa` -> `capstan-gate session-tokens 001 qa --commit <wip>`
4. `capstan-merge session-tokens 001`

Ticket-level gates remain separate from feature-level approval. Each merge onto
`feat/session-tokens` logs a branch event in `review.yaml`.

## 3. Feature verification: initial review fails and blocks

All four tickets are merged at feature commit `<feat-v1>` with `origin/main` at
`<base-v1>`.

Hamster runs Cross-OS QA (`qa-linux`, `qa-macos`) and records both passes bound
to `<feat-v1>` and `<base-v1>`.

Next, Hamster dispatches the independent reviewers in parallel — **without**
passing prior QA `PASS` reports to `adversarial-review` and **without** sharing
conclusions across specialists:

```bash
capstan-dispatch session-tokens adversarial-review --role adversarial-reviewer
capstan-dispatch session-tokens review-backend --role specialist-reviewer
capstan-dispatch session-tokens review-db --role specialist-reviewer
capstan-dispatch session-tokens review-client --role specialist-reviewer
capstan-dispatch session-tokens review-compat --role specialist-reviewer
capstan-dispatch session-tokens review-concurrency --role specialist-reviewer
```

Note: trying to dispatch `review-consolidation` early is mechanically rejected
until all six independent reviewers record results.

Results from the independent passes at `<feat-v1>` / `<base-v1>`:

- `review-backend`: **pass** (no unresolved high/blocking findings).
- `review-db`: **pass** (migrations expand-first, constraints solid).
- `review-client`: **fail** — files `F-001` (`blocking`, `reproduced`):
  in-flight SDK `refresh()` overwrites cleared local store after `logout()` when
  synchronized with a deterministic barrier.
- `review-concurrency`: **fail** — independently reproduces `F-001` on the
  server/client boundary and confirms final client store resurrects the revoked
  token.
- `review-compat`: **blocked** — files `F-002` (`high`,
  `missing-verification`): rollback-after-writes test used a handwritten JSON
  fixture instead of running the actual `origin/main` v1 binary! Also files
  `F-005` (`high`, `source-inspection`, `--stage production-enablement`):
  alerting dashboard for v1/v2 dual-read fallback errors is required before
  enabling the feature flag in production.
- `adversarial-review`: **fail** — files `F-003` (`high`, `reproduced`,
  `scope_relation: pre-existing`, `feature_depends_on: true`,
  `increases_consequences: true`): a pre-existing token header parser accepts
  duplicate `Authorization` headers; previously benign for stateless tokens,
  but now lets a stale rotated token bypass revocation checks! Also logs `F-004`
  (`medium`, `out-of-scope`): unrelated legacy metric naming cleanup.

Hamster records the findings and verdicts:

```bash
capstan-review finding-add session-tokens --id F-001 --phase specialist-review \
  --reviewer review-client --severity blocking \
  --title "In-flight refresh resurrects revoked credential after logout" \
  --impact "Logged-out client retains a working refresh token in local store" \
  --prerequisites "logout() executes while refresh() is awaiting network response" \
  --evidence-kind reproduced --evidence "barrier test refresh_vs_logout_test failed: store non-empty" \
  --component client --owner ticket-005

capstan-review finding-add session-tokens --id F-002 --phase specialist-review \
  --reviewer review-compat --severity high \
  --title "Rollback test uses handwritten fixture instead of real v1 binary" \
  --impact "Actual v1 parser behavior on v2 rows is unverified" \
  --prerequisites "Rolling back server to v1 after v2 writes session rows" \
  --evidence-kind missing-verification --evidence "tests/compat_test.py hardcodes v1_row dict" \
  --component compat --owner ticket-005

capstan-review finding-add session-tokens --id F-003 --phase adversarial-review \
  --reviewer adversarial-review --severity high \
  --title "Duplicate Authorization header bypasses revocation lookup" \
  --impact "Revoked rotated token accepted when paired with second header" \
  --prerequisites "Client sends two Authorization headers" \
  --evidence-kind reproduced --evidence "scratch probe curl/unit repro accepted revoked token" \
  --component backend --scope-relation pre-existing \
  --feature-depends-on --increases-consequences \
  --preexisting-assessment "New revocation path depends on parsed header; feature amplifies bug to revocation bypass" \
  --owner ticket-005

capstan-review finding-add session-tokens --id F-004 --phase adversarial-review \
  --reviewer adversarial-review --severity medium \
  --title "Legacy auth metric counter name inconsistent" \
  --impact "Minor dashboard ergonomics only" \
  --prerequisites "Viewing legacy metrics" \
  --evidence-kind source-inspection --evidence "src/metrics/legacy.py:42" \
  --component backend --scope-relation out-of-scope \
  --disposition out-of-scope-deferred \
  --out-of-scope-rationale "Pre-existing unrelated metric name; not part of token rotation" \
  --tracking-ref "open-question:legacy-metric-rename" --owner backlog

capstan-review finding-add session-tokens --id F-005 --phase specialist-review \
  --reviewer review-compat --severity high \
  --title "Dual-read fallback error alert missing before production rollout" \
  --impact "Silent fallback spike during production enablement" \
  --prerequisites "Feature flag enabled in production" \
  --evidence-kind source-inspection --evidence "deploy/alerts.yaml has no v2 fallback rule" \
  --component compat --stage production-enablement --owner ops-rollout
```

Mechanical enforcement in action:

- Trying to dismiss `F-003` as `pre-existing-unaffected` is **rejected**
  because `feature_depends_on=true` and `increases_consequences=true`.
- Trying to record `review-compat` as `pass` while `F-002` is open is
  **rejected** (`missing-verification` requires `blocked`).
- Running `capstan-review check session-tokens --stage pr` returns **`BLOCKED`**
  (exit code 2), listing `F-002`, `F-001`, `F-003`, and missing
  `review-consolidation`.

Hamster dispatches `review-consolidation`, which confirms `F-001`–`F-003` as
merge blockers, validates `F-004` as properly deferred, confirms `F-005` is
genuinely a `production-enablement` requirement (since the new path is behind a
disabled feature flag on merge), and reports `Result: fail`.

## 4. Remediation and targeted invalidation

With the user's approval, Hamster adds fix ticket `005` touching `sdk/auth/`,
`src/auth/`, and `deploy/` (never touching `migrations/`):

- Adds a monotonic credential epoch check in `sdk/auth/` plus a deterministic
  barrier test (`test_refresh_vs_logout_barrier`) verifying both return error
  and empty persisted/in-memory client state.
- Replaces the handwritten v1 compatibility fixture with a test harness that
  checks out and runs the actual `origin/main` v1 serializer/deserializer
  against v2 rows and rollback state.
- Fixes duplicate `Authorization` header rejection in `src/auth/` with a unit
  regression test.

Ticket `005` passes `deslop` + `ticket-qa` and merges onto
`feat/session-tokens` at `<feat-v2>`.

Hamster runs `capstan-review freshness session-tokens`:

- `review-db` (`evaluated_paths: ["migrations/"]`): **FRESH** (`unaffected by
  non-overlapping changes`) — no need to repeat expensive DB migration review!
- `review-backend`, `review-client`, `review-compat`, `review-concurrency`,
  `adversarial-review`, `qa-linux`, `qa-macos`, `review-consolidation`:
  **STALE** (`feature-changed`).

Hamster reruns ONLY the stale checks (`qa-linux-2`, `qa-macos-2`,
`review-backend-2`, `review-client-2`, `review-compat-2`,
`review-concurrency-2`, `adversarial-review-2`), updates `F-001`–`F-003` to
`fixed` + `verified` at `<feat-v2>` with regression test references, and
records the fresh `pass` verdicts (including matrix attestations on
`review-compat-2` and `review-concurrency-2`).

## 5. Late base-branch drift introduces a new consumer

Right before Hamster runs `review-consolidation-2`, another PR lands on
`origin/main` (`<base-v2>`), adding `src/billing/session_client.py` which
imports `src/auth/token_store` and calls `verify_session_token`.

Hamster runs `capstan-review freshness session-tokens`:

```text
Feature session-tokens: feat=<feat-v2> base=main@<base-v2> merge_clean=yes
  STALE  qa-linux (qa-linux-2): new-base-consumer (base moved <base-v1> -> <base-v2>; new consumer(s): src/billing/session_client.py)
  STALE  review-compat (review-compat-2): new-base-consumer (... src/billing/session_client.py)
  STALE  adversarial-review (adversarial-review-2): new-base-consumer (... src/billing/session_client.py)
  FRESH  review-db (review-db): unaffected by non-overlapping changes
```

`capstan-review check session-tokens --stage pr` **FAILS** automatically due to
the unreviewed base-branch consumer!

Hamster rebases `feat/session-tokens` onto `origin/main` (`<feat-v3>`),
verifies `src/billing/session_client.py` against the updated token contract,
reruns the invalidated checks on `<feat-v3>` / `<base-v2>`, and runs
`review-consolidation-2`, which verifies all fixes, matrices, and the new
billing consumer and reports `pass`.

## 6. Eventual PR approval and production-enablement gate

```bash
capstan-review check session-tokens --stage pr
# -> Gate (pr) for session-tokens: PASS (exit 0)
```

Notice `F-005` (`stage: production-enablement`) does NOT block merging code
behind a disabled feature flag, and appears clearly in the PR summary.

Before any Capstan-controlled merge:

```bash
capstan-review check session-tokens --stage merge
# -> Gate (merge) for session-tokens: PASS (exit 0)
```

Before enabling the feature flag in production, the operator runs:

```bash
capstan-review check session-tokens --stage production-enablement
# -> Gate (production-enablement) for session-tokens: FAIL
#    FAIL: unresolved high finding F-005: Dual-read fallback error alert missing before production rollout
```

Either `F-005` is implemented and verified, or a human explicitly accepts the
residual risk with rationale, mitigation, and re-evaluation condition:

```bash
capstan-review accept-risk session-tokens F-005 \
  --authorized-by w3irdrobot \
  --rationale "Canary rollout is manually monitored for 48h on staging and 1% prod" \
  --mitigation "Manual dashboard watch + instant kill-switch flag" \
  --reevaluation "Before expanding rollout past 5% traffic or 2027-01-15"

capstan-review check session-tokens --stage production-enablement
# -> Gate (production-enablement) for session-tokens: PASS (exit 0)
```
