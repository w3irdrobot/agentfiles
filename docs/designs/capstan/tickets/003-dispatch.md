---
id: "003"
status: ready for review
depends_on: ["001", "002"]
blockers: []
---

# 003 — `capstan-dispatch` with the workspace adapter hook

## Outcome

Hamster can run `capstan-dispatch <feature> <ticket> --role <role>` and get a
worker running on the matched host, in an isolated workspace on
`wip/<feature>/<ticket>`, with the right model and role brief, labeled so
`capstan-match` counts it.

## Scope

- Under `~/.local/state/capstan/dispatch.lock`: match a host (001), pick a model
  (002), set up the workspace, launch the agent with `workload` and feature/ticket
  labels, release the lock.
- Workspace setup through an adapter hook. Default: a plain Paseo worktree
  (`isolation="worktree"`) under the host's `checkout_root`. First adapter: Maple
  MDE. How a repo selects its adapter is part of this ticket.
- Reuse: dispatching a later role for the same ticket (Deslop, QA, a fix round)
  goes to the same host and workspace rather than matching again.
- Record the dispatch (host, workspace, agent ID, model) in
  `~/.local/state/capstan/<repo>/<feature>/`.
- Fixer dispatch into an existing QA runner's workspace by ID.

Not in scope: the role briefs' content (005; use a minimal prompt that points at
the ticket file until then) and merging (004).

## Dependencies and decisions

