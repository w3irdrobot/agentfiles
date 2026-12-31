# Capstan commands

Each `capstan-*` command gets one line, in the order a feature uses them.
See the [Capstan design](../docs/designs/capstan/design.md) for how they fit
together.

## Setup

- `capstan-sync` — update this node for Capstan: build the pinned tools,
  relink what this checkout provides, and remove stale skill and command links
  into it; `--pull` fast-forwards the checkout first.
- `capstan-host-add` — tag a host for Capstan; prompt for its tags and save
  them once you confirm. Pass `--self` to tag this node without naming its
  Paseo label, and `--yes` to accept the proposed tags without prompting.

## Planning

- `capstan-plan` — validate a ticket plan and list the tickets available to start.
- `capstan-ticket` — read tickets, docs, and statuses, and write them in the
  repository's configured ticket backend (see [Ticket backends](#ticket-backends)).
  Ticket IDs are letters, digits, and dashes, such as `001` or `ENG-142`
  ([Capstan tickets](tickets.md)).
- `capstan-handoff` — start Hamster in this Paseo workspace, untracked by the
  caller; `--repo` names the target checkout when the session isn't in it.
  `--base <branch>` stacks the feature on a branch on origin, such as another
  feature's open `feat/<feature>`: tickets start there and the PR targets it.
  Handoff saves it in Hamster's state as `base` in
  `~/.local/state/capstan/<host>/<owner>/<repo>/<feature>/feature.yaml` and
  refuses a branch origin doesn't have. Without it, the feature branches from
  and merges into origin's default branch. Optional `--risk`, `--risk-area`,
  `--component`, `--expected-lines`, `--specialist`, and `--os` configure
  risk-tiered review gates in `review.yaml`; high-risk features require a
  passing `design-review` before handoff (or `--design-review-in-hamster`, in
  which case `capstan-dispatch` blocks `implementer` tickets until
  `design-review` passes).

## Running

