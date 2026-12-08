# Secret approvals

`capstan-guard` blocks a push when gitleaks flags something in the outgoing
commits, and it ignores the repo's own `.gitleaks.toml`, `.gitleaksignore`, and
`gitleaks:allow` comments so a worker can't allowlist its own secret. That's
right, but until now the only way past a known false positive was editing
`capstan/gitleaks.toml`, which applies to every repo on every node. Secret
approvals let Alex approve one flagged value for one feature in one repo, and
nothing else.

Status: built, 2026-12-08.

## The problem

In Maple's `v3-session-server` feature, committed test vectors blocked a push:
deterministic hex under keys like `"shared_secret"` in a `testdata` JSON
fixture. gitleaks' `generic-api-key` rule can't tell a published test vector
from a live key, and it shouldn't have to. Someone who knows what the value is
should say so. The ways through were a global path allowlist or a hand
override.

A global path allowlist is wrong twice over. Capstan would have to know Maple's
layout, and two repos can share a path, so an allowlist written for one could
hide a real secret in the other. A hand override isn't recorded anywhere and
needs Alex at a terminal mid-feature.

## What using it looks like

A worker on `mac-mini` finishes ticket 003 and runs `capstan-guard` before
pushing `wip/v3-session-server/003`:

```text
$ capstan-guard
capstan-guard: possible secrets; refusing the push:
  testdata/vectors.json:14 generic-api-key in 4be1c09a7f21 sha256:9f2c00e1a0b7
```

It reports `blocked`, quoting that output and saying where the value comes
from ("RFC 9180 test vector, `shared_secret` of case A.1"). It never prints the
value itself. Hamster triages the finding. A live credential would go back to
the worker to drop from its history. This is a test vector, so Hamster asks
for the findings that `capstan-approve` scans on the ticket's host:

```text
$ capstan-approve v3-session-server 003
[
  {"hash": "sha256:9f2c00e1a0b7…", "rule": "generic-api-key",
   "file": "testdata/vectors.json", "line": 14, "commit": "4be1c09a7f21…",
   "approved": false}
]
```

Hamster brings Alex one question: the file and line, the rule, the hash
prefix, the host and worktree path so Alex can open the file himself, the
worker's explanation, and Hamster's recommendation. Alex says yes. Hamster
records it:

```text
$ capstan-approve v3-session-server 003 --hash 9f2c00e1a0b7 \
    --note "RFC 9180 A.1 shared_secret test vector"
```

That writes the approval on `agent-node` and copies it to every host the
feature has a workspace on. Hamster tells the worker to push again:

```text
$ capstan-guard
capstan-guard: allowed by approval:
  testdata/vectors.json:14 generic-api-key sha256:9f2c00e1a0b7
capstan-guard: no likely secrets
```

When ticket 003 merges, `capstan-merge`'s guard on the squash commit honors
the same approval. Ticket 005, a Fixer, or QA touching the same fixture pass
too. After the PR merges, `capstan-cleanup v3-session-server` deletes the
approvals everywhere.

## Current behavior

- `gitops.gitleaks_findings` runs gitleaks with `--redact`, Capstan's one
  `capstan/gitleaks.toml`, and the repo's ignore mechanisms turned off. It
  returns `RuleID`, `File`, `StartLine`, and `Commit` per finding.
- `cli.guard_range` raises on any finding. `capstan-guard` calls it for a
  worker's push, and `capstan-merge` passes it as the guard for the squash
  commit. Neither knows which feature it's guarding.
