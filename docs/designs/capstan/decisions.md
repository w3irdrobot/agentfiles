# Capstan decisions

Significant accepted choices for [Capstan](design.md). Proposals stay in the
design's open questions until accepted.

These were all agreed with Alex in the design conversation that was handed off to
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
also a Linux worker. Alex's devices talk only to it. Other workers register on it
with `paseo host add --meta ...`, via `capstan-host-add`.

**Why:** One place holds state, locks, and the merge checkout, and Alex has one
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

**Tradeoff:** Nothing reports Hamster's progress back to the Architect; Alex
follows Hamster directly. Depends on Paseo behavior that ticket 001 must verify.

## D-006 — Hamster runs unblocked tickets on its own

Accepted: by 2026-12-03

**Choice:** By default Hamster starts every available ticket in parallel without
asking. Alex can micro-manage at any time. Hamster interrupts Alex only for
blockers, a ticket failing its third QA round, anything needing a secret, and
outward-facing steps such as opening a PR or deploying.

**Why:** `program-pm` needs a go-ahead per slice. Approving the ticket plan
should be enough to start it, and Alex can still step in.

**Tradeoff:** Work starts without a per-ticket check-in, so a bad plan burns more
compute before anyone notices.

## D-007 — One feature branch, per-ticket wip branches, auto-push allowed

Accepted: by 2026-12-03

**Choice:** Each feature has one PR branch, `feat/<feature>`, off the base
branch. Workers build on `wip/<feature>/<ticket>`, run implement, deslop, and QA
on the same node, and push. Capstan may push `wip/<feature>/*` and
`feat/<feature>` on private and public repos without asking. Secrets are never
committed; if one is needed, work stops and Hamster brings it to Alex. A pre-push
guard blocks likely secrets (see D-018 and D-019 for how). Opening PRs and deploying
still need Alex.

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
handled in one place. One commit per ticket gives Alex a history that reads like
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

**Why:** macOS breakage used to surface on Alex's machine. Testing the pushed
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
`reserve_for`, and `checkout_root` with Alex, and registers it.

**Why:** Paseo already knows what's running, so a separate ledger would only
drift. The node's heavy-build limit is a convention, not a semaphore; this makes
it one across Hamsters.

**Tradeoff:** Agents not tagged `workload=heavy` don't count, and dispatch from
anywhere other than the PM node can't take the lock.

## D-012 — Model pool per role

Accepted: by 2026-12-03

**Choice:** `capstan/models.yaml` holds the pool below. Dispatch intersects it
with the host's installed providers, enforces cross-family diversity, and omits
`thinkingOptionId` where a model doesn't support it (for example `maple/ergo`).

| Role | Models |
| --- | --- |
| Architect | `claude/claude-fable-5-2`, `antigravity/gemini-4-neon`, or whatever strong model Alex opens |
| Hamster | `claude/claude-opus-5-5` (medium), `claude/claude-sonnet-5-5`, `codex/gpt-6.2-sol` |
| Implementer and Fixer | `claude/claude-opus-5-5`, `codex/gpt-6.2-sol`, `antigravity/gemini-4-neon`, `maple/ergo`, `maple/inkling-2-small`, `maple/glm-5-3` |
| Deslop | `claude/claude-sonnet-5-5`, `codex/gpt-6-luna`, `maple/ergo`, `maple/glm-5-3-flash`, `maple/deepseek-v4-1-flash`, `maple/inkling-2-small` |
| Ticket QA and Cross-OS QA | the Implementer pool plus `maple/glm-5-3-flash`, `maple/deepseek-v4-1-flash` |
| Final Reviewer | `claude/claude-fable-5-2`, `claude/claude-opus-5-5`, `codex/gpt-6.2-sol`, `antigravity/gemini-4-neon` |
| Security review and refusal fallback | `maple/ergo` first; `maple/deepseek-v4-1-flash-1017-uncensored` last, paired with a stronger reviewer |

`codex/gpt-6.2-astra` and `maple/kimi-k3-1-pro` are excluded from every role.

**Why:** Different families catch different mistakes, and cheap models are good
enough for a focused deslop pass.

**Tradeoff:** Hamster has no Gemini option for now; Alex chose `gpt-6.2-sol`
over checking `6.1-sol` pricing on 2026-12-03.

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

Accepted: 2026-12-04, proposed by the Capstan lead and confirmed by Alex.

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

Accepted: 2026-12-04, proposed by the Capstan lead and confirmed by Alex.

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
design docs, which Alex reviews with the PR.

## D-024 — Small fix rounds carry Deslop's pass

Accepted: 2026-12-04, by Alex.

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

**Considered:** A fresh Deslop every round, proposed first; Alex chose the
cheaper carry.