- `capstan-status` — show hosts, heavy slots, and Capstan agents.
- `capstan-match` — pick a host for one heavy job.
- `capstan-model` — pick a model for a Capstan role on a host.
- `capstan-dispatch` — start a worker for a ticket or feature check on its host
  and in its workspace: a plain worktree, or what the repo's
  [workspace hook](#workspace-hooks) makes. Mechanically blocks `implementer`
  tickets while a required `design-review` is incomplete or failing, and blocks
  `review-consolidation` until required independent reviewers finish.
- `capstan-gate` — record the commit a Deslop or Ticket QA pass approved, for
  ticket-level `capstan-merge`.
- `capstan-merge` — land a passed ticket on its feature branch (and log the
  merge event in `review.yaml` when review tracking is active).
- `capstan-review` — manage risk-tiered feature review policies, structured
  findings, SHA-bound evidence, freshness/base-branch drift checks, and
  feature-level release gates (`configure`, `escalate`, `finding-add`,
  `finding-update`, `accept-risk`, `findings`, `record`, `freshness`, `check`,
  `status`). See [Risk-tiered reviews and gates](#risk-tiered-reviews-and-gates)
  and the [worked authentication example](../docs/designs/capstan/worked-example-auth-review.md).

## Finishing

- `capstan-cleanup` — tear down a feature after its PR merges or closes; keep
  and report anything unsafe. `--pr <number>` names the feature's merged or
  closed PR; `--abandon` tears down a feature dropped before it had a PR,
  keeping any worktree with work that isn't on origin. One of the two is
  required.

## Helper

- `capstan-paseo` — Capstan's only Paseo client; it handles Paseo calls and
  prints JSON.

`capstan-sync` is `link.py` under another name; the rest are shims in
`capstan/bin/` linked into `~/.local/bin`.

## Ticket backends

Capstan reads a repository's tickets, design, and decisions from the backend
named in `~/.config/capstan/backends.yaml`. With no entry for the repository,
it uses `repo-files` — the in-repo `docs/designs/<feature>/` layout. An entry
routes the repo elsewhere:

```yaml
repos:
  github.com/w3irdrobot/*:        # exact keys win; the longest glob otherwise
    backend: anytype
    space: Personal
  github.com/maple-org/some-repo:
    backend: anytype
    space: Maple
    project: some-slug            # optional; select an existing project by name
```

Routing matches host, owner, and repository case-insensitively. Without
`project`, Capstan finds the project by its `repo_key` property, and
`capstan-ticket init-project` creates one named after the repository's last
path segment. `project:` looks the project up by name instead, and names a
new project when `init-project` creates it.

`--tickets` / `--docs` / a positional directory force `repo-files` regardless of
the config. The `anytype` backend keeps features, decisions, and tickets as
objects in an [Anytype](https://anytype.io) Space, over the local HTTP API v2
(v1 refuses Space-scoped keys, so Capstan uses v2). It needs the official
`anytype-cli` (v0.5.4 verified) running on the node — `anytype service` serves
it on `127.0.0.1:31012` — and a node-local `~/.config/capstan/anytype.yaml`
(mode 600; Capstan reads it, `anytype-cli` does not):

```yaml
url: http://127.0.0.1:31012
api_version: "2025-11-08"
spaces:
  Personal:
    api_key: "..."
  Maple:
    api_key: "..."
```

Each worker node runs its own `anytype-cli` bot account, invited only to the
Spaces that node serves, so a Maple worker never sees `Personal`. Join a Space
with an invite link — `anytype space join <invite-link>`, where the link looks
like `anytype://invite/?cid=<cid>&key=<key>` (see `anytype space join --help`) —
then create the node's key per Space:

```sh
anytype auth apikey create my-node --space "Maple" --read-only
```

A dedicated worker node gets `--read-only`; a shared PM and worker node (such
as one running Hamster) needs `--read-write`. A worker host's Paseo daemon must
have `~/.local/bin` on its `PATH` so `paseo run` finds `capstan-ticket`;
without it, the dispatch pre-flight fails closed.

A Space is bootstrapped once with `capstan-ticket init-space --space Maple`,
which idempotently creates the four Capstan types (`capstan_project`,
`capstan_feature`, `capstan_decisions`, `capstan_ticket`) and their properties;
it leaves those types and properties in the Space. Then
`capstan-ticket init-project --repo <checkout>` creates the repository's
`capstan_project`. The `anytype` backend never retires files: at close-out
Hamster records the gaps and decisions in the Space and runs
`capstan-ticket close --feature <feature>` instead of a retirement commit.

Capstan maps its document blocks one to one onto Anytype's native blocks
([D-013](../docs/designs/ticket-backends/decisions.md#d-013--native-anytype-v2-blocks-with-fail-closed-reads)).
Reading a page that holds anything else, such as an image, callout, or toggle
added in the app, fails and names the object, block ID, and block type rather
than dropping the block. Remove it to unblock the read. Two quirks of the API:
a table write needs a `columns` list, and `anytype-cli` v0.5.4 stores H4 as H3,
which is why headings stop at level 3
([D-016](../docs/designs/ticket-backends/decisions.md#d-016--cap-headings-at-level-3)).
A feature's body shows its title twice in the app: the object name and the
`# ` heading. Ticket bodies leave that heading out, since `--title` names the
ticket and the app shows the name as the page heading.

Anytype also re-serializes inline Markdown on read: `<feature>` comes back as
`\<feature>` and `__init__` as `**init**`. The result renders the same and is
stable on later cycles. Empty paragraphs and trimmed table cells are normalized
on read
([D-017](../docs/designs/ticket-backends/decisions.md#d-017--normalize-anytypes-own-serialization-on-read)).

## Ticket documents

Every backend stores tickets, designs, and decisions in one structured model:
a list of blocks. A block is a heading (levels 1–3), paragraph, list (bullet,
ordered, or task, with nested blocks under an item), fenced code block with an
optional language, quote, or table
([D-012](../docs/designs/ticket-backends/decisions.md#d-012--structured-internal-document-model-across-all-backends)).

`capstan-ticket show <id>` and `capstan-ticket doc <design|decisions>` print
Markdown rendered from the model; add `--json` for the model itself. `show`
and `doc design` start with the stored title as a `# ` heading unless the body
opens with its own. `doc decisions` puts each doc under a `# Project decisions`
or `# Feature decisions` heading, moving the doc's headings down a level when
it has a `# ` heading of its own; `--feature-only` prints the feature's doc as
stored. The writes, `feature-create`, `ticket-create`, `ticket-update`,
`doc-set`, and `doc-append`, take `--format markdown|json` (default
`markdown`) for the body and print one line naming what they wrote.
`doc-append <design|decisions> --file <file>` adds blocks to the end of the
design or the feature's decisions without reading or rewriting what's there;
running it twice appends twice.

Markdown input must stay inside the subset the renderer writes, so a body
reads back with the same block structure. The parser refuses, with a line
number:

- a body whose first non-empty line is `---`, including after a UTF-8 BOM
  (ticket fields go in flags)
- `####` and deeper, and setext headings
- HTML blocks, horizontal rules, and reference link definitions
- indented code blocks and `~~~` fences (use backtick fences)
- headings and tables inside list items

Inline markup within a line passes through as text, and a paragraph's
wrapped lines join into one line.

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
| `--base` | the branch on origin it starts from: `feat/<feature>` once it exists, before that the feature's base (`--base` at handoff, or the default branch) |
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
still on the branch at the expected commit. An ignored file under a `target/`
or `node_modules/` directory doesn't count as a local file: builds regenerate
what sits there, public key copies included. It passes `--repo`, `--feature`,
`--ticket`, `--branch`, the `--directory` and `--checkout` that set-up
reported, and `--commit`, the commit the branch is at. The command removes the
folder, the worktree, and the local branch if it's still at `--commit`. It
exits non-zero to keep the workspace, and must succeed when an earlier run
already removed everything.

A hook only runs on this node. When a job lands here, it uses the hook; when
it lands on another host, it gets a plain worktree there.

## Risk-tiered reviews and gates

Capstan separates **ticket-level merge gates** (`capstan-gate` + `capstan-merge`
onto `feat/<feature>`) from **feature-level approval gates** (`capstan-review`,
stored in `~/.local/state/capstan/<repo>/<feature>/review.yaml`).

- **Low-risk changes** (no `review.yaml`, or `risk: low` with no high-risk
  areas) keep the lightweight workflow: tickets -> Cross-OS QA -> generalist
  `final-review` -> PR.
- **High-risk changes** (any of `auth`, `crypto`, `credentials`,
  `sensitive_data`, `migration`, `compatibility`, `concurrency`, or explicit
  escalation via `capstan-review escalate`) require:
  1. **Independent Design Review** (`design-review`) before implementation
     starts. Unresolved blocking/high design findings block `capstan-handoff`
     and `capstan-dispatch --role implementer`.
  2. **Dedicated Adversarial Review** (`adversarial-review`) in a fresh context
     without anchoring to prior QA `PASS` verdicts.
  3. **Independent Specialist Final Reviewers** matched to active risk areas
     and components (`review-backend`, `review-db`, `review-client`,
     `review-compat`, `review-concurrency`), followed by
     **Review Consolidation** (`review-consolidation`).
  4. **Mixed-version compatibility matrix** (for `compatibility` / `migration`
     changes, requiring real previous-version producers/consumers or an
     explicit reason) and **Concurrency & lifecycle matrix** (for `concurrency`
     / `credentials` / `auth` changes, requiring deterministic synchronization).
  5. **Structured findings & strict dispositions**: unresolved blocking/high
     findings fail approval; missing critical verification returns `BLOCKED`
     (exit 2); pre-existing findings the feature depends on or amplifies cannot
     be dismissed as unaffected; out-of-scope findings need explicit
     disposition and tracking; `accept-risk` requires a human authorizer
     (agents are mechanically rejected), rationale, mitigation, and
     re-evaluation condition; `merge` and `production-enablement` stages are
     tracked separately.
  6. **SHA-bound freshness & base-branch drift**: `capstan-review record` binds
     every check to exact `feature_sha`, `base_branch`, `base_sha`, and
     `merge_base_sha`. `capstan-review freshness` and `capstan-review check`
     detect fixes, rebases, stacked base changes, merge conflicts, and newly
     introduced base-branch consumers, invalidating affected checks while
     preserving demonstrably unaffected specialists.

Existing active features without `review.yaml` continue working unchanged and
can opt in mid-flight with `capstan-review configure` or `capstan-review
escalate`.
