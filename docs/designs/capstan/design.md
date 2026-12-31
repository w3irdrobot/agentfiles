# Capstan

Capstan is the harness I use to turn an agreed design into merged, reviewed work
across several machines. An Architect session writes the design and tickets with
me; a coordinator called Hamster then dispatches each ticket to a worker on a
suitable node, pushes it through implement, deslop, and QA, merges it onto one
feature branch, and runs cross-OS QA and a cold final review before bringing the
pull request to me.

Status: built, and merged to `main` on 2026-12-04 after its first feature
trial, `cli-polish`, ran end to end on `agent-node` with macOS QA on the Mac
mini. What hasn't been exercised yet is under [open questions](#open-questions).

## The problem

`design-workflow` and `program-pm` got multi-slice features built, but they
assume one machine and a PM that babysits every slice team. In practice:

- Heavy builds land wherever the PM happens to be, and `agent-node` already
  limits itself to two heavy builds total. A Mac mini and other workers sit idle.
- macOS failures show up late, on my machine, with no reproducer.
- The PM and slice managers spend tokens watching each other. The Architect that
  wrote the plan keeps tracking the PM after handoff.
- Model choice is ad hoc, and readability cleanup happens as a whole extra pass
  after reviewers have already passed the code.

## What using it looks like

1. I open an Architect session (`capstan-architect`) on `agent-node` and design
   the feature with it. It writes `docs/designs/<feature>/` with a ticket plan,
   wherever the target repo keeps its design docs. The session usually runs in
   the repo's checkout; from any other folder, the Architect and Hamster name
   the checkout with `--repo`.
2. When I approve the plan, the Architect runs `capstan-handoff <feature>`. That
   starts Hamster in the same Paseo workspace with nothing tying it to the
   Architect, so the Architect session is done and costs nothing more.
3. Hamster creates `feat/<feature>` off the base branch and starts every
   unblocked ticket in parallel. For each one, `capstan-match` picks a host with a
   free heavy slot and `capstan-dispatch` sets up a worktree there and starts the
   Implementer.
4. Each ticket runs Implementer, then a fresh Deslop agent, then Ticket QA on a
   different model family, all on the same node and worktree. The worker
   pushes `wip/<feature>/<ticket>`.
5. Hamster merges each accepted ticket with `capstan-merge`: one squashed commit
   per ticket onto `feat/<feature>`, pushed, `wip/` branch deleted.
6. When every ticket is merged, Linux and macOS QA runners pull `feat/<feature>`
   in parallel, and a cold Final Reviewer reads the whole branch.
7. Hamster pings me with the evidence and asks to open the PR. After the PR
   merges or closes, `capstan-cleanup <feature> --pr <number>` removes
   worktrees and archives agents.

