# Capstan decisions

Significant accepted choices for [Capstan](design.md). Proposals stay in the
design's open questions until accepted.

These were all agreed with me in the design conversation that was handed off to
this workspace on 2026-12-03. The exact day of each agreement wasn't carried over,
so they're dated "by 2026-12-03". The **Why** lines summarize the reasoning
as it was handed off; correct any that misstate it.

## D-001 — Name it Capstan, with Hamster as coordinator

Accepted: by 2026-12-03

**Choice:** The harness and every command, skill, and branch prefix it owns use
`capstan` (`capstan-*`). The coordinator is Hamster (`capstan-hamster`), the
design role is `capstan-architect`, and a unit of work is a ticket.

**Why:** One short, distinctive prefix keeps scripts, skills, and Paseo agents
easy to find and keeps them from colliding with `design-workflow`'s "slices"
while both exist.

**Tradeoff:** Ticket docs use the slice metadata contract under a different name,
so the two vocabularies coexist until the old skills retire.

## D-002 — Live in agentfiles, installed by capstan-sync

Accepted: by 2026-12-03

**Choice:** Capstan's skills, role briefs, model pool, and scripts live in this
repo. `capstan-sync` extends `link.py` to also link `~/.local/bin/capstan-*` and
optionally export Paseo profiles. `design-workflow` and `program-pm` retire only
after Capstan passes an end-to-end trial.

**Why:** Every node already deploys `agentfiles`, and Capstan's agents load its
skills and instructions. Shipping both together means one sync keeps a node
consistent.

**Tradeoff:** `link.py` grows beyond linking instructions and skills, and the repo
carries orchestration code alongside its docs.

## D-003 — Sync never pulls over a dirty checkout

Accepted: by 2026-12-03

**Choice:** `capstan-sync --pull` and `--all-hosts` check that the `agentfiles`
checkout is clean, then fast-forward to `origin/main` or a pinned `--rev <sha>`,
then link. A dirty or diverged checkout stops the sync for that host and is
reported.

**Why:** Linked files are live config. The README already says never to reset or
stash a node's local edits; automating the pull mustn't weaken that.

**Tradeoff:** A host with local edits stays behind until someone deals with it by
hand.

## D-004 — Hub and spoke, with agent-node as the hub

Accepted: by 2026-12-03

**Choice:** Over Tailscale, `agent-node` runs the Architect and Hamster and is
also a Linux worker. My devices talk only to it. Other workers register on it
with `paseo host add --meta ...`, via `capstan-host-add`.

**Why:** One place holds state, locks, and the merge checkout, and I have one
thing to connect to from a laptop or phone.

**Tradeoff:** `agent-node` is a single point of failure for coordination, and its
own heavy-build slots are shared with the PM roles.

## D-005 — Handoff detaches Hamster from the Architect

Accepted: by 2026-12-03

**Choice:** `capstan-handoff` launches Hamster in the same Paseo workspace without
waiting and with `notifyOnFinish=false`, then immediately runs
`paseo agent detach <id>`.

**Why:** The Architect's job ends at an approved plan. If it keeps tracking
Hamster it wakes and spends tokens for the whole feature.

**Tradeoff:** Nothing reports Hamster's progress back to the Architect; I
follow Hamster directly. Depends on Paseo behavior that ticket 001 must verify.

## D-006 — Hamster runs unblocked tickets on its own

Accepted: by 2026-12-03

**Choice:** By default Hamster starts every available ticket in parallel without
asking. I can micro-manage at any time. Hamster interrupts me only for
blockers, a ticket failing its third QA round, anything needing a secret, and
outward-facing steps such as opening a PR or deploying.

**Why:** `program-pm` needs a go-ahead per slice. Approving the ticket plan
should be enough to start it, and I can still step in.

**Tradeoff:** Work starts without a per-ticket check-in, so a bad plan burns more
compute before anyone notices.

## D-007 — One feature branch, per-ticket wip branches, auto-push allowed

Accepted: by 2026-12-03

**Choice:** Each feature has one PR branch, `feat/<feature>`, off the base
branch. Workers build on `wip/<feature>/<ticket>`, run implement, deslop, and QA
on the same node, and push. Capstan may push `wip/<feature>/*` and
`feat/<feature>` on private and public repos without asking. Secrets are never
committed; if one is needed, work stops and Hamster brings it to me. A pre-push
guard blocks likely secrets (see D-018 and D-019 for how). Opening PRs and deploying
still need me.

**Why:** Pushing is how remote workers hand off and how cross-OS QA gets the
branch. Asking each time would stall the fleet; the guard and the no-secrets rule
carry the safety instead.

**Tradeoff:** Unreviewed work-in-progress branches appear on public remotes.

## D-008 — Hamster is the only writer to feat/<feature>

Accepted: by 2026-12-03

**Choice:** `capstan-merge`, run by Hamster on `agent-node` under a file lock,
is the only path onto `feat/<feature>`. It requires `deslop_passed` and
`qa_passed`, runs the pre-push guard, squashes to one commit per ticket unless
the ticket sets `preserve_commits: true`, pushes, deletes the remote `wip/`
branch, and returns JSON: `merged`, or `conflict` after `git merge --abort`.

**Why:** One enforced path means the gates can't be skipped and conflicts are
handled in one place. One commit per ticket gives me a history that reads like
the ticket plan.

**Tradeoff:** Merges serialize through one node and one lock.

