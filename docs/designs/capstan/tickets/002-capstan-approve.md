---
id: "002"
status: planned
depends_on: ["001"]
blockers: []
os: any
workload: heavy
---

# 002 — Hamster records approvals with capstan-approve

## Outcome

Hamster can list a ticket's guard findings as scanned on the ticket's own
host, record the hashes Alex approved into the feature's approvals on
`agent-node`, and have them copied to every host the feature has a workspace
on. A worker blocked by the guard can then push after Hamster records the
approval, without being dispatched again. The Hamster skill says when to bring
an approval to Alex.

## Scope

Included:

- New `capstan-approve <feature> <ticket> [--repo .]`, which lists findings.
  It runs `capstan-guard --hashes` (from 001) in the ticket's placed checkout
  through `workspaces.run_on`, after fetching the feature base there. The
  range is the ticket's commits not on `refs/remotes/origin/<base>`, where
  `<base>` is `gitops.feature_base`. It prints JSON:
  `{hash, rule, file, line, commit, approved}` per finding. It records nothing.
- `capstan-approve <feature> <ticket> --hash <prefix> [--hash ...] --note <text>`
  rescans the same way, then records each prefix that matches exactly one
  scanned hash. A prefix shorter than 12 hex digits, matching none, or
  matching several is refused, and nothing is recorded. An already-approved
  hash isn't duplicated. The record holds the fields in
  [the design](../secret-approvals.md#what-an-approval-is). The write is
  atomic, like `fleet.save_ticket_state`, and runs under
  `state_lock("dispatch")`.
- After recording, copy `approvals.yaml` to every other host with a
  `placement` in the feature's ticket states (`feature_states`), through
  `run_on`. Report which hosts got it. If any failed, exit non-zero naming
  them. `capstan-approve <feature> --sync` retries the copy without scanning.
- `capstan-dispatch` copies the feature's approvals, if any, to the placed
  host before launching every worker.
- A feature check's ID (`qa-linux`, `final-review`) works like a ticket, since
  it has a placement.
- `capstan/bin/capstan-approve` link to `capstan-command`, the `COMMANDS`
  entry, and the `capstan/README.md` line.
- `skills/capstan-hamster/SKILL.md`: the triage-then-ask rule from
  [D-038](../decisions.md#d-038--hamster-triages-guard-blocks-before-asking-alex),
  how to list and record, and that the worker pushes again once the record
  succeeds. Add the approval question to "What needs Alex".

Out of scope: deleting approvals (003); scanning Hamster's own commits, which
have no placement (the design's open question); any guard change beyond 001.

## Dependencies and decisions

Depends on 001 for `capstan-guard --hashes` and the approvals loader.
Implements [D-035](../decisions.md#d-035--capstan-approve-rescans-on-the-tickets-host),
[D-036](../decisions.md#d-036--approvals-are-pushed-to-placement-hosts), and
the skill side of D-038.

## Implementation plan

1. `capstan/lib/cli.py`: `approve(argv)`. Keep the scan, prefix matching, and
   record merging as small functions on plain data.
2. Remote command: the scan runs `capstan-guard --hashes` in
   `placement["checkout"]` and parses the last line of `run_on`'s output, the
   way `plain_worktree` reads its commit. The copy writes the file through a
   quoted heredoc into a temp file in the same directory, then `mv`s it in
   place. Use `self` hosts directly without a terminal, as `workspaces` does.
3. `dispatch_worker`: call the copy for the placed host before
   `fleet.paseo("launch", ...)`. A failed copy stops the dispatch with a clear
   error.
4. Tests in `tests/test_capstan_guard.py` or a new `tests/test_capstan_approve.py`,
   with `fleet.paseo`/`run_on` mocked as `tests/test_capstan_workspaces.py`
   does.
5. Skill and README text.

## Acceptance criteria

- [ ] Listing records nothing and marks already-approved hashes (unit test).
- [ ] Recording with a prefix the scan didn't return, a short prefix, or an
      ambiguous prefix fails and leaves `approvals.yaml` unchanged
      (unit test).
- [ ] Recording a valid prefix stores the full hash with rule, file, ticket,
      note, and time; recording it again doesn't duplicate it (unit test).
- [ ] Sync targets are every placement host but `agent-node`, each once,
      including check placements; a failed host is named and the exit is
      non-zero; `--sync` retries (unit test with mocked `run_on`).
- [ ] `capstan-dispatch` copies approvals to the placed host before the
      launch call and stops if the copy fails (unit test with mocked
      `fleet.paseo`).
- [ ] The Hamster skill states the triage rule, never asks a worker for the
      value, and records only hashes Alex named (read the file).
- [ ] The real Paseo check in the validation plan passes.
- [ ] `python3 -m unittest discover -s tests -v` passes; one concern per
      commit; readable to a maintainer.

## Validation plan

- `python3 -m unittest discover -s tests -v`.
- Once, against real Paseo terminals, since mocks don't show the terminal
  output `run_on` returns. On `agent-node`, with `capstan-sync`'d Capstan on
  the hosts involved: make a scratch ticket state for a scratch feature and repo key under
  `~/.local/state/capstan/` whose placement points at a scratch checkout
  holding a committed test-vector fixture on `wip/<scratch>/001`. Run
  `capstan-approve` to list, then to record, and confirm the copy reached one
  other connected host with `capstan-paseo run` (`cat` the file there). Delete
  the scratch state and checkout on every host by full path afterward, and
  say which hosts were used.

## Results

Not started.