I can step in at any point. Hamster settles routine engineering choices,
records worthwhile improvements for later and drops nits. It asks me about
scope changes, significant complexity, known defects, unresolved failures,
blockers and extra tickets beyond one optional cleanup ticket. Live trials,
the size limit, secrets, force-pushing a rebased stack, opening a PR and
deploying still need me. With the PR draft I get a short summary of the
decisions Hamster made and how often and why it interrupted me
([D-040](decisions.md#d-040--hamster-settles-routine-decisions-within-the-plan)).

## Goals and boundaries

Capstan should keep several nodes busy on one feature without me watching, and
produce a branch I'd be glad to review: one readable commit per ticket, already
tested on Linux and macOS, already reviewed by a model that had no part in it.

It is my personal harness, built on Paseo and Tailscale, living in `agentfiles`
next to the instructions and skills its agents load. It doesn't try to be a
general CI system or a scheduler for other people's fleets. Tests stay lean:
dependency resolution, host matching with the Mac reservation, cross-family model
selection, and merge conflict abort. Those tests run on plain data with the
system Python, so CI doesn't need Nix. Thin wrappers around `git`, `paseo`, and
third-party tools like gitleaks don't get their own tests.

## The approach

### Roles

```text
Me (laptop, phone)
 └─ agent-node: PM node and Linux worker
     ├─ Architect            designs with me, writes tickets, runs design-review (high risk), hands off
     └─ Hamster              coordinates one feature until its PR is ready
         ├─ Design Reviewer  independent pre-implementation review (high risk)
         ├─ per ticket, on the matched node and worktree:
         │   Implementer -> Deslop (fresh, cheap) -> Ticket QA (other family)
         ├─ Cross-OS QA      one per OS, pulls feat/<feature> from GitHub
         ├─ Fixer            spawned inside a failing QA runner's workspace
         ├─ Final Reviewer   low-risk cold generalist review
         └─ High-risk review (independent, then consolidated):
             Adversarial Reviewer + Specialist Reviewers -> Review Consolidator
```

Role briefs live in `capstan/roles/*.md` so a worker on any provider gets the
same instructions. The two long-lived roles are skills, `capstan-architect` and
`capstan-hamster`, so they show up in Paseo's composer like everything else here.

### Fleet

Hub and spoke over Tailscale. `agent-node` is the PM node and also a Linux
worker. My devices only ever talk to it. Other workers are registered on it as
Paseo hosts. The Mac mini was the first:

```bash
paseo host add <connection> --label mac-mini   # I run this; it may prompt for a password
capstan-host-add mac-mini                      # proposes tags, asks, then saves them
```

I connect a host myself so its credentials never pass through an agent. Then
`capstan-host-add` reads the host's available providers through Paseo, proposes
`os`, `arch`, `max_heavy`, `reserve_for`, and `checkout_root`, and saves them as
the host's metadata only after I confirm. `agent-node` can't carry Paseo
metadata, so its tags live in `~/.config/capstan/self.yaml`
([D-020](decisions.md#d-020--the-pm-nodes-own-tags-live-in-a-capstan-file)).

`capstan-match` asks Paseo for live hosts and agents and counts every active
agent tagged `workload=heavy` on each host, across all features and all Hamsters,
against that host's `max_heavy`. It picks the matching host with the most free
usable slots regardless of OS (with an optional `reserve_for` tag to hold one
slot back for a specific OS). Two Hamsters can
dispatch at once, so matching and launching happen under a file lock at
`~/.local/state/capstan/dispatch.lock` on the PM node.

### Tickets and the per-ticket pipeline

Tickets use `design-workflow`'s slice metadata (`id`, `status`, `depends_on`,
`blockers`) plus a few Capstan fields such as the OS a ticket needs and
`preserve_commits`; [`capstan/tickets.md`](../../../capstan/tickets.md) pins the
schema. `capstan-plan` validates a ticket directory and lists what's available,
using the existing rule: planned, no blockers, every dependency done. Tickets
stay on the feature branch through final review. In the last commit before
the PR, Hamster moves open gaps and build decisions into the design and
decision log, deletes the tickets, and fixes links. If the design calls for
deleting its whole directory, Hamster carries those gaps and decisions into
the named lasting contract or, if there is none, the PR body. Hamster keeps
ticket results in the local close-out record and summarizes validation and
relevant gaps in the PR body
([D-032](decisions.md#d-032--tickets-are-retired-before-the-pull-request)).

A plan is shaped to find out early whether the thing works. A design says who
the feature trusts and what it leaves out, and QA and the Final Reviewer treat
a weakness outside that as a note
([D-033](decisions.md#d-033--a-design-says-who-it-trusts-and-reviews-hold-to-it)).
When the main path runs through something workers can't reach, the first
tickets build the thinnest path through it and the rest wait on my live trial
of those ([D-034](decisions.md#d-034--plans-reach-the-real-thing-before-they-widen)).
The plan also carries an expected size, excluding design docs. Hamster measures
the branch against it after every merge (excluding design docs from the diff)
and asks me when it has doubled
([D-036](decisions.md#d-036--plans-carry-a-size-estimate-and-hamster-watches-it)).

A ticket stays on one node and one worktree from start to finish so the build
cache stays warm:

1. **Implementer** builds the ticket on `wip/<feature>/<ticket>`.
2. **Deslop**, a fresh agent on a cheap model, runs the `de-slop` skill over the
   diff and history. It's mandatory, every ticket.
3. **Ticket QA**, on a different model family from the Implementer, checks every
   acceptance criterion against a file, test, or command result. On round two
   and later the Implementer squashes as it fixes, QA judges
   readability alongside correctness, and a large fix round gets another Deslop.

The Implementer and QA agents normally stay alive across rounds and are
archived once the ticket merges. After three failed rounds Hamster can try
one targeted recovery, including replacing a worker, if the plan is clear.
A fourth failure comes to me. Every merge still needs a QA pass. Worktrees
stay until `capstan-cleanup`.

Workers run unattended inside their isolated worktrees. The gates that matter
(merge, pre-push guard, PR, deploy) are enforced by Capstan's scripts and by
Hamster, not by a worker's permission prompts.

### Branches and merging

There's one PR branch per feature, `feat/<feature>`, and Hamster is the only
thing that writes to it. Workers push `wip/<feature>/<ticket>`. Pushing both kinds
of branch is allowed on private and public repos without asking me; opening the PR
and deploying are not. The branch starts from origin's default branch unless
the feature stacks on another open branch, such as `feat/<parent>`; then the
PR targets that branch until it merges
([D-037](decisions.md#d-037--a-feature-can-stack-on-another-features-branch)).

`capstan-merge` runs on `agent-node` under a file lock. It refuses a ticket unless
Hamster's state shows `deslop_passed` and `qa_passed`, squashes the ticket to one
commit (or keeps its commits when the ticket sets `preserve_commits: true`), runs
the pre-push guard, pushes `feat/<feature>`, and deletes the remote `wip/` branch.
It prints one JSON object: `merged` with the new commit, or `conflict` after
`git merge --abort` has put the checkout back.

Secrets never get committed. If a ticket needs one, the worker stops and Hamster
brings it to me. Two things back that up. Every node gets a global gitignore
from agentfiles, so `.env` files, keys, and anything else that never belongs in
Git stay out of every repo without per-repo setup
([D-019](decisions.md#d-019--a-global-gitignore-from-agentfiles)). And the
pre-push guard runs gitleaks over the outgoing commits to catch a secret pasted
into a tracked file, which no ignore rule can see.

### Feature verification

Once every ticket is merged, Hamster runs feature checks calibrated to the
feature's risk tier (`review.yaml`, managed by `capstan-review`).

- **Low-risk features** keep the lightweight path: Linux and macOS QA runners
  pull `feat/<feature>` from GitHub in parallel, Fixers resolve OS-specific
  failures in place, and one cold generalist Final Reviewer (`final-review`)
  reads the branch on a model family that didn't dominate ticket work.
- **High-risk and large cross-component features** (authentication,
  authorization, cryptography, credentials, sensitive persistent data,
  migrations, cross-component compatibility, stateful concurrency, or explicit
  escalation) add mechanically enforced layers:
  1. **Independent Design Review** (`design-review`) before implementation
     starts. Unresolved blocking/high design findings block `capstan-handoff`
     and `capstan-dispatch --role implementer`.
  2. **Dedicated Adversarial Review** (`adversarial-review`) in a fresh
     context, unanchored to prior QA `PASS` verdicts, using isolated synthetic
     environments.
  3. **Independent Specialist Final Reviewers** (`review-backend`, `review-db`,
     `review-client`, `review-compat`, `review-concurrency`) selected from
     active risk areas and components, followed by a mandatory
     **Review Consolidator** (`review-consolidation`) that reconciles
     disagreements, validates findings, checks bidirectional compatibility and
     deterministic concurrency matrices, and identifies coverage gaps.
  4. **Structured finding ledger & strict release gates** (`capstan-review
     finding-add` / `finding-update` / `accept-risk` / `check`) separating
     `merge` requirements from `production-enablement` requirements, rejecting
     unconditional `pass` verdicts with open blocking/high findings, returning
     `BLOCKED` on missing critical verification, requiring impact assessments on
     pre-existing issues the feature depends on or amplifies, and requiring
     human-authorized risk acceptance.
  5. **SHA-bound review freshness & base-branch drift** (`capstan-review
     record` / `freshness` / `check`) binding every feature check to exact
     `feature_sha`, `base_branch`, `base_sha`, and `merge_base_sha`, detecting
     fixes, rebases, merge conflicts, and newly introduced base-branch
     consumers while avoiding unnecessary reruns of demonstrably unaffected
     specialists.

See [D-041 through D-044](decisions.md#d-041--risk-tiered-review-gates-and-pre-implementation-design-review)
and the [worked authentication example](worked-example-auth-review.md).

### Handoff

`capstan-handoff` starts Hamster in the Architect's Paseo workspace through
`capstan-paseo`, in the provider's unattended mode
([D-027](decisions.md#d-027--hamster-runs-unattended)). The helper's SDK client
isn't an agent, so Hamster starts with no parent: nothing notifies the
Architect, and there's nothing to detach. I talk to Hamster directly.

### State, reports, and the watchdog

Design and ticket docs stay where the target repo keeps them. Hamster's runtime
state, including per-ticket gate flags and saved worker reports, lives on the PM
node under `~/.local/state/capstan/<repo>/<feature>/`. Remote workers return a
structured Markdown report in their completion message, and Hamster saves it
there.

Hamster subscribes to every worker it dispatches with Paseo's
`subscribe_agent` (including across hosts via `serverId`), so Paseo wakes
Hamster as soon as a worker settles, errors, or needs permission and keeps
Hamster in Paseo's `waiting` state instead of `Ready` while workers run
([D-039](decisions.md#d-039--subscribe-to-workers-keep-only-a-slow-safety-heartbeat)).
When all matching heavy slots are full and zero of Hamster's own workers are
running, Hamster temporarily subscribes to the busy heavy agents on matching
hosts until a slot opens. While busy, Hamster keeps one slower Paseo heartbeat
(every 30 minutes) solely as a time-budget and stall watchdog, and deletes it
when idle.

### Models

`capstan/models.yaml` lists the pool for each role. At dispatch Capstan intersects
the pool with the target host's installed providers, enforces family diversity
(QA differs from the Implementer, the Final Reviewer avoids the dominant ticket
family), and leaves `thinkingOptionId` out for models that don't support it, such
as `maple/ergo`. `codex/gpt-6.2-astra` and `maple/kimi-k3-1-pro` are excluded
everywhere. The full pool is in [D-012](decisions.md#d-012--model-pool-per-role).

### Repositories and workspaces

A repo gets a plain Paseo worktree (`isolation="worktree"`) under the host's
`checkout_root` unless the node gives it a workspace hook
([D-031](decisions.md#d-031--per-repo-workspace-hooks-in-node-config)).

Some repos only work inside their own workspace tooling, which keeps ports,
environment files, and local services beside the source. For those, the node's
`~/.config/capstan/workspaces.yaml` names a set-up and a tear-down command for
the repo, and the node's clone they work from. `capstan-dispatch` runs the
set-up command instead of making a worktree, checks that the checkout it
reports is on the `wip/` branch at the commit Capstan asked for, and opens a
Paseo `directory` workspace on the folder it reports. The worker starts in
that folder and is told where the checkout is inside it. `capstan-cleanup`
runs the tear-down command once its usual checks pass. Capstan knows nothing
about what the commands do; they and their config live on the node. The
[command reference](../../../capstan/README.md#workspace-hooks) has the
contract, and
[`examples/capstan-workspace-hook.sh`](../../../examples/capstan-workspace-hook.sh)
is a starting point.

Hooks run only on the node running Capstan, which is `agent-node`. Jobs that
land here use the hook; jobs that land on another host get a plain worktree
there.

### Installing it

Capstan lives in `agentfiles`. `capstan-sync` extends `link.py` to also link
`~/.local/bin/capstan-*` scripts; the skills already get linked like any other. It also runs
`nix build .#capstan-tools --out-link ~/.local/state/capstan/tools`, which pins
Python, PyYAML, and gitleaks to the commit in `flake.lock` on every node without
touching the user's Nix profile. Every host needs Nix with flakes turned on;
`agent-node` and the Mac mini have it. `--pull` fast-forwards the checkout to
`origin/main` or a pinned `--rev <sha>` before linking, but only after confirming
the checkout is clean, and `--all-hosts` brings every other connected host to
the same commit through Paseo terminals, the way Capstan reaches any host. It
never pulls over local changes.

`design-workflow` and `program-pm` passed their retirement condition with
Capstan's first trial, `cli-polish`, but stay, marked as retiring soon, until
the long-running designs on `agent-node` that use them finish.

### Layout in this repo

```text
flake.nix, flake.lock  pinned Python (with PyYAML), Node, pnpm, and gitleaks
capstan/
  bin/capstan-*        executables linked into ~/.local/bin
  lib/                 shared Python modules (tickets, hosts, models, git)
  paseo/               capstan-paseo, the TypeScript helper that talks to Paseo
  models.yaml          model pool per role
  roles/*.md           Implementer, Deslop, QA, Fixer, Final Reviewer briefs
skills/capstan-architect/
skills/capstan-hamster/
tests/test_capstan_*.py
```

The scripts are Python 3, run with the interpreter from the agentfiles flake so
they can use PyYAML for `models.yaml` and ticket frontmatter
([D-018](decisions.md#d-018--an-agentfiles-flake-supplies-capstans-tools)).
`link.py` and `scripts/` keep using the system Python. Each `capstan/bin/capstan-*`
entry is a short shim that runs its module with the flake's Python, so editing
the checkout is still live.

Everything that talks to Paseo goes through one small TypeScript command,
`capstan-paseo`, built on Paseo's SDK (`@getpaseo/client`) with pnpm
([D-021](decisions.md#d-021--a-typescript-helper-talks-to-paseo-through-its-sdk)).
The SDK can reach a connected host through `agent-node`'s daemon by server ID;
the CLI can't, and Python has no client. The helper prints and accepts JSON, so
the Python scripts stay plain data in, decision out.

## Tradeoffs

- **One writer to `feat/<feature>`.** Merges serialize through Hamster on one
  node. That's slower than workers merging themselves, but there's one place that
  enforces the gates and handles conflicts.
- **A ticket never moves nodes.** Warm caches and a stable reproducer beat
  rebalancing, at the cost of a slow node holding its ticket to the end.
- **Auto-push without asking.** Branch pushes are cheap to undo and blocking on me
  for each one defeats the point. The cost is that the pre-push guard and the
  no-secrets rule are the only things between a worker and a public remote.
- **Lives in `agentfiles`.** Capstan ships with the skills and instructions its
  agents load, so one sync updates both. It makes `agentfiles` bigger and
  makes `link.py` responsible for more than links.

Every settled choice is in [the decision log](decisions.md).

## Open questions

- **A CLI route to connected hosts.** Asked upstream in
  [getpaseo/paseo#11976](https://github.com/getpaseo/paseo/discussions/11976).
  If Paseo adds it, `capstan-paseo` could shrink or go away. Nothing waits on it.
- **Tickets spread across hosts.** The trial's tickets all ran on `agent-node`:
  the Mac's token only reaches MaplePrivacyLabs
  ([D-025](decisions.md#d-025--push-access-is-asked-per-host-and-repo)), so it
  ran QA only. A feature in a repo two hosts can push to would exercise it.
- **A Fixer away from its QA runner.** When the QA host can't push, dispatch
  refuses a Fixer there, and there's no way to run that check's Fixer on
  another host. In the trial Hamster added a ticket instead.
- **Workspace hooks on other hosts.** A hook only runs on `agent-node`, so a
  repo that has one gets a plain worktree anywhere else. Running a host's own
  hook through Paseo would lift that. No repo has needed it yet.
- **Cleanup's last-moment race.** Cleanup checks a worktree just before
  removing it, but a commit made in between would be removed with it. Workers
  are archived first and Paseo keeps worktrees with changes, but Paseo has no
  conditional removal.

## Supporting documents

- [Decision log](decisions.md)
- [Worked authentication review example](worked-example-auth-review.md)
- [Ticket schema](../../../capstan/tickets.md). The build's own tickets are in
  Git history.
- Existing workflows Capstan replaces:
  [`design-workflow`](../../../skills/design-workflow/SKILL.md),
  [`program-pm`](../../../skills/program-pm/SKILL.md). The readability standard
  every Deslop and QA agent applies: [`de-slop`](../../../skills/de-slop/SKILL.md).