**Tradeoff:** Whether a round is small is Hamster's judgment, and a carried
round's lines get QA's readability check but not Deslop's.

## D-025 — Push access is asked per host and repo

Accepted: 2026-12-04, by Alex.

**Choice:** When `capstan-dispatch` first places a ticket, it asks the
chosen host whether its Git credentials can push to the repo, with a dry-run
push of an unused ref. A host that can't push doesn't get tickets. A
Cross-OS QA runner can still run there, since it never pushes. Its placement
records the answer, and dispatch then refuses a Fixer or Deslop on that check,
so Hamster brings an OS-specific failure there to Alex.

**Why:** The Mac mini's token is scoped to MaplePrivacyLabs by design, so it
can push Maple branches but not `w3irdrobot/agentfiles` ones. Asking Git
follows whatever each host's credentials actually allow; a host tag listing
owners would drift from the real token.

**Tradeoff:** One extra Paseo terminal per placement, and a cloned checkout on
the host before the check. A macOS-only failure in a repo the Mac can't push
to needs Alex instead of an in-place Fixer.

## D-026 — Cleanup treats ignored files as build output, except secrets

Accepted: 2026-12-04, by Alex.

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

## D-027 — Hamster runs unattended

Accepted: 2026-12-04, by Alex.

**Choice:** `capstan-handoff` starts Hamster in the model pool's unattended
mode for its provider, as dispatch does for workers.

**Why:** Hamster runs `capstan-dispatch`, `capstan-gate`, `capstan-merge`, and
Git commands all day. Approving each would put Alex back to babysitting.

**Tradeoff:** Capstan's scripts and the skill's rules are Hamster's only
gates. Opening a PR and deploying still go to Alex by the skill, not by a
permission prompt.

## D-028 — Tickets are deleted once their feature merges

Accepted: 2026-12-04, by Alex.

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

Accepted: 2026-12-04, by Alex.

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
GLM 5.3 Flash, and DeepSeek V4.1 Flash offer that option. Ergo has no thinking
options, so its launch omits `thinkingOptionId`. Other roles use their
models' configured thinking levels.

**Why:** Small diffs can go straight to QA. A lower thinking setting keeps
the readability pass cheaper on tickets that need it.

## D-031 — Per-repo workspace hooks in node config

Accepted: 2026-12-08, by Alex.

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

## D-032 — Tickets are retired before the pull request

Accepted: _Alex to confirm the date._

**Choice:** After final review passes, Hamster retires the tickets in the
last commit on the feature branch before the PR. Move open gaps into the
design's open questions, record decisions made during the build in the
decision log, delete `tickets/`, and fix links into it. If the feature's design
calls for removing the entire design directory, remove it and fix links into
it. Record the gaps and decisions in the lasting contract named by the
design, or in the PR body if it names none. Ticket statuses stay uncommitted
during the build. Put ticket Results and check evidence in the PR body.

**Why:** The feature PR leaves the default branch free of finished build
tickets and carries the evidence for Alex's review in one place.

**Tradeoff:** Readers use the PR and feature branch history for the build
record. Hamster saves the draft and review evidence in local state before
deleting the tickets so it can resume close-out.

## D-033 — Secret approvals are value hashes scoped to one feature

Accepted: 2026-12-08, by Alex.