Amended by: [D-023](#d-023--hamsters-own-commits-on-featfeature)

## D-009 — Same node and worktree for a ticket's whole pipeline

Accepted: by 2026-12-03

**Choice:** A ticket's Implementer, a mandatory fresh Deslop agent on a cheap
model running the `de-slop` skill, and Ticket QA on a different model family all
work in the same worktree on the same node. QA is capped at three rounds. From
round two the Implementer squashes as it fixes, QA judges readability too, and a
large fix round gets another Deslop. Implementer and QA stay alive across rounds
and are archived once the ticket merges; worktrees stay until `capstan-cleanup`
after the PR merges.

**Why:** Warm caches and the original reproducer make fix rounds fast. Running
deslop on every ticket stops readability from piling up into a separate polish
pass after reviewers have already passed the code.

**Tradeoff:** A slow or busy node keeps its ticket, and live agents and worktrees
hold resources until the ticket or PR is done.

Amended by: [D-024](#d-024--small-fix-rounds-carry-deslops-pass)

## D-010 — Cross-OS QA from GitHub, in-place Fixers, cold final review

Accepted: by 2026-12-03

**Choice:** After all tickets merge, Linux and macOS QA runners pull
`feat/<feature>` from GitHub in parallel. A failure report gives the repro
command, the error, a suspected root cause, and whether it's OS-specific or
shared. For an OS-specific failure, Hamster can spawn a Fixer inside that QA
runner's Paseo workspace to fix and push, then rerun QA. A fresh Final Reviewer
reviews `feat/<feature>` cold, on a model family other than the one that did
most of the tickets.

**Why:** macOS breakage used to surface on my machine. Testing the pushed
branch tests what a reviewer sees, and fixing where the failure reproduces skips
a cold rebuild. Independent review has caught blockers in-team review passed.

**Tradeoff:** Each feature pays for a full QA run per OS plus a final review,
even when tickets passed cleanly.

## D-011 — Live, fleet-wide slot counting with a scarce-OS reserve

Accepted: by 2026-12-03

**Choice:** `capstan-match` queries Paseo live on every dispatch and counts all
active `workload=heavy` agents on each host, from every feature and every
Hamster, against the host's `max_heavy` tag. It prefers general Linux nodes and
keeps one slot free on scarce hosts such as the Mac for jobs that need that OS.
A file lock at `~/.local/state/capstan/dispatch.lock` serializes dispatch across
Hamsters. `capstan-host-add` probes a node over SSH, confirms `max_heavy`,
`reserve_for`, and `checkout_root` with me, and registers it.

**Why:** Paseo already knows what's running, so a separate ledger would only
drift. The node's heavy-build limit is a convention, not a semaphore; this makes
it one across Hamsters.

**Tradeoff:** Agents not tagged `workload=heavy` don't count, and dispatch from
anywhere other than the PM node can't take the lock.

Amended by: [D-038](#d-038--any-os-jobs-run-anywhere-without-linux-preference-or-hook-pinning)

## D-012 — Model pool per role

Accepted: by 2026-12-03

**Choice:** `capstan/models.yaml` holds the pool below. Dispatch intersects it
with the host's installed providers, enforces cross-family diversity, and omits
`thinkingOptionId` where a model doesn't support it.

| Role | Models |
| --- | --- |
| Architect | `claude/claude-fable-5-2`, `antigravity/gemini-4-neon`, or whatever strong model I open |
| Hamster | `claude/claude-opus-5-5` (medium), `claude/claude-sonnet-5-5`, `codex/gpt-6.2-sol` |
| Implementer and Fixer | `claude/claude-opus-5-5`, `codex/gpt-6.2-sol`, `antigravity/gemini-4-neon`, `maple/inkling-2-small`, `maple/glm-5-3` |
| Deslop | `codex/gpt-6-luna`, `maple/glm-5-3-flash`, `maple/deepseek-v4-1-flash-1214` |
| Ticket QA and Cross-OS QA | the Implementer pool plus `maple/glm-5-3-flash`, `maple/deepseek-v4-1-flash-1214` |
| Final Reviewer | `claude/claude-fable-5-2`, `claude/claude-opus-5-5`, `codex/gpt-6.2-sol`, `antigravity/gemini-4-neon` |
| Security review and refusal fallback | `maple/inkling-2-small-uncensored` first; `maple/deepseek-v4-1-flash-1214-uncensored` last, paired with a stronger reviewer |

`codex/gpt-6.2-astra` and `maple/kimi-k3-1-pro` are excluded from every role.

**Why:** Different families catch different mistakes, and cheap models are good
enough for a focused deslop pass.

**Tradeoff:** Hamster has no Gemini option for now; I chose `gpt-6.2-sol`
over checking `6.1-sol` pricing on 2026-12-03.

Amended (2027-01-02): updated the Maple entries to match Maple's live catalog —
removed `maple/ergo` (no longer offered), moved `deepseek-v4-1-flash` and
`deepseek-v4-1-flash-1017-uncensored` to their `-1214` replacements, dropped
Maple from `adversarial-reviewer`, and moved `security-review` to the new
`maple/inkling-2-small-uncensored`.

## D-013 — Repo workspace setup when present, plain worktrees otherwise

Accepted: by 2026-12-03

Superseded by: [D-029](#d-029--plain-worktrees-for-every-repo-node-setup-in-nodemd)

**Choice:** `capstan-dispatch` uses a repo's own workspace setup through an
adapter hook. Without one it creates a plain Paseo worktree
with `isolation="worktree"`. Workers run unattended inside those isolated
worktrees, under the harness's gates.

**Why:** Some repos keep environment, logs, and secrets beside the source and
only work inside their own workspace tooling.

**Tradeoff:** Each adapter is code to maintain, and unattended workers rely on
worktree isolation plus the scripts' gates rather than per-command prompts.

## D-014 — Runtime state on the PM node; a heartbeat only while busy

Accepted: by 2026-12-03

**Choice:** Design and ticket docs stay where the target repo expects them.
Hamster's runtime state and saved worker reports live under
`~/.local/state/capstan/<repo>/<feature>/` on the PM node. Remote workers return
a structured Markdown report in their completion message. While workers are
active, Hamster keeps one Paseo heartbeat that runs `capstan-status`, and deletes
it when idle.

**Why:** Runtime state isn't something to commit or push, and the repo's docs
should only change when the plan does. An idle Hamster should cost nothing.

**Tradeoff:** State lives on one machine and isn't backed up by Git.

## D-015 — Lean, high-value tests

Accepted: by 2026-12-03

**Choice:** Test frontmatter dependency resolution, host matching including the
Mac slot reservation, cross-family model selection, and merge conflict abort.
Don't test boilerplate, thin wrappers, or third-party tools such as gitleaks.
(Amended 2026-12-04: the guard tests were dropped, since they'd only test
gitleaks.)

**Why:** Those are the places a bug quietly does the wrong thing: runs a blocked
ticket, oversubscribes a host, reviews with the same family, or leaves the merge
checkout half-merged.

**Tradeoff:** Wrapper and CLI-plumbing bugs surface in the end-to-end trial
rather than in unit tests.

## D-016 — Five-ticket build order

Accepted: by 2026-12-03

**Choice:** Build in this order: fleet spike and host tooling with handoff;
ticket schema, planner, and model pool; dispatch with the workspace adapter
hook; merge and cleanup; then the Architect and Hamster skills, role briefs,
`capstan-sync`, and an end-to-end trial. The tickets were deleted after the
build merged ([D-028](#d-028--tickets-are-deleted-once-their-feature-merges)).

**Why:** The riskiest unknowns are in Paseo's fleet features, so they go first.
The skills come last because they're written against scripts that already work.

**Tradeoff:** Nothing is usable end to end until ticket 005.

## D-017 — JSON for Capstan's data

Accepted: 2026-12-03

Superseded by: [D-018](#d-018--an-agentfiles-flake-supplies-capstans-tools)

**Choice:** The model pool is `capstan/models.json`, and Capstan's runtime state
and command output are JSON. Ticket frontmatter keeps the `---` block from
`design-workflow`, with one `key: value` per line where every value is a
one-line JSON literal (quoted strings, `[...]` arrays, `true`/`false`). A bare
word such as `status: planned` reads as a string, as it does in YAML, so existing
slice docs still parse.

**Why:** Python's standard library parses JSON but not YAML, and the rest of this
repo is standard-library Python. One-line JSON values are also valid YAML, so
existing slice docs, GitHub rendering, and `design-workflow` keep working.

**Tradeoff:** No comments in `models.json`, and multi-line YAML lists in
frontmatter are invalid for Capstan, so `capstan-plan` must reject them with a
clear error rather than misread them.

## D-018 — An agentfiles flake supplies Capstan's tools

Accepted: 2026-12-04

Supersedes: [D-017](#d-017--json-for-capstans-data)

**Choice:** agentfiles gets a `flake.nix` and `flake.lock` exposing a
`capstan-tools` package: Python 3 with PyYAML, and gitleaks for the pre-push
guard. `capstan-sync` builds it to `~/.local/state/capstan/tools`, and Capstan's
scripts run with that Python. `models.yaml` and ticket frontmatter are ordinary
YAML read with `yaml.safe_load`. Capstan's runtime state and command output stay
JSON.

**Why:** The pre-push guard needed gitleaks pinned on every node anyway. Once a
flake is there, adding PyYAML costs one line, and it drops the one-JSON-value-per-
line frontmatter rule D-017 needed to avoid a dependency. Building to an out-link
pins versions through `flake.lock` without changing anyone's Nix profile.

**Tradeoff:** Every Capstan host needs Nix with flakes. Tests stay on the system
Python by working on plain data and keeping `import yaml` in the loader, so CI
doesn't change. Updating gitleaks or PyYAML is a reviewed
`flake.lock` commit, not something a node picks up on its own.

## D-019 — A global gitignore from agentfiles

Accepted: 2026-12-04

**Choice:** agentfiles carries a gitignore that `link.py` links to
`~/.config/git/ignore` on every node, which Git reads as the global ignore file
when `core.excludesFile` isn't set. It covers secrets and anything else that
never belongs in a repo (`.env` files, keys, local scratch). The pre-push guard
drops the per-repo `private_paths` idea and only runs gitleaks.

**Why:** One file on every node keeps secret files out of every repo without
per-repo setup or anything for Hamster to pass around. Using Git's default path
means no Git config change.

**Tradeoff:** An ignore rule doesn't stop `git add -f` or a file that's already
tracked, and it can't see a secret pasted into a tracked file; gitleaks covers
those. A node with `core.excludesFile` set, or an existing `~/.config/git/ignore`,
is reported as a conflict rather than overridden.

## D-020 — The PM node's own tags live in a Capstan file

Accepted: 2026-12-04

**Choice:** `agent-node` keeps its host tags (`os`, `arch`, `max_heavy`, and so
on) in `~/.config/capstan/self.yaml`. `capstan-match` and `capstan-status` merge
it into the `self` entry from `list_hosts`.

**Why:** Paseo stores `--meta` only on registrations of other daemons, and the
daemon doing the listing appears as a bare `self` with no metadata. Registering
`agent-node` with itself would list it twice and invite double-counting.

**Tradeoff:** One node's tags live outside Paseo. If Paseo ever supports metadata
on `self`, move them there and delete the file.

## D-021 — A TypeScript helper talks to Paseo through its SDK

Accepted: 2026-12-04

**Choice:** `capstan/paseo/` holds `capstan-paseo`, a small TypeScript command on
`@getpaseo/client`, managed with pnpm and pinned by its lockfile and the flake's
Node. It is Capstan's only Paseo client: it reads hosts and their metadata, lists
agents with labels on every host, creates agents on a host by server ID, detaches
them, and updates host metadata. It connects to the local daemon with the
daemon's local credential, as the CLI does, and prints JSON for the Python
scripts. The source opens with a comment explaining why it's TypeScript.

**Why:** The CLI can only reach another daemon by its endpoint and credentials,
and doing these calls through Hamster's MCP tools would spend tokens on what are
plain API calls. The SDK's `hosts.client(serverId)` routes through `agent-node`'s
daemon. Checked on 2026-12-04 with SDK 0.19.1: it listed the Mac's metadata and
agents, and local agents with labels, with no Mac password.

**Tradeoff:** Capstan now has two languages and a pnpm lockfile to keep current
with the daemon's version. The TypeScript stays limited to Paseo I/O.

## D-022 — Feature checks run as stand-in tickets

Accepted: 2026-12-04, proposed by the Capstan lead and confirmed by me.

**Choice:** Cross-OS QA and the final review are dispatched under reserved IDs
(`qa-linux`, `qa-macos`, `final-review`, with `-2` and so on for reruns) that
behave like tickets: each gets one placement on a matching host, a
`wip/<feature>/<id>` branch off `feat/<feature>`, gates, and the merge path. A
Fixer is dispatched on the same ID, so it lands in the QA runner's workspace.
Dispatch keeps the Final Reviewer off the families that implemented the most
tickets. Cleanup removes a check's worktree that never merged while it's still
at the commit it started from.

**Why:** It reuses placement, the slot count, gates, merge, and cleanup instead
of adding a second path for feature-wide work, and a Fixer's change reaches
`feat/<feature>` through the same checks as any ticket's.

**Tradeoff:** Ticket IDs must stay numeric so they never collide with a check,
and a QA run that passes still leaves a `wip/` branch in its workspace until
cleanup.

## D-023 — Hamster's own commits on feat/<feature>

Accepted: 2026-12-04, proposed by the Capstan lead and confirmed by me.

Amends: [D-008](#d-008--hamster-is-the-only-writer-to-featfeature)

**Choice:** Besides `capstan-merge`, Hamster pushes `feat/<feature>` itself
twice: to create it from the base branch plus the Architect's design commits,
and for one closing commit that sets the tickets' statuses and Results. Both
run `capstan-guard` first. Until then Hamster keeps ticket statuses as
uncommitted edits in its checkout, which `capstan-plan` reads.

**Why:** Workers read their ticket from the branch they start on, so the docs
must be on `feat/<feature>` before the first dispatch. Committing every status
change would put a commit between every ticket merge.

**Tradeoff:** Two writes skip the deslop and QA gates; they only touch the
design docs, which I review with the PR.

## D-024 — Small fix rounds carry Deslop's pass

Accepted: 2026-12-04, by me.

Amends: [D-009](#d-009--same-node-and-worktree-for-a-tickets-whole-pipeline)

**Choice:** `capstan-gate` records the exact commit a Deslop or QA pass
approved, and `capstan-merge` needs both to equal the branch tip. After a
large fix round Hamster dispatches a fresh Deslop. After a small one, a few
lines fixing QA's findings with no new files, Hamster carries the last pass
forward with `capstan-gate ... deslop --commit <new> --carried-from <old>`.
That only works when `<old>` is the recorded pass and an ancestor of `<new>`
on origin, so rewritten history always gets a fresh Deslop. Each carry is kept
in the ticket's state.

**Why:** A Deslop run for a one-line fix costs more than it catches. Checking
ancestry and the recorded pass keeps 004's guarantee: nothing pushed after QA
merges without QA, and a carry can't skip work Deslop never saw on the branch.

**Considered:** A fresh Deslop every round, proposed first; I chose the
cheaper carry.

**Tradeoff:** Whether a round is small is Hamster's judgment, and a carried
round's lines get QA's readability check but not Deslop's.

## D-025 — Push access is asked per host and repo

Accepted: 2026-12-04, by me.

**Choice:** When `capstan-dispatch` first places a ticket, it asks the
chosen host whether its Git credentials can push to the repo, with a dry-run
push of an unused ref. A host that can't push doesn't get tickets. A
Cross-OS QA runner can still run there, since it never pushes. Its placement
records the answer, and dispatch then refuses a Fixer or Deslop on that check,
so Hamster brings an OS-specific failure there to me.

**Why:** The Mac mini's token is scoped to MaplePrivacyLabs by design, so it
can push Maple branches but not `w3irdrobot/agentfiles` ones. Asking Git
follows whatever each host's credentials actually allow; a host tag listing
owners would drift from the real token.

**Tradeoff:** One extra Paseo terminal per placement, and a cloned checkout on
the host before the check. A macOS-only failure in a repo the Mac can't push
to needs me instead of an in-place Fixer.

## D-026 — Cleanup treats ignored files as build output, except secrets

Accepted: 2026-12-04, by me.

**Choice:** `capstan-cleanup` removes a worktree whose only extra files are
ignored ones, unless they match the global gitignore's patterns, such as
`.env` files and keys. Those keep the worktree, as do tracked changes and
untracked files.

**Why:** Build output is ignored, so treating every ignored file as work would
keep every built worktree. The global gitignore already names the local files
nobody should lose.

**Considered:** Keeping any worktree with ignored files outside a list of
build directories, or having cleanup only report worktrees.

**Tradeoff:** A repo's own ignored local config, such as a
`config.local.toml`, is removed with its worktree.

Amended by capstan-v3-fixes D-002 (2026-12-16): an ignored file under a
`target/` or `node_modules/` directory is build output after all, and cleanup
removes it with the worktree. Builds copy public keys into those directories,
and a bundled runtime carries its own trust roots; in the v3 runs the rule
kept 12 workspaces for 33 harmless files.

## D-027 — Hamster runs unattended

Accepted: 2026-12-04, by me.

**Choice:** `capstan-handoff` starts Hamster in the model pool's unattended
mode for its provider, as dispatch does for workers.

**Why:** Hamster runs `capstan-dispatch`, `capstan-gate`, `capstan-merge`, and
Git commands all day. Approving each would put me back to babysitting.

**Tradeoff:** Capstan's scripts and the skill's rules are Hamster's only
gates. Opening a PR and deploying still go to me by the skill, not by a
permission prompt.

## D-028 — Tickets are deleted once their feature merges

Accepted: 2026-12-04, by me.

Superseded by: [D-032](#d-032--tickets-are-retired-before-the-pull-request)

**Choice:** Tickets live in the repo only while their feature is being built,
since workers read them from the branch and `capstan-plan` reads their
statuses. After the feature's PR merges, a follow-up change moves any open
gaps from the tickets' Results into the design's open questions, records
anything decided in the decision log, and deletes the `tickets/` directory.
The design and decision log stay.

**Why:** Once merged, a ticket's plan is done and its Results are a build log
that Git history and the PR already keep. The design says what the thing is
and the decision log says why; those are what a later reader needs.

**Tradeoff:** Reading how a feature was built means going to Git history or
the PR, and the follow-up change is one more PR per feature.

## D-029 — Plain worktrees for every repo; node setup in `node.md`

Accepted: 2026-12-04, by me.

Superseded by: [D-031](#d-031--per-repo-workspace-hooks-in-node-config)

**Choice:** `capstan-dispatch` gives every repo a plain Paseo worktree under the
host's `checkout_root`, and workers run unattended inside those worktrees
under the harness's gates, as before. Capstan has no workspace adapters and no
`~/.config/capstan/workspaces.yaml`. Anything a repo needs on a node beyond a
checkout, such as a repo's own workspace tooling, is that node's setup and goes
in its `node.md`, which is set up along with the node.

**Why:** Builder nodes serve specific purposes, and each one's `node.md`
already carries what agents there need to know. An adapter in Capstan
duplicated that, only worked on the node it was written for, and pinned
placements to that node.

**Tradeoff:** Capstan won't prepare a repo's own workspace on its own. A worker
on a repo that needs one relies on the node's guidance to set it up inside its
worktree.

## D-030 — Skip Deslop on small tickets and use low thinking when it runs

Amends [D-012](#d-012--model-pool-per-role) and
[D-024](#d-024--small-fix-rounds-carry-deslops-pass).

**Choice:** Hamster can use `capstan-gate ... deslop --commit <tip> --skip-small`
when the ticket adds plus deletes fewer than 35 lines, adds no files, and
changes no binary files. Git measures the full diff from the merge base with
the feature branch on origin, or origin's default branch when the feature
branch doesn't exist. Renames count as a deletion and an added path. The gate
records the skipped commit and line count alongside the approval.
QA must still pass the exact commit. If the tip changes, Hamster checks that
the whole ticket still qualifies or runs Deslop. Carrying an approval requires
an actual Deslop pass.

`role_thinking` in `capstan/models.yaml` sets Deslop to `low`. GPT-6 Luna,
GLM 5.3 Flash, and DeepSeek V4.1 Flash (1214) offer that option. Models without
thinking options still omit `thinkingOptionId`. Other roles use their
models' configured thinking levels.

**Why:** Small diffs can go straight to QA. A lower thinking setting keeps
the readability pass cheaper on tickets that need it.

## D-031 — Per-repo workspace hooks in node config

Accepted: 2026-12-08, by me.

Supersedes [D-029](#d-029--plain-worktrees-for-every-repo-node-setup-in-nodemd).

**Choice:** A node's `~/.config/capstan/workspaces.yaml` can give a repo a
workspace hook: a set-up command, a tear-down command, and the node's clone of
the repo, keyed by the repo's `host/owner/name`. For a listed repo,
`capstan-dispatch` runs the set-up command instead of making a plain worktree.
It passes the repo, feature, ticket, `wip/` branch, base branch, and the commit
on origin to start from, and the command prints the workspace's folder and the
Git checkout inside it as JSON. Capstan checks that the checkout is on the
branch at that commit, then opens a Paseo `directory` workspace on the folder.
`capstan-cleanup` makes its usual clean, dirty, and moved checks, then runs the
tear-down command, which removes what set-up made. The
[command reference](../../../capstan/README.md#workspace-hooks) has the
contract. Repos that aren't listed get a plain worktree under the host's
`checkout_root`, and workers run unattended under the harness's gates either
way.

Hooks run only on the node running Capstan. A listed repo's jobs stay on that
node whenever its OS suits them; a job that needs another OS goes to a host
that has it and gets a plain worktree there. Push access on the node is asked
in the hook's clone, so nothing is cloned under `checkout_root` for the repo.

Local files such as `.env` that are in the checkout right after set-up are
recorded as the hook's own. Under
[D-026](#d-026--cleanup-treats-ignored-files-as-build-output-except-secrets)
they would keep every workspace whose hook generates one; only local files
added later do.

**Why:** Capstan is meant to work for any repo, so one project's workspace
tooling doesn't belong in it, which is what D-013's adapter was. But some repos
only work inside that tooling, with ports, environment files, and local
services kept beside the source, and D-029 left each worker to build that
itself inside a bare worktree. A hook lets Capstan start those workers in the
right place while the commands, and everything they know about the project,
stay on the node.

**Tradeoff:** A hook is trusted code on the node: Capstan checks the branch and
commit it leaves and that the folder is gone afterward, not what else it does.
Removing the local branch is the tear-down command's job. Whatever this node
can do for a listed repo is pinned to it until hooks can run on other hosts.

Amended by: [D-038](#d-038--any-os-jobs-run-anywhere-without-linux-preference-or-hook-pinning)

## D-032 — Tickets are retired before the pull request

Accepted: _date not yet confirmed._

**Choice:** After final review passes, Hamster retires the tickets in the
last commit on the feature branch before the PR. Move open gaps into the
design's open questions, record decisions made during the build in the
decision log, delete `tickets/`, and fix links into it. If the feature's design
calls for removing the entire design directory, remove it and fix links into
it. Record the gaps and decisions in the lasting contract named by the
design, or in the PR body if it names none. Ticket statuses stay uncommitted
during the build. Save ticket results and check evidence in the local close-out
record. Summarize validation and gaps that matter to the reviewer in the PR body.

**Why:** The feature PR leaves the default branch free of finished build
tickets and gives reviewers a short account of what changed and what passed.

**Tradeoff:** Hamster saves the draft and detailed review evidence in local
state before deleting the tickets so it can resume close-out.

## D-033 — A design says who it trusts, and reviews hold to it

Accepted: 2026-12-09

**Choice:** Every design has a "Boundaries and trust" section: what the
feature leaves out, who writes its inputs, who it trusts, and who it has to
hold up against. Ticket QA and the Final Reviewer ask who would supply an
input before calling it a finding, and report a weakness against someone the
design trusts as a note. A requirement the design never set reaches a ticket
only after I accept it into the design or decision log.

**Why:** Keel's design never said who the execution user was to root. The
first final review assumed the strictest answer, ticket 015 wrote it in as an
outcome, and every later reviewer read that ticket and reviewed against it.
The same gap let QA spend three rounds hardening `keel-check` against hostile
fleet files that only I write.

**Tradeoff:** A reviewer will now pass something a stricter reading would
catch. If the section is wrong, the fix is to change the section, which takes
me and not a worker.

## D-034 — Plans reach the real thing before they widen

Accepted: 2026-12-09

**Choice:** When a feature's main path runs through something workers can't
reach, such as a cloud account, hardware, or an interactive login, the first
tickets build the thinnest path through it. Every ticket that builds on that
path carries a blocker naming my live trial of those tickets. Hamster asks for
the trial as soon as they merge and clears the blocker on my word. If I decide
to build without a trial, that is a recorded decision and the plan covers only
what the first real run needs.

**Why:** Keel put two providers, adoption, and ten roles on the branch in 31
hours, about 17,600 lines, before any of it had booted a machine. With nothing
real to run, checking turned into tests and reviewers turned to hypotheticals.
The review of the finished pull request still found a likely reboot bug on the
basic path.

**Tradeoff:** The build stops and waits for me partway through, which is the
cost Capstan exists to avoid. A trial also needs the accounts and hardware to
exist before the plan is done.

## D-035 — Final review fails only on broken promises, and runs twice

Accepted: 2026-12-09

**Choice:** The Final Reviewer fails a feature only for a broken acceptance
criterion or design promise, lost data, a leaked secret, or a path the design
describes that doesn't work. Everything else is a note. On a failure, Hamster
recommends fix, record, or drop for each finding, and the fix ticket carries
only what I chose to fix. A second review gets the first report and my
decisions, checks the fixes and what they touched, and is the last unless I
ask for another. If it fails too, shipping with the gaps recorded is one of
the choices.

**Why:** Keel went through five final reviews, and the four that failed came
inside one day. Each reviewer started cold with no bar and no memory of the
last, any finding failed the whole feature, and nits rode along in the fix
tickets. Review 3's top finding was widened by
review 2's fix, and review 4 found a regression from review 3's.

**Tradeoff:** The second review isn't cold, so it can miss what a fresh read
would find. A feature can ship with a known failure if I choose that.

## D-036 — Plans carry a size estimate and Hamster watches it

Accepted: 2026-12-09

**Choice:** The Architect puts an expected size on the plan: changed lines for
the whole feature, tests included. Hamster records
`git diff --shortstat origin/<default>...origin/feat/<feature>` after every
merge. When the branch passes twice the estimate, it lets running workers
finish, starts nothing new, and asks me whether to carry on, trim, or stop.
Hamster saves the final size against the estimate in the local close-out record.

**Why:** No role owned the total. Hamster is told not to read diffs, Deslop
can't cut scope, QA only adds, and the Architect leaves at handoff, so Keel
reached 22,000 lines without anyone being asked.

**Tradeoff:** Line counts are a crude measure and the estimate is a guess, so
a good feature will sometimes trip it. It costs one question when that happens.

Amended (2026-12-23): exclude design docs (the feature's design directory,
decisions, tickets, and any other design docs on the branch) from both the
plan's expected size and Hamster's `git diff --shortstat` check via
`':(exclude)...'` pathspecs. Design prose and ticket plans aren't code changes
and shouldn't inflate how big a PR looks.

## D-037 — A feature can stack on another feature's branch

Accepted: 2026-12-17

**Choice:** A feature has a base branch: origin's default branch, unless
`capstan-handoff --base <branch>` names another, such as an open
`feat/<parent>`. Handoff refuses a branch origin doesn't have and saves the
base as `base` in the feature's local state, `feature.yaml` beside its
ticket state. Until `feat/<feature>` exists, ticket workspaces, a workspace
hook's `--base`, the merge that creates the branch, and the Deslop skip count
start from the base. Hamster measures the size (D-036) and points the Final
Reviewer at `origin/<base>`, and opens the PR against it. Once the base's PR
merges, Hamster rebases the feature onto the default branch, never merging
it in, and retargets the PR, asking me before the force push.

**Why:** Some features need another one that's still in review, such as
`sigstore-platform` on `sigstore-rollout`. Started from the default branch,
the feature lacks the code it builds on. Measured from it, the parent's lines
count against the child's estimate and trip the size check at once.

**Tradeoff:** The base lives only in the state on the node that ran
handoff, like the rest of Hamster's records. A stacked feature costs one
history rewrite, and one question to me, when its parent merges.

## D-038 — Any-OS jobs run anywhere without Linux preference or hook pinning

Accepted: 2026-12-23, by me.

Amends: [D-011](#d-011--live-fleet-wide-slot-counting-with-a-scarce-os-reserve)
and [D-031](#d-031--per-repo-workspace-hooks-in-node-config)

**Choice:** `capstan-match` no longer prefers Linux over macOS when `job_os` is
`any`: among matching hosts, unreserved hosts win over reserved ones, then the
host with the most free usable slots wins, regardless of OS. A repo listed in
`~/.config/capstan/workspaces.yaml` is no longer pinned to `agent-node`: jobs
that land on `agent-node` use its workspace hook, and jobs that land on another
host get a plain worktree there. `reserve_for` remains supported as an optional
host tag holding back one slot, and `capstan-status` labels the column
`RESERVED SLOT` (`1 for <os>` or `-`) so it isn't misread as a single-OS host.

**Why:** Most projects use Nix and don't need OS-specific tooling for general
backend or library tickets; `os: macos` is for jobs that actually need macOS
tooling such as Xcode or macOS UI builds. Pinning hooked repos to `agent-node`
and preferring Linux left the Mac mini idle while `agent-node` stayed full, and
`agent-node` may stop taking worker builds altogether.

**Tradeoff:** Until hooks also run on remote hosts, a hooked repo's `os: any`
job that lands on another host gets a plain worktree without `agent-node`'s
local hook setup.

## D-039 — Subscribe to workers; keep only a slow safety heartbeat

Accepted: 2026-12-23, by me.

Amends: [D-014](#d-014--runtime-state-on-the-pm-node-a-heartbeat-only-while-busy)

**Choice:** Right after every `capstan-dispatch`, Hamster calls Paseo's durable
`subscribe_agent` (local or remote via `serverId`) and checks `targetStatus` to
catch a worker that finished before the subscription landed. Workers wake
Hamster directly when they settle, error, or need permission, carrying their
final message (up to 4,000 chars); Hamster only falls back to
`get_agent_activity` when truncated or needing fuller context. When all
matching heavy slots are full and zero of Hamster's own workers are running,
Hamster temporarily subscribes to the busy heavy agents on matching hosts from
`capstan-status --json` and unsubscribes once dispatched (falling back to the
heartbeat only if no busy heavy agent is observable). While busy, Hamster keeps
one 30-minute Paseo heartbeat solely for time-budget and stall checks, and
deletes it when idle. Before archiving an active worker, Hamster unsubscribes
first so Paseo doesn't send a `"was archived"` wakeup.

**Why:** Every 10-minute polling heartbeat ended with `waitingOn === 0`, which
flipped Hamster to **Ready** in the Paseo UI and fired notifications even when
nothing had changed, while burning tokens on no-op `capstan-status` turns.
Paseo 0.22+ `subscribe_agent` only notifies on terminal/blocking events (not
intermediate progress), keeps Hamster in Paseo's `waiting` bucket instead of
**Ready**, and suppresses `"Agent finished"` notifications whenever
`waitingOn > 0` — including across the 30-minute watchdog ticks. Dropping the
watchdog altogether was rejected because subscriptions don't fire while a
worker loops past its time budget; clearing attention after turns via a plugin
or helper was rejected because Paseo broadcasts notifications before post-turn
hooks run.

**Tradeoff:** Depends on Paseo 0.22+ durable cross-host `subscribe_agent` and
its `waiting` state bucket. While other workers stay subscribed (`waitingOn >
0`), mid-pipeline user interrupts need a question card (`needs_input`) to break
through `waiting` immediately; a plain-text ask stays masked under `waiting`
until all subscribed workers settle. Slot-wait still falls back to a heartbeat
if an offline or opaque host hides the busy heavy agents.

## D-040 — Hamster settles routine decisions within the plan

Accepted: 2026-12-27

Amends D-006, D-009, D-023 and D-035.

**Choice:** Hamster resolves engineering disagreements within the approved
design. It fixes broken requirements in active tickets, records worthwhile
out-of-scope improvements for later and drops nits. A passing ticket can
merge with advisory notes. After three Ticket QA failures Hamster may try
one targeted recovery with the same gates. Ambiguity, persistent failures,
substantial complexity, design changes and accepting known defects need me.

Hamster may add one small, behavior-preserving cleanup or polish ticket per
feature. Every other new ticket needs my approval, including a fix after
final review. On file plans Hamster pushes the added ticket alone before
dispatch so workers can read it. The original size limit still applies.

**Why:** Most routine choices have little downside. Asking about each one
holds up work, and turning every suggestion into a ticket grows the plan.

**Tradeoff:** I may see a choice I'd have made differently only at close-out.
Hamster includes a short digest with the PR draft, counting decisions it
settled and interruptions by reason so I can judge how well this works.

## D-041 — Risk-tiered review gates and pre-implementation design review

Proposed / implemented: 2026-12-31

Amends [D-010](#d-010--cross-os-qa-from-github-in-place-fixers-cold-final-review)
and [D-035](#d-035--final-review-fails-only-on-broken-promises-and-runs-twice).

**Choice:** Capstan classifies features into `low`, `medium`, and `high` review
risk tiers in `<state>/review.yaml` (via `capstan-review configure` /
`capstan-review escalate` or `capstan-handoff` risk flags). Ordinary `low`-risk
features keep the lightweight path (tickets -> Cross-OS QA -> generalist
`final-review`). High-risk areas (`auth`, `crypto`, `credentials`,
`sensitive_data`, `migration`, `compatibility`, `concurrency`) or explicit
escalation trigger a mandatory independent `design-review` before
implementation starts: `capstan-handoff` and `capstan-dispatch --role
implementer` mechanically refuse to proceed while `design-review` is missing,
blocked, or has unresolved blocking/high design findings.

**Why:** A retrospective on a large authentication feature showed that
ordinary ticket QA anchored too closely to ticket acceptance criteria without
challenging whether the specification itself captured the right invariants,
failure modes, compatibility rules, or concurrency guarantees.

**Tradeoff:** High-risk features pay for an extra pre-implementation review
pass and design-feedback round before ticket 001 starts. Low-risk features pay
nothing extra.

## D-042 — Independent adversarial review, specialist final reviews, and consolidation

Proposed / implemented: 2026-12-31

Amends [D-010](#d-010--cross-os-qa-from-github-in-place-fixers-cold-final-review),
[D-012](#d-012--model-pool-per-role), and
[D-022](#d-022--feature-checks-run-as-stand-in-tickets).

**Choice:** High-risk and large cross-component features replace the single
generalist `final-review` with:
- a fresh-context `adversarial-review` (`adversarial-reviewer`) unanchored to
  prior QA `PASS` verdicts, using isolated synthetic environments,
- independent specialist final reviewers (`review-backend`, `review-db`,
  `review-client`, `review-compat`, `review-concurrency` under role
  `specialist-reviewer`) selected from active risk areas and components, and
- a mandatory `review-consolidation` (`review-consolidator`) pass that
  `capstan-dispatch` refuses to launch until all required independent reviewers
  have recorded verdicts.

`review-compat` mechanically requires compatibility-matrix attestation
(including real previous-version producers/consumers or an explicit reason, and
explanation of unsupported combinations) whenever compatibility/migration areas
are active; `review-concurrency` mechanically requires deterministic
concurrency-matrix attestation whenever stateful concurrency/credential/auth
areas are active.

**Why:** One generalist reviewer cannot reliably audit ~20,000 lines across
backend, database, client SDK, deployment compatibility, and concurrency
boundaries in a single pass. Running specialists independently before
consolidation prevents groupthink while keeping disagreements resolved on
evidence.

**Tradeoff:** Higher model and wall-clock cost on high-risk features, mitigated
by running independent specialists in parallel as `light` workload jobs and
preserving unaffected specialists across targeted fixes.

## D-043 — Durable structured findings and mechanical feature release gates

Proposed / implemented: 2026-12-31

**Choice:** `capstan-review` keeps a durable finding ledger and evidence log in
`<state>/review.yaml`, separate from per-ticket `capstan-gate` /
`capstan-merge` state. Every finding records severity, impact, prerequisites,
`reproduced` vs `source-inspection` vs `missing-verification`, component, scope
relation (`in-scope`, `pre-existing`, `out-of-scope`), requirement stage
(`merge` vs `production-enablement`), disposition, owner, and verification
status. Code enforces:
- unresolved `blocking`/`high` findings fail approval,
- `missing-verification` blockers return `BLOCKED` (exit 2),
- `pre-existing` issues the feature depends on or amplifies cannot be dismissed
  as unaffected or deferred,
- `out-of-scope` findings require rationale and tracking reference (and
  in-scope blocking/high findings cannot be silently deferred without human
  authorization),
- `accept-risk` requires a non-agent human authorizer, rationale, mitigation,
  and re-evaluation condition,
- `fixed` blocking/high findings require verification commit and regression
  coverage (or explicit justification), and
- `capstan-review record` rejects `pass` when open blocking/high findings or
  contradictory report headers exist.

**Why:** Prompt instructions alone failed to stop reviewers from issuing `PASS`
while burying serious issues in notes or waving away amplified pre-existing
bugs.

**Tradeoff:** Hamster must record structured findings and verdicts via
`capstan-review` commands rather than keeping them only in free-form Markdown.

## D-044 — SHA-bound review freshness and base-branch consumer drift

Proposed / implemented: 2026-12-31

**Choice:** Every feature-level review/QA verdict recorded through
`capstan-review record` binds to exact `feature_sha`, `feature_tree`,
`base_branch` (accounting for stacked `feature.yaml["base"]`), `base_sha`,
and `merge_base_sha`. Before PR readiness (`--stage pr`) and before any
Capstan-controlled merge (`--stage merge`), `capstan-review check` inspects
live `origin/feat/<feature>` and `origin/<base>`, runs a working-tree-free
`git merge-tree --write-tree` integration check, detects fixes, rebases,
stacked base switches, overlapping base edits, dependency manifest changes, and
newly introduced base-branch consumers referencing feature-modified modules or
symbols, and invalidates affected checks and fix verifications while preserving
specialists whose declared component paths are demonstrably unaffected.

**Why:** Reviews routinely went stale after fix commits, rebases, and new
consumers landing on the base branch while a large feature was in flight.

**Tradeoff:** Heuristic symbol/module consumer detection can occasionally flag
a false positive when a base file mentions an unrelated identifier with the
same name; failing safe (requiring a targeted check) is preferable to missing a
real consumer. Existing active features without `review.yaml` are unaffected
until they opt in.