- `capstan/gitleaks.toml` extends gitleaks' defaults with one allowlist entry,
  the exact value `X25519MLKEM768` (PR #15).
- Hamster's runtime state lives in `~/.local/state/capstan/<host>/<owner>/<repo>/<feature>/`
  on `agent-node` ([D-014](decisions.md#d-014--runtime-state-on-the-pm-node-a-heartbeat-only-while-busy)).
  Worker hosts have no feature state today.

## The approach

### What an approval is

An approval is the SHA-256 of one exact flagged value, gitleaks' `Secret`
field, stored as `sha256:<hex>`. The rule ID, file, ticket, a note, and the
time it was recorded are kept for the record but don't affect matching. The
hash survives rebases, squashes, and moved files, which gitleaks fingerprints
don't, since they include the commit. It can't match anything but that value
([D-033](decisions.md#d-033--secret-approvals-are-value-hashes-scoped-to-one-feature)).

A feature's approvals live in one file, `approvals.yaml`, in its state
directory. The directory is keyed by the repo's `host/owner/name` and the
feature, so an approval is scoped to one repo and one feature with no paths in
Capstan's config. One file per feature, not per ticket: a fixture approved in
one ticket still passes when a later ticket, a Fixer, or the squash merge
touches it. Feature names can't be reused after cleanup, so an approval can't
leak into later work.

Proposed shape:

```yaml
approvals:
  - hash: sha256:9f2c00e1a0b7…   # full 64 hex digits
    rule: generic-api-key
    file: testdata/vectors.json
    ticket: "003"
    note: RFC 9180 A.1 shared_secret test vector
    recorded: 2026-12-08T17:02:11Z
```

### The guard

`capstan-guard` works out the feature from the branch it's on,
`wip/<feature>/<ticket>` or `feat/<feature>`, or takes `--feature` when
Hamster pushes from a checkout on another branch. On any other branch it loads
no approvals and behaves as it does today.

gitleaks runs without `--redact` so the guard can hash each `Secret` in
process. The value is dropped right after hashing and never printed, logged,
or stored. A finding whose hash is in the feature's approvals goes on an
"allowed by approval" list in the output. Anything else blocks as before. A
missing approvals file means no approvals; a file that won't parse fails the
guard closed.

`capstan-merge` passes the feature to the guard, so the squash commit is
checked against `agent-node`'s copy, the canonical one.

`capstan/gitleaks.toml` keeps only exact public constants that can't be a
secret in any repo, like `X25519MLKEM768`. Everything else is a feature
approval ([D-034](decisions.md#d-034--the-global-gitleaks-config-holds-only-public-constants)).

### Recording an approval

`capstan-approve <feature> <ticket>` runs on `agent-node`. The flagged commit
usually exists only on the worker's host, since the guard stopped the push. So
the command rescans there. Through `capstan-paseo run`, it runs
`capstan-guard --hashes` in the ticket's placed checkout, over the ticket's
commits that aren't on origin's `feat/<feature>` (or the default branch before
that exists). That scan prints one JSON line of findings: rule, file, line,
commit, and hash, never the value. With no `--hash`, `capstan-approve` prints
those findings with whether each is already approved, and records nothing.

With `--hash <prefix>` (repeatable, at least 12 hex digits) and `--note`, it
rescans the same way and records only hashes that the scan just returned,
each prefix matching exactly one. A worker's report never supplies the hash
([D-035](decisions.md#d-035--capstan-approve-rescans-on-the-tickets-host)).

The same command works for a feature check's ID (`qa-linux`, a Fixer's
change), since those have placements too.

### Getting approvals to worker hosts

Workers run the guard on their own host, so approvals have to be there.
`capstan-approve` writes `agent-node`'s file, then copies it with
`capstan-paseo run` to every other host that has a placement for the feature.
A host it can't reach is named in the error, and running
`capstan-approve <feature> --sync` retries the copy. `capstan-dispatch` also
copies the feature's approvals to the placed host on every dispatch, so a new
placement or a host that missed a sync picks them up before its worker starts
([D-036](decisions.md#d-036--approvals-are-pushed-to-placement-hosts)).

A worker host needs a `capstan-sync`'d Capstan for `--hashes`. An old one
fails the rescan with an unknown-option error, which is the existing "sync the
hosts first" rule in Hamster's skill.

### Who can grant one

Only `capstan-approve` writes approvals, only Hamster runs it, and only after
Alex approves the specific hashes. Workers have no command for it, and their
brief already forbids touching anything outside their workspace.

That's a convention, not an OS boundary. Workers run as the same Unix user
that owns the state directory, so a misbehaving agent could edit its host's
copy, or `agent-node`'s if it's placed there. The same is true of the gate
flags `capstan-merge` checks today. A worker's guard is itself a convention,
since a worker could just skip it. What's actually enforced is
`capstan-merge`'s guard, which reads `agent-node`'s canonical file
([D-037](decisions.md#d-037--approvals-trust-the-same-boundary-as-gate-flags)).

### When Hamster brings one to Alex

When a worker reports `blocked` by the guard, Hamster asks the worker what the
value is and where it comes from, without the value. A live or needed
credential is never approved. The worker removes it from its unpushed history,
or reports `needs-secret` if the work needs one. A fixture, test vector, or
public constant goes to Alex as one question per guard run: each finding's
file and line, rule, hash prefix, host and worktree path, the worker's
explanation, and Hamster's recommendation. Alex looks at the value on the host
himself when the explanation isn't enough, so nothing that might be a real
secret passes through Hamster's context. Hamster records only the hashes Alex
names ([D-038](decisions.md#d-038--hamster-triages-guard-blocks-before-asking-alex)).

### Cleanup

`capstan-cleanup` deletes the feature's approvals on `agent-node` and on every
host with a placement, whether or not that host's worktree was kept. A host it
can't reach goes in the `kept` report, like a kept worktree.

## Tradeoffs

- **Value-only matching.** An approved value passes anywhere in the feature,
  in any file. Binding to the file would break when a fixture moves, and the
  feature scope already bounds it. A low-entropy value like `password123`,
  once approved, passes everywhere in that feature; Hamster's triage and Alex's
  look are what stop that from being approved in the first place.
- **Copies on every host.** Pushing the file around is more moving parts than
  reading it from one place, but workers can't reach `agent-node`'s disk, and a
  worker's guard has to run before its push.
- **Rescan over trusting the report.** One more Paseo terminal per approval,
  in exchange for Hamster never recording a hash a worker made up.

## Open questions

- **Hamster's own commits.** Hamster pushes the design commits and the
  retirement commit with `capstan-guard --feature`. Those have no placement,
  so `capstan-approve` can't scan them. If one trips the guard, it's a doc
  quoting a flagged value, and Alex edits or overrides it by hand as today.
  It happened once, building this feature: this document's example output
  (`generic-api-key sha256:<12 hex>`) tripped `generic-api-key`, and Alex
  chose to reword the example rather than push around the guard.
- **Test coverage.** No repo test drives `capstan-cleanup`'s offline-host
  branch or asserts that a rerun retries a failed host, and `capstan-approve`'s
  scan on a `self` placement is covered only by QA's scratch runs. All three
  behaved correctly when checked by hand.

## Supporting documents

- [Capstan design](design.md) and [decision log](decisions.md), D-033 to D-039.
- [`capstan/gitleaks.toml`](../../../capstan/gitleaks.toml)
