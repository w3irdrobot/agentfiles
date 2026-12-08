---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — capstan-guard and capstan-merge honor a feature's approvals

## Outcome

A value hash in a feature's `approvals.yaml` lets that exact flagged value
through `capstan-guard` and `capstan-merge`'s guard, and the guard says which
findings an approval allowed. Unapproved findings still block. The guard also
has a `--hashes` mode that lists findings with their value hashes, which
ticket 002's `capstan-approve` runs on worker hosts.

## Scope

Included:

- Reading `~/.local/state/capstan/<host>/<owner>/<repo>/<feature>/approvals.yaml`
  (shape in [the design](../secret-approvals.md#what-an-approval-is)). Missing
  file: no approvals. A file that won't parse, or an entry whose `hash` isn't
  `sha256:` plus 64 lowercase hex digits, fails the guard closed with a clear
  error.
- Hashing each finding's gitleaks `Secret` with SHA-256 in process. gitleaks
  runs without `--redact`; the value is dropped right after hashing and never
  printed, logged, raised in an error, or returned.
- Finding the feature: `--feature <name>` if given, else the current branch
  `wip/<feature>/<ticket>` or `feat/<feature>`. Any other branch or a detached
  HEAD loads no approvals. The name goes through `gitops.check_name`.
- Guard output: an "allowed by approval" list (`file:line rule sha256:<first 12>`)
  printed whether or not the push is refused, then the blocking findings as
  today, each with its 12-digit hash prefix added.
- `capstan-guard --hashes [range]`: prints one JSON line, a list of
  `{rule, file, line, commit, hash}` with full hashes, and exits 0 whether or
  not there are findings. It still exits non-zero when gitleaks or the range
  fails.
- `capstan-merge` passes its feature to the guard.
- Docs: `capstan/README.md`'s `capstan-guard` line, and
  `capstan/roles/common.md`'s guard rule. A worker reports the guard's output
  lines, which carry hashes and never values, and says where each flagged
  value comes from.

Out of scope: `capstan-approve`, copying approvals to hosts (002), cleanup
(003), and any change to `capstan/gitleaks.toml`, which keeps its
`X25519MLKEM768` entry
([D-034](../decisions.md#d-034--the-global-gitleaks-config-holds-only-public-constants)).

## Dependencies and decisions

None. Implements
[D-033](../decisions.md#d-033--secret-approvals-are-value-hashes-scoped-to-one-feature);
read [D-037](../decisions.md#d-037--approvals-trust-the-same-boundary-as-gate-flags)
for why there's no protection beyond the file's location.

## Implementation plan

1. `capstan/lib/fleet.py`: `approvals_path(repo_key, feature)` and a loader
   returning the set of approved hashes, failing closed on bad content.
2. `capstan/lib/gitops.py`: `gitleaks_findings` drops `--redact`, adds a
   `hash` to each summary from `Secret`, and never keeps `Secret` or `Match`.
   Dedupe on the summary including the hash. Keep the reason in the docstring
   short and accurate.
3. `capstan/lib/gitops.py` or `cli.py`: a pure function that splits findings
   into allowed and blocking given a set of hashes, and one that maps a branch
   name to a feature or `None`. These are what the unit tests cover.
4. `capstan/lib/cli.py`: `guard_range(checkout, rev_range, feature=None)`
   loads approvals for the repo key from `remote.origin.url` and the feature,
   then prints and raises as above. `guard` gets `--feature` and `--hashes`.
   `merge` passes `args.feature` through `merge_ticket`'s guard callback.
5. New `tests/test_capstan_guard.py` on plain data, as the other Capstan tests
   do; no gitleaks in unit tests
   ([D-015](../decisions.md#d-015--lean-high-value-tests)).

## Acceptance criteria

- [ ] With an approved hash, a finding with that value is listed as allowed
      and doesn't block; a finding with a different value in the same file
      still blocks (unit test).
- [ ] Branch mapping: `wip/f/001` and `feat/f` give `f`; `main`, `wip/f`,
      and a detached HEAD give no feature; `--feature` overrides the branch
      (unit test).
- [ ] A malformed `approvals.yaml` or a bad `hash` entry makes the guard fail
      with an error naming the file, not pass (unit test).
- [ ] No code path prints, logs, or stores `Secret` or `Match`: `--hashes`
      output, guard errors, and merge output contain only rule, file, line,
      commit, and hash (unit test on the summary function, plus reading the
      diff).
- [ ] `capstan-merge` refuses an unapproved finding and accepts an approved
      one; the existing merge tests still pass
      (`python3 -m unittest tests.test_capstan_merge`).
- [ ] The real-gitleaks check in the validation plan shows the stored hash
      matches what gitleaks reports for a JSON test vector.
- [ ] `python3 -m unittest discover -s tests -v` passes; one concern per
      commit; readable to a maintainer.

## Validation plan

- `python3 -m unittest discover -s tests -v` (CI's command, system Python).
- Once, against real gitleaks, since the unit tests don't show what gitleaks
  puts in `Secret` for this case. On `agent-node`, in a scratch Git repo
  outside any checkout with an `origin` remote URL set, commit
  `testdata/vectors.json` holding `{"shared_secret": "<64 hex digits>"}` on
  branch `wip/scratch/001`. Run
  `HOME=<scratch home> CAPSTAN_TOOLS=$HOME/.local/state/capstan/tools capstan-guard HEAD`:
  it blocks and prints a hash prefix. `capstan-guard --hashes HEAD` prints
  the full hash. Write it into the scratch home's
  `.local/state/capstan/<key>/scratch/approvals.yaml` and rerun: it passes
  and lists the finding as allowed. Check that the hex value appears nowhere
  in any output. Delete the scratch directories by full path afterward.

## Results

Not started.