Depends on 001 for host matching and 002 for the schema and model picking.
Implements [D-009](../decisions.md#d-009--same-node-and-worktree-for-a-tickets-whole-pipeline),
[D-011](../decisions.md#d-011--live-fleet-wide-slot-counting-with-a-scarce-os-reserve)'s
lock, and [D-013](../decisions.md#d-013--repo-workspace-setup-when-present-plain-worktrees-otherwise).

How the MDE adapter creates and identifies a workspace hasn't been looked at yet;
read the MDE docs and nearby code before designing the hook, and bring Alex the
interface if it isn't obvious.

## Implementation plan

Paths are proposed.

1. `capstan/lib/dispatch.py`: lock, match, pick, set up, record; launching
   and workspace creation on a host go through `capstan-paseo` (001).
2. `capstan/lib/workspaces.py`: the adapter interface, the plain-worktree
   default, and the MDE adapter.
3. `capstan/bin/capstan-dispatch`.
4. Dispatch one trivial ticket to `agent-node` and one to a second host if one is
   registered.

## Acceptance criteria

- [ ] A dispatched Implementer runs on the matched host in an isolated worktree
      on `wip/<feature>/<ticket>` and shows as heavy in `capstan-status`.
- [ ] Deslop and QA for the same ticket land in the same workspace.
- [ ] Two dispatches started at the same moment can't both take a host's last
      slot.
- [ ] A repo with the MDE adapter gets an MDE workspace; one without gets a plain
      worktree.
- [ ] Formatter and linter clean, a fresh reviewer finds it maintainable, one
      concern per commit.

## Validation plan

- No new unit tests unless dispatch grows logic beyond calling 001 and 002;
  those are already tested.
- Manual: real dispatches on `agent-node`, the concurrent-dispatch check with two
  shells, and one MDE dispatch against a Maple repo.

## Results

### Build, 2026-12-04

Alex agreed to running MDE setup on a host through a Paseo terminal and to
creating the wip branch before MDE adds the worktree.

Choices settled while building:

- `capstan-dispatch <feature> <ticket> --role R --tickets DIR [--repo PATH]
  [--avoid-family F] [--workspace ID [--host LABEL]]`. The first dispatch for a
  ticket matches a host, sets up its workspace, and records the placement in
  the ticket's state file next to 004's gate flags; later roles reuse it
  (D-009). `--workspace` puts a Fixer in an existing workspace, such as a QA
  runner's, without changing the ticket's placement. The dispatch lock is held
  through the launch, so the new agent counts before the next match.
- Paseo has no "run this on that host" call and doesn't fetch before
  branching, so `capstan-paseo run` drives a terminal in a hidden workspace on
  the target folder, then archives it. The plain adapter uses it to clone the
  repo under the host's `checkout_root` with `gh repo clone` when missing and
  to fetch, then makes a Paseo worktree on `wip/<feature>/<ticket>` from
  origin's `feat/<feature>`, or the default branch for the first ticket.
- A repo picks its adapter in the node's `~/.config/capstan/workspaces.yaml`,
  keyed by host/owner/name. The MDE entry names MDE's build, its three folders,
  its own clone, the registry ID, the repo's folder in a workspace, and the
  longest workspace name (9 under `~/projects/Maple/mde-workspaces`, for macOS
  socket paths). MDE workspaces are named from the feature's first letters plus
  the ticket ID, e.g. `capsta001`. The adapter creates the workspace, creates
  the local wip branch from origin's base, runs `add`, checks the worktree's
  `HEAD`, and opens a Paseo workspace on the MDE workspace folder so workers
  get MDE's `AGENTS.md`. An existing local wip branch is refused. A repo with
  an adapter is only placed on this node until other nodes get the config.
- The model comes from 002 on the placed host. Ticket QA avoids the
  Implementer's family from the state file. Implementer, Fixer, and QA roles
  take the ticket's `workload`; others are light. `models.yaml` gains each
  provider's unattended setting: Claude `bypassPermissions`, Codex and
  Antigravity `full-access`, Maple `auto_accept`.
- The prompt is a placeholder until 005: role, ticket path relative to the
  repo, branch, and a request for a short report.

Checks run:

- On `agent-node`, against a scratch repo whose origin was a local bare repo
  standing in for GitHub: with `max_heavy` dropped to 1, two Linux-only
  dispatches started together; one launched and the other was refused with
  `agent-node: full (1/1 heavy)`. Each took about 26 seconds.
- The launched Implementer (Opus) showed as heavy in `capstan-status`, worked
  in its worktree on `wip/capstan-trial/002`, and pushed. Deslop and Ticket QA
  landed in the same workspace; QA drew `glm-5-3-flash`, not Anthropic.
  `capstan-merge` then landed the ticket as one commit on
  `feat/capstan-trial` and deleted the wip branch.
- MDE, setup only with no worker: `capsta001` was created with its `maple`
  worktree on the new wip branch at `origin/master`, recorded in its
  `workspace.toml`, committing as Alex's Maple identity. Destroyed afterward.
- `capstan-paseo run` on the Mac returned output and exit codes; that's how
  the Mac's missing Git push credentials turned up.
- 78 tests under `umask 022`; ruff, `tsc`, ShellCheck clean.

Problems found and fixed along the way: an early MDE check used an older MDE
install under `~/projects/mde` whose build refused the HTTPS origin; it also
created the branch before a name check failed. Alex OK'd destroying what it
left. `run` first left visible workspaces on each folder it ran in; those were
archived and it now uses hidden ones. The adapters no longer prune refs when
fetching.

Not yet checked:

- A dispatch to the Mac. Its Git push credentials are being fixed.
- A worker in an MDE workspace; its push would go to MaplePrivacyLabs, so the
  check stopped at setup.
- Remote MDE; it's refused for now.
- The trial QA marked the ticket `done` and pushed that, which the role briefs
  in 005 need to rule out.
- MDE's `destroy` keeps a wip branch Capstan created, so `capstan-cleanup`
  must delete it.

### Review round 1, 2026-12-04

A fresh Codex `gpt-6.2-sol` reviewer failed it with ten findings, all fixed:

- Both adapters refuse an existing local wip branch before doing anything,
  since Paseo would branch from it under another name. They resolve the base
  by its full `refs/remotes/origin/...` ref, and afterward check that the
  worktree is on the wip branch at that commit. A plain worktree that fails
  the check is archived.
- A heavy role on an already-placed ticket, or a Fixer in another workspace,
  checks the host's free slots first and is refused when it has none; the
  ticket stays put and Hamster retries.
- `--workspace` is only for a Fixer, whose prompt then says "its current
  branch" instead of claiming the wip branch.
- Ticket QA is refused when no Implementer is recorded, so the family rule
  can't silently not apply.
- The state file is replaced in one step, and each agent record names its host
  and workspace.
- Feature names and ticket IDs must be letters, digits, `-`, and `_`, in
  dispatch and merge, and script messages go through `printf '%s'`.
- Every `capstan-paseo` call times out after 15 minutes, so a stalled daemon
  can't hold the dispatch lock for good. A timeout can leave the hidden `run`
  workspace behind.
- The role is checked before anything is set up, and model-pool errors print
  as errors instead of tracebacks.

Checks run: 79 tests under `umask 022`; ruff and `tsc` clean. Live setup with no
worker: a plain worktree started at the real `origin/feat/f` with a local tag
named `origin/feat/f` pointing elsewhere, and a second setup for the same
ticket was refused; MDE setup passed its new branch and commit check. Both were
removed afterward.

### Review round 2, 2026-12-04

Failed with six findings, all fixed:

- The worktree check returned only its last test's status, so a different
  branch at the right commit passed; it now stops on the first failure.
- A reused placement checks that its worktree is still on the wip branch
  before another role launches into it. Placements record the Git worktree,
  which for MDE is the repo folder inside the workspace.
- The check runs from the folder above the worktree, so the hidden `run`
  workspace is never the worktree itself and archiving it can't run teardown.
- The base comes from asking origin (`ls-remote`) and is fetched by name, so a
  single-branch clone or stale fetch can't hide `feat/<feature>`.
- Git calls time out after 10 minutes and never wait on a credential prompt.
- A replacement Implementer avoids the family of any QA already on the ticket.

Checks run: 80 tests; ruff and `tsc` clean. Live, setup only: a single-branch
PM clone found `feat/f` on origin, the worktree started there, and the branch
check refused it once moved to another branch at the same commit and once
detached. MDE setup and its reuse check passed. All removed afterward.

### Review round 3, 2026-12-04

Failed with two findings, fixed by me after the three-round cap and not
re-reviewed. Asking origin for the feature branch fell back to the default
branch on any failure; only Git's "no such ref" exit (2) does now, and other
failures stop dispatch. MDE's setup read the base commit inside `$(...)`, where
`set -e` doesn't apply, so a failed fetch could fall through to a stale cached
ref; the fetch now gates the lookup with `&&`. Checked by hand against an
unreachable origin with a cached `origin/main`: `feature_base` refused, and the
`commit=$(...)` line stopped its script with exit 128. 80 tests; ruff clean.
Reviewer archived.

Still not checked: a dispatch to the Mac, a worker inside an MDE workspace, and
remote MDE, as listed above.
