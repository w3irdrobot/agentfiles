# Capstan commands

Each `capstan-*` command gets one line, in the order a feature uses them.
See the [Capstan design](../docs/designs/capstan/design.md) for how they fit
together.

## Setup

- `capstan-sync` — update this node for Capstan: build the pinned tools and
  relink what this checkout provides; `--pull` fast-forwards the checkout first.
- `capstan-host-add` — tag a host for Capstan; prompt for its tags and save
  them once you confirm.

## Planning

- `capstan-plan` — validate a ticket plan and list the tickets available to start.
- `capstan-handoff` — start Hamster in this Paseo workspace, untracked by the
  caller; `--repo` names the target checkout when the session isn't in it.

## Running

- `capstan-status` — show hosts, heavy slots, and Capstan agents.
- `capstan-match` — pick a host for one heavy job.
- `capstan-model` — pick a model for a Capstan role on a host.
- `capstan-dispatch` — start a worker for a ticket on its host and in its
  workspace: a plain worktree, or what the repo's [workspace hook](#workspace-hooks) makes.
- `capstan-gate` — record the commit a Deslop or QA pass approved, for `capstan-merge`.
- `capstan-guard` — refuse a push if gitleaks finds a value without an approval
  for the current feature. Use `--feature` to choose the feature or `--hashes`
  to list all findings as JSON with full value hashes.
- `capstan-approve` — list a ticket's guard findings as scanned on its host, or
  record the hashes Alex approved with `--hash` and `--note` and copy the
  feature's approvals to its hosts; `--sync` retries the copy.
- `capstan-merge` — land a passed ticket on its feature branch.

## Finishing

- `capstan-cleanup` — tear down a feature after its PR merges, and delete its
  approvals on this node and its placement hosts; keep and report anything
  unsafe.

## Helper

- `capstan-paseo` — Capstan's only Paseo client; it handles Paseo calls and
  prints JSON.

`capstan-sync` is `link.py` under another name; the rest are shims in
`capstan/bin/` linked into `~/.local/bin`.

## Workspace hooks

A repo that only works inside its own workspace tooling can have a hook on the
node running Capstan. List it in `~/.config/capstan/workspaces.yaml` by
`host/owner/name`, with its clone on this node and the two commands that make
and remove its workspaces:

```yaml
example.com/example-org/example-repo:
  clone: /srv/work/repos/example.com/example-org/example-repo
  set_up: ~/.config/capstan/hooks/example-repo set-up
  tear_down: ~/.config/capstan/hooks/example-repo tear-down
```

`clone` is this node's clone of the repo that the hook's checkouts push from,
normally the one it makes worktrees in. Capstan asks there whether the node
can push, and never clones the repo under `checkout_root` for a hook.

Each command line is split the way a shell would and run without one, with a
leading `~` expanded. Capstan adds the job as `--name value` pairs and may add
more pairs later, so a command should ignore names it doesn't know.
[`examples/capstan-workspace-hook.sh`](../examples/capstan-workspace-hook.sh)
is a small hook to start from.

`capstan-dispatch` runs `set_up` on a ticket's first dispatch with:

| Flag | Value |
| --- | --- |
| `--repo` | the repo's `host/owner/name` |
| `--feature`, `--ticket` | the feature name and the ticket or check ID |
| `--branch` | `wip/<feature>/<ticket>`, which the command creates locally |
| `--base` | the branch on origin it starts from |
| `--commit` | the commit on origin's `--base` that the branch must start at |
| `--title` | a short name for the workspace |

The command makes the workspace and prints one JSON object on stdout, and
nothing else there:

```json
{"directory": "/srv/work/workspaces/f-001", "checkout": "/srv/work/workspaces/f-001/repo"}
```

`directory` is the folder the worker starts in, and `checkout` is the Git
worktree in it with `--branch` checked out at `--commit`; both are absolute.
Capstan checks the branch and commit itself. If they're off, it stops the
dispatch and leaves the workspace for you to look at. A command that can't
finish should remove what it made, exit non-zero, and say why on stderr. It
gets 15 minutes.

`capstan-cleanup` runs `tear_down` once the checkout passes the checks a plain
worktree gets: nothing uncommitted, no local files added since set-up, and
still on the branch at the expected commit. It passes `--repo`, `--feature`,
`--ticket`, `--branch`, the `--directory` and `--checkout` that set-up
reported, and `--commit`, the commit the branch is at. The command removes the
folder, the worktree, and the local branch if it's still at `--commit`. It
exits non-zero to keep the workspace, and must succeed when an earlier run
already removed everything.

A hook only runs on this node. A listed repo's jobs stay here whenever this
node's OS suits them; a job that needs another OS gets a plain worktree on a
host that has it.