**Choice:** A known false positive from `capstan-guard` can be approved for one
feature in one repo. An approval is the SHA-256 of the exact flagged value
(gitleaks' `Secret`), kept with its rule, file, ticket, note, and time in one
`approvals.yaml` per feature in the feature's state directory,
`~/.local/state/capstan/<host>/<owner>/<repo>/<feature>/`. `capstan-guard`
finds the feature from its `wip/<feature>/<ticket>` or `feat/<feature>`
branch, or `--feature`, and lets approved findings through, listing them.
`capstan-merge`'s guard honors the same approvals. Unapproved findings still
block. [Secret approvals](secret-approvals.md) has the flow.

**Why:** The repo's own allowlists stay off, so a worker still can't allow
its own secret, but a test vector no longer needs a change to Capstan's global
config. The state directory scopes an approval to one repo and feature without
Capstan knowing any repo's layout. A value hash survives rebases and squashes,
unlike gitleaks fingerprints, which include the commit, and can't match any
other value. One file per feature, not per ticket, so a fixture approved once
still passes in later tickets, Fixers, and the squash merge.

**Considered:** Global path allowlists, which need Capstan to know repo
layouts and can hide a real secret in another repo with the same path, and
per-ticket approvals.

**Tradeoff:** An approved value passes anywhere in the feature, in any file.

## D-034 — The global gitleaks config holds only public constants

Accepted: 2026-12-08, by Alex.

**Choice:** `capstan/gitleaks.toml` keeps gitleaks' defaults plus exact-value
allowlists for public constants that can't be a secret in any repo, such as
`X25519MLKEM768`. It never gets paths. Every other false positive is a
feature approval (D-033).

**Why:** A public algorithm name turns up in every Maple handshake feature;
approving it per feature would be busywork with no safety gain.

**Tradeoff:** Deciding what counts as a public constant is a judgment call
made in a reviewed change to agentfiles.

## D-035 — capstan-approve rescans on the ticket's host

Accepted: 2026-12-08, by Alex.

**Choice:** `capstan-approve <feature> <ticket>` runs `capstan-guard --hashes`
in the ticket's placed checkout through `capstan-paseo run`, over the ticket's
commits not on origin's feature base. The scan prints rule, file, line,
commit, and hash, never the value. Without `--hash` the command lists those
findings. With `--hash <prefix>` and `--note`, it records only hashes that
scan returned, each prefix at least 12 hex digits and matching exactly one.

**Why:** The flagged commit usually exists only on the worker's host because
the guard stopped the push. Taking the hash from the worker's report would let
the worker choose what gets approved.

**Considered:** Recording the hash from the worker's report.

**Tradeoff:** One Paseo terminal per listing and per recording, and the host
needs a synced Capstan.

## D-036 — Approvals are pushed to placement hosts

Accepted: 2026-12-08, by Alex.

**Choice:** `capstan-approve` writes the canonical file on `agent-node`, then
copies it to every other host with a placement for the feature. A host it
can't reach is reported, and `capstan-approve <feature> --sync` retries.
`capstan-dispatch` copies the feature's approvals to the placed host on every
dispatch. `capstan-cleanup` deletes the file on `agent-node` and every
placement host, and reports a host it can't reach as kept.

**Why:** A worker's guard runs on its own host before it pushes, so the
approval has to be there without waiting for another dispatch.

**Considered:** Copying only at the next dispatch, and leaving remote copies
after cleanup.

**Tradeoff:** Copies of the file live on several hosts for the feature's
lifetime.

## D-037 — Approvals trust the same boundary as gate flags

Accepted: 2026-12-08, by Alex.

**Choice:** Only Hamster records approvals, with `capstan-approve`, after
Alex approves the specific hashes. Workers have no command for it and their
brief forbids touching state. Workers run as the same Unix user as the state
directory, so this is a convention, like the gate flags `capstan-merge`
checks. `capstan-merge`'s guard, reading `agent-node`'s file, is the enforced
check.

**Why:** A worker's guard is already a convention, since a worker could skip
it. Protecting the file from the worker would take a separate user or a key
store on every host, which is out of proportion for this feature.

**Considered:** Signing approvals with a key workers can't read.

**Tradeoff:** A misbehaving worker could approve its own value on its host and
push a `wip/` branch with it. The merge onto `feat/<feature>` would still need
an approval in `agent-node`'s canonical file, unless that worker runs on
`agent-node` itself.

## D-038 — Hamster triages guard blocks before asking Alex

Accepted: 2026-12-08, by Alex.

**Choice:** When a worker reports a guard block, Hamster asks it what the
value is and where it comes from, never the value itself. Live or needed
credentials are never approved: the worker drops them from its unpushed
history or reports `needs-secret`. Fixtures, test vectors, and public
constants go to Alex as one question per guard run, with each finding's file
and line, rule, hash prefix, host and worktree path, the worker's
explanation, and Hamster's recommendation. Alex inspects the value on the host
himself when he needs to. Hamster records only the hashes Alex names.

**Why:** Alex shouldn't be asked about secrets that obviously have to go, and
a value that might be real shouldn't pass through Hamster's context or its
provider.

**Considered:** Bringing every block to Alex, and showing a masked preview of
the value.

**Tradeoff:** Alex sometimes has to open a terminal on the host to judge a
value.

## D-039 — capstan-approve reads the host scan as marked base64

Accepted: 2026-12-08, by Hamster during the build; _Alex to confirm._

**Choice:** The script `capstan-approve` runs on the ticket's host prints a
marker line, then `capstan-guard --hashes`' JSON encoded as base64.
`approvals.read_scan` takes everything after the last marker, joins the
wrapped lines, decodes it, and refuses any finding without a full `sha256:`
hash.

**Why:** Paseo terminals wrap output at 80 columns, so the findings JSON
can't be read back as one last line, which is how D-035's plan first read it.
Base64 survives the wrapping, and the marker separates it from shell noise.

**Considered:** Reading the last line of output, and widening the terminal.

**Tradeoff:** The scan output isn't readable in the terminal's scrollback
without decoding it.
