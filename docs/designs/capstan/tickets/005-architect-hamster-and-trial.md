---
id: "005"
status: checks pending
depends_on: ["001", "002", "003", "004"]
blockers: []
---

# 005 — Architect and Hamster skills, `capstan-sync`, and an end-to-end trial

## Outcome

On a freshly synced node I can design a real feature with the Architect, hand it
off, and get back a `feat/<feature>` branch that passed per-ticket QA, Linux and
macOS QA, and a cold final review, without babysitting it. After that,
`design-workflow` and `program-pm` can retire.

## Scope

- `skills/capstan-architect/`: design with Alex, write design, decisions, and
  tickets in the target repo's expected location using the 002 schema, run
  `capstan-plan`, and `capstan-handoff` on approval. Carries over what still holds
  from `design-workflow` and its writing guide.
- `skills/capstan-hamster/`: the coordinator loop. Create `feat/<feature>`,
  dispatch available tickets, run each ticket's Implementer, Deslop, QA pipeline
  with the three-round cap, merge, keep the heartbeat while busy, run cross-OS QA
  with in-place Fixers and the Final Reviewer, and bring Alex only the things
  [D-006](../decisions.md#d-006--hamster-runs-unblocked-tickets-on-its-own) lists.
  Carries over what still holds from `program-pm` and its orchestration notes.
- `capstan/roles/*.md`: briefs for Implementer, Deslop, Ticket QA, Cross-OS QA,
  Fixer, and Final Reviewer, including the structured report each returns.
- `capstan-sync`: extend `link.py` to link `~/.local/bin/capstan-*` and
  optionally export Paseo profiles, with `--pull`, `--rev <sha>`, and
  `--all-hosts` per [D-003](../decisions.md#d-003--sync-never-pulls-over-a-dirty-checkout).
  Also link agentfiles' global gitignore to `~/.config/git/ignore`
  ([D-019](../decisions.md#d-019--a-global-gitignore-from-agentfiles)), reporting
  a conflict if that file exists or `core.excludesFile` is set. Update
  `README.md`, `SETUP.md`, and CI's link rehearsal to match.
- An end-to-end trial on a small real feature picked with Alex.
- After a passing trial and Alex's go-ahead, retire `design-workflow` and
  `program-pm` in a separate change.

## Dependencies and decisions

Depends on 001 through 004; 001 registers the Mac mini the trial's macOS QA
runs on. Implements
[D-002](../decisions.md#d-002--live-in-agentfiles-installed-by-capstan-sync),
[D-003](../decisions.md#d-003--sync-never-pulls-over-a-dirty-checkout),
[D-006](../decisions.md#d-006--hamster-runs-unblocked-tickets-on-its-own),
[D-010](../decisions.md#d-010--cross-os-qa-from-github-in-place-fixers-cold-final-review),
and [D-014](../decisions.md#d-014--runtime-state-on-the-pm-node-a-heartbeat-only-while-busy).

## Implementation plan

Paths are proposed.

1. Role briefs, written against the working 001–004 scripts.
2. The Hamster skill, then the Architect skill.
3. `link.py` changes for `~/.local/bin` and `capstan-sync`, keeping its current
   conflict behavior: it never replaces a file or a foreign link.
4. README, SETUP, and CI updates.
5. Sync `agent-node` and the Mac mini, then run the trial and record it here.

## Acceptance criteria

- [ ] `capstan-sync --pull` refuses a dirty checkout and reports it; on a clean
      one it fast-forwards and links. `--all-hosts` does the same per host.
- [x] Rerunning `link.py` or `capstan-sync` changes nothing, and CI's rehearsal
      covers the new links.
- [ ] In the trial, the Architect detaches after handoff, Hamster runs unblocked
      tickets in parallel across at least two hosts, every ticket gets a Deslop
      pass, and every merged ticket is one commit on `feat/<feature>`.
- [x] Cross-OS QA runs on Linux and macOS from the pushed branch, and the Final
      Reviewer is on a family other than the dominant ticket family.
- [x] Hamster interrupted Alex only for the D-006 cases and asked before opening
      the PR.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- Existing tests plus a `link.py` test or CI rehearsal for the `~/.local/bin`
  links and the dirty-checkout refusal.
- The trial is the real validation. Record the feature, hosts, models per role,
  QA rounds, interrupts, and evidence paths under
  `~/.local/state/capstan/<repo>/<feature>/`.

## Results

### Build, 2026-12-04

What's built, before review and the trial:

- `capstan/roles/`: a shared `common.md` (gates, scratch, the report header
  `Role:`/`Result:`/`Commit:`) and briefs for Implementer, Deslop, Ticket QA,
  Cross-OS QA, Fixer, and Final Reviewer. Workers may not edit ticket files or
  statuses, after the 003 trial's QA marked its own ticket done.
  `capstan-dispatch` puts the shared brief, the role's brief, and optional
  `--notes` (QA findings for a Fixer or a fix round) in the worker's prompt,
  since a worker's checkout is the target repo, not agentfiles.
- Feature checks as stand-in tickets
  ([D-022](../decisions.md#d-022--feature-checks-run-as-stand-in-tickets)):
  `qa-linux`, `qa-macos`, and `final-review` get placements, gates, and merges
  like tickets; a Fixer dispatched on a check lands in the QA runner's
  workspace, which replaces 003's `--workspace`/`--host` options. The Final
  Reviewer avoids the families that implemented the most tickets. Placements
  now record their start commit, and cleanup removes an unmerged worktree that's
  still there.
- `capstan-gate <feature> <id> deslop|qa --commit <sha>` records a pass after
  checking the commit is what's on origin; a small fix round can carry Deslop's
  pass with `--carried-from`
  ([D-024](../decisions.md#d-024--small-fix-rounds-carry-deslops-pass)).
- `skills/capstan-hamster` and `skills/capstan-architect`, the latter with its
  own copy of `design-workflow`'s writing guide and Capstan templates. Hamster
  creates `feat/<feature>` and makes one closing doc commit itself
  ([D-023](../decisions.md#d-023--hamsters-own-commits-on-featfeature)).
- `link.py`: always links `git/ignore` to `~/.config/git/ignore`, refusing an
  existing file, a custom `XDG_CONFIG_HOME`, or `core.excludesFile`; with
  `--capstan`, links every `capstan-*` command and `capstan-sync` into
  `~/.local/bin`. Run as `capstan-sync`, it pulls (`--pull`, `--rev`) a clean
  `main` fast-forward only and reruns the pulled code, builds the tools and the
  helper's packages, relinks the tools already linked here, and with
  `--all-hosts` runs `capstan-sync --pull` on other hosts through Paseo
  terminals rather than SSH. Exporting Paseo profiles is left out; nothing
  needs one yet.
- README, SETUP, `capstan/tickets.md`, and CI's rehearsal updated.

Checks run: 97 tests, including new ones for feature checks, the Final
Reviewer's families, the links, the gitignore conflicts, and the pull rule
against a real origin and clone; ruff clean on the changed Python. CI's
rehearsal script was run locally against a scratch home and its second run
changed nothing; scratch removed. A worker prompt was rendered with the real
briefs.

### Review round 1, 2026-12-04

Codex `gpt-6.2-sol` failed it with twelve findings. Fixed:

- `capstan-sync --pull` merges with `--no-overwrite-ignore`, so an ignored
  local file a new commit would track stops the pull instead of being
  replaced; it rechecks the checkout right before merging, resolves
  `refs/remotes/origin/main` in full, and fails unless `HEAD` ends at the
  target, so an older `--rev` no longer "succeeds". `--all-hosts` sends other
  hosts the exact commit this one reached, and only pulls them when this one
  pulled.
- The gitignore check reads `core.excludesFile` through `--includes` and
  stops on an unreadable config.
- Workers run `capstan-guard` before every push and don't push without it
  (D-007), and leave nothing uncommitted. Ticket QA, Cross-OS QA, and the Final
  Reviewer stop if the worktree isn't clean, since a matching `HEAD` doesn't
  prove the files on disk are the commit's.
- Hamster counts an OS's pass only if its tree matches `origin/feat/<feature>`'s
  current tree, and reruns any OS whose pass predates another OS's fix.
- `capstan-gate` matches the exact ref in `ls-remote`'s output.
- Feature checks need a valid plan with every ticket `done`, take only their
  own roles, and a Fixer or Deslop needs the QA runner's placement first.
- A first placement only considers hosts offering a model for the role, so
  a Final Reviewer isn't stranded on a host with only the avoided family.
- The skill archives with `capstan-paseo archive-agent --server`, keeps the
  heartbeat while a ticket waits for a slot, and sends a Fixer's `shared` to
  Alex. The Architect's templates now carry the ticket field rules, and a
  stale comment about carrying Deslop passes is gone.

Declined: treating ignored files as work when cleanup removes an unmerged
check's worktree. Cleanup already treats ignored files as build output for
merged tickets (004), and the briefs keep scratch and evidence outside the
repository. Also declined: splitting the commit, since one commit per ticket
is how this build runs. Left as a known limit: a repo with a workspace adapter
can only be placed on this node, so its `qa-macos` can't run until MDE works
remotely; dispatch fails and says so.

Checks: 102 tests, with new ones for the ignored-file and stale-pin pulls, the
included `excludesFile`, and check roles; ruff clean.

### Review round 2, 2026-12-04

Failed with seven findings, all fixed:

- QA, Cross-OS QA, and the Final Reviewer also list ignored files, and stop
  (or rerun their deciding checks in a fresh clone) when a worker-written
  config or env file could change behavior.
- Cleanup keeps a worktree holding files the global gitignore names, such as
  `.env` and keys, as `local files`, merged or not; other ignored files still
  count as build output. My round-1 decline was wrong for those.
- Hamster needs each OS's pass at the exact `origin/feat/<feature>` tip, not an
  equal tree, since builds can read Git metadata.
- A ticket's first placement only takes a host that also offers a Deslop model
  and Ticket QA from another family than the Implementer it picks; the model
  picked while placing is the one launched, with no second lookup.
- A check's Fixer or Deslop needs a recorded QA runner agent, not just a
  placement a failed launch could leave.
- `--all-hosts` goes with `--pull` only; the pull fetches `main` by name, so a
  `main` gone from origin fails rather than using a stale ref; the gitignore
  check covers the system config too.

Checks: 107 tests, ruff clean.

### Review round 3, 2026-12-04

Failed with five findings. Handled by me after the three-round cap and not
re-reviewed:

- The QA briefs list ignored files with `--untracked-files=all`, so a config
  inside an ignored directory shows up.
- The Hamster skill names `capstan-sync --pull --all-hosts`, which the parser
  accepts.
- A Cross-OS QA runner is only placed on a host that also offers Fixer and
  Deslop models, as the Implementer already was for Deslop.
- `capstan-sync --rev` only takes a commit on `origin/main`, so every host can
  reach a pin from the same fetch.

Cleanup still removes a worktree whose only extra files are ignored ones
outside the global gitignore's patterns, such as a repo's own ignored
`config.local.toml`. Telling those from build output needs per-repo knowledge.
Alex chose to keep this rule on 2026-12-04 over keeping every worktree with
ignored files or only reporting them.

Checks: 109 tests, ruff clean on the changed Python. Reviewer archived.

Not yet checked: any of it live. `capstan-sync` can't run for real on
`agent-node` until this is on `main`, since the node's links point at the main
checkout; `--all-hosts` needs `capstan-sync` linked on the Mac first. Review
and the trial are next.

### Deployment and decisions after review, 2026-12-04

- PR #3 opened from `feat/capstan` to `main`. CI first failed: `gitops` copied
  the environment at import, so the merge tests' Git identity never reached
  Git and they only passed where a global identity existed. Fixed; CI green.
- With Alex's go-ahead, `agent-node`'s and the Mac's linked agentfiles
  checkouts were detached at `origin/feat/capstan` and set up with
  `link.py --capstan` and `capstan-sync`. No conflicts on either; a second
  `capstan-sync` changed nothing on both.
- Alex confirmed D-022 and D-023, replaced D-024 with a Deslop carry for small
  fix rounds (`capstan-gate --carried-from`, checked by ancestry against the
  recorded pass), and chose D-025: hosts are asked with a dry-run push whether
  they can push to a repo, since the Mac's token only reaches MaplePrivacyLabs.
  Probed live: `agent-node` can push to agentfiles, the Mac can't.
- `capstan-handoff` starts Hamster in the pool's unattended mode, as Alex chose.

### Trial, 2026-12-04

Feature `cli-polish` in agentfiles (PR #4, `feat/cli-polish` into
`feat/capstan`): 001 `capstan-status --feature`, 002 a command reference, and
003, which Hamster added after macOS QA, skipping two Linux-only test suites
off Linux. The record is
`~/.local/state/capstan/github.com/w3irdrobot/agentfiles/cli-polish/hamster.md`,
with every worker report under `reports/`.

- The Architect (this session) handed off with `capstan-handoff` and didn't
  follow Hamster. Hamster ran on `claude/claude-opus-5-5` in bypass mode.
- 001 and 002 ran in parallel on `agent-node`. Implementers `maple/glm-5-3`
  and `maple/inkling-2-small`, then Deslop `maple/ergo` on both (one with
  edits), then QA `antigravity/gemini-4-neon` and `maple/glm-5-3-flash`, each
  on another family. Both passed in one round and merged as one commit each.
  003: `antigravity/gemini-4-neon`, Deslop `codex/gpt-6-luna`, QA
  `maple/inkling-2-small`, one round.
- Cross-OS QA: Linux (`maple/deepseek-v4-1-flash`) passed. macOS
  (`claude/claude-opus-5-5`, on the Mac with `can_push: false`) failed on 16
  tests in two suites for Linux-only tools, unrelated to the feature. With no
  Fixer possible on the Mac, Hamster asked Alex, then added ticket 003 on
  Linux. Reruns `qa-linux-2` and `qa-macos-2` (`codex/gpt-6.2-sol`) passed at
  the new tip.
- The Final Reviewer `claude/claude-fable-5-2` avoided the three implementer
  families (a tie) and passed twice, with three minor notes.
- Interrupts: asking to open the PR, and the macOS failure. Both are D-006
  cases.

Found by the trial:

- Feature checks refused to rerun once Hamster had set tickets to
  `ready for review`; Hamster worked around it by hand. Dispatch now accepts
  `ready for review` too.
- Workers in agentfiles worktrees had to `pnpm install` to run
  `capstan-paseo`, and two did it in the wrong directory and cleaned up. That
  only affects work on agentfiles itself.
- Alex asked for the macOS Fixer to run "elsewhere". Dispatch has no way to
  move a check's Fixer to another host; Hamster's new ticket did the job.

Not met: tickets didn't spread across two hosts, since the Mac can't push to
this repo, so it only ran QA. `capstan-sync --pull` and `--all-hosts` haven't
run live, since both checkouts sit detached on the feature branch until PR #3
merges. And the review never passed: the last round's findings were fixed
after the cap.

### Retirement deferred, 2026-12-04

Alex held the retirement: long-running designs on `agent-node` still use
`design-workflow` and `program-pm`. Both skills now open with a "retiring soon"
note, with their descriptions unchanged so those runs keep loading them. The
removal (closed PR #5) was dropped, branch and all; it gets redone when Alex
says those jobs are finished.
