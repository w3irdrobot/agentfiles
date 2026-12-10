# Capstan ticket backends

Decouple Capstan from in-repo ticket directories by introducing a small
built-in backend interface. Today's in-repo Markdown workflow (`repo-files`)
stays the implicit default; a new `anytype` backend centralizes projects,
backlogs, designs, decisions, and tickets in end-to-end encrypted Anytype
Spaces separated by organization (such as `Personal` and `Maple`).

Status: accepted direction (2026-12-10; Anytype API payload details pending
live verification against `anytype-cli` in ticket 003).

## The problem

Today, Capstan assumes every feature's design, decisions, and tickets live
inside the target code repository under `docs/designs/<feature>/`, committed to
`feat/<feature>`, with Hamster holding `status:` updates as uncommitted edits
in its local checkout and deleting `tickets/` in a retirement commit before the
PR.

That breaks down as work spans multiple projects, machines, and organizations:

- Planning state is fragmented across code repositories and tied to the
  checkout Hamster happens to run in. There is no single place to manage
  backlogs, active plans, and project decisions across projects.
- Target repositories carry temporary ticket commits and retirement commits
  that don't belong in product history.
- A centralized Git planning repo doesn't survive org-scoped worker credentials:
  a Maple worker node with a Maple-only GitHub PAT can't clone a personal
  planning repo, and Maple's GitHub org shouldn't host a high-churn personal
  planning repo. Multi-node concurrent status writes also force rebase/push
  retry loops or branch-visibility tradeoffs.
- Plugging in an organization's own tracker later (such as Linear or Shortcut)
  isn't possible while `capstan-plan`, `capstan-dispatch`, `capstan-merge`,
  `capstan-handoff`, and worker briefs all assume local files inside the code
  repo.

## What using it looks like

Unconfigured repositories keep working identically to today (`repo-files`).
For repositories mapped to `anytype` in `~/.config/capstan/backends.yaml`:

1. Your Anytype account holds separate E2EE Spaces per org boundary—for
   example, `Personal` and `Maple`—each containing multiple projects (`Project`
   objects), their backlogs, project-level decisions, active `Feature` objects
   (whose body is the design doc), feature `Decisions` docs, and `Ticket`
   objects with `depends_on` relations.
2. Each fleet node runs `anytype-cli` headlessly (`127.0.0.1:31012`). A Maple
   worker node uses its own `anytype-cli` bot account invited *only* to the
   `Maple` Space, with a `--read-only` API key—it can never decrypt or view the
   `Personal` Space, matching its Maple-only GitHub PAT.
3. In an Architect session for a repo, you design the feature and write the
   `Feature` (design doc), `Decisions`, and `Ticket` objects into that repo's
   Space and Project. `capstan-plan --repo <checkout> --feature <feature>`
   validates the plan through the backend. The target code repo isn't touched.
4. When you approve the plan, Architect runs
   `capstan-handoff <feature> --repo <checkout>`. Hamster pushes
   `feat/<feature>` off the code repo's base branch and starts dispatching
   available tickets.
5. `capstan-dispatch` runs a quick pre-flight check on the matched worker host
   to confirm the ticket has synced to that host's local `anytype-cli` (failing
   fast and bubbling up to you if Anytype isn't running or lacks Space access),
   then launches the worker with concise `capstan-ticket` read commands instead
   of stuffing the full design and ticket into the prompt.
6. As tickets progress, Hamster calls `capstan-ticket status` instead of
   hand-editing uncommitted YAML. Anytype's CRDT sync propagates status changes
   across every node without locks or merge conflicts.
7. When final review passes, there is no retirement commit on `feat/<feature>`.
   Hamster records open gaps and build decisions in Anytype and marks the
   `Feature` closed in place.

If a repo at another org uses Linear or Shortcut later, its entry in
`backends.yaml` selects a built-in adapter implementing the same interface.

## Current behavior

Only a small slice of Capstan actually knows where tickets live:

- `capstan/lib/tickets.py` is already storage-agnostic: it validates parsed
  `(source, title, metadata)` records into `Ticket` and `Plan` objects and
  computes `available(plan)`. It currently requires numeric-only IDs matching a
  file prefix.
- `capstan/lib/ticket_files.py` reads `NNN-*.md` files from one local directory
  with `UniqueKeyLoader`.
- `capstan/lib/cli.py` couples four commands to local directories:
  - `plan` takes a positional `<directory>` and calls `ticket_files.read_documents`.
  - `find_ticket` (used by `dispatch_worker` and `merge`) requires `--tickets <dir>`.
  - `dispatch_worker` computes a repo-relative path (`Path(args.tickets).resolve().relative_to(repo)`)
    and passes it into `dispatch.worker_prompt()` as `- Read: <document> (relative to the repository root)`.
  - `handoff` checks that `--docs` is a directory inside `--repo` and passes
    that path to Hamster.
- `skills/capstan-hamster/SKILL.md` instructs Hamster to keep ticket status
  edits uncommitted in its local working copy and delete `tickets/` in a
  retirement commit before the PR ([D-032](../capstan/decisions.md#d-032--tickets-are-retired-before-the-pull-request)).

Everything else—host matching, model selection, gates, workspace hooks, merging,
and cleanup—already operates on `(repo_key, feature, ticket_id)` and `Ticket`
fields.

## The approach

### Built-in backend interface

Backends live explicitly in `capstan/lib/backends/` with no dynamic plugin
loader or external hook protocol ([D-001](decisions.md#d-001--built-in-backends-with-repo-files-as-implicit-default)).
Every Capstan command (`capstan-plan`, `capstan-dispatch`, `capstan-merge`,
`capstan-handoff`, `capstan-ticket`) resolves the backend uniformly from
`~/.config/capstan/backends.yaml` using `--repo` (default `.`) and `<feature>`.
Passing an explicit `<dir>` to `capstan-plan` or `--tickets <dir>` to
`capstan-dispatch` / `capstan-merge` remains as a backwards-compatible override
that forces `repo-files`.

Proposed backend contract (illustrative signatures):

```python
class TicketBackend(Protocol):
    name: str
    retires_in_repo: bool  # True for repo-files; False for external backends

    def read_plan(self, repo_key: str, feature: str) -> tuple[list[tuple], list[str]]:
        """Return `(documents, read_errors)` for `tickets.build_plan`."""

    def read_ticket(self, repo_key: str, feature: str, ticket_id: str) -> str:
        """Return the full Markdown body + metadata for one ticket."""

    def read_doc(self, repo_key: str, feature: str, kind: str) -> str:
        """Return `design` or `decisions` (project + feature decisions combined)."""

    def set_status(self, repo_key: str, feature: str, ticket_id: str, status: str) -> None:
        """Persist a ticket's status transition in the authoritative store."""

    def close_feature(self, repo_key: str, feature: str) -> None:
        """Mark a feature closed once its PR is ready/merged (no-op for repo-files)."""

    def docs_ref(self, repo_key: str, feature: str) -> str:
        """Human/agent-readable description of where this feature's docs live."""

    def prepare_worker(
        self, host, repo_key: str, feature: str, ticket: Ticket, placement: dict
    ) -> list[str]:
        """Verify worker access on `host` and return `## This job` read lines."""
```

Two deliberate boundaries keep this clean:

- **Validation stays in `tickets.py`.** Backends translate storage into the
  same normalized document shape (`(source, title, metadata)`) and persist
  mutations. `tickets.py` relaxes ID validation to allow alphanumeric characters
  and `-` (such as `001` or `ENG-142`) while still rejecting reserved feature
  check names (`qa-linux`, `qa-macos`, `final-review`, and `-N` reruns)
  ([D-007](decisions.md#d-007--relax-ticket-ids-for-non-file-backends)).
- **Concurrency stays inside each backend.** The interface has no lock concept:
  Anytype uses CRDT sync, Linear/Shortcut handle concurrent writes server-side,
  and `repo-files` stays local to the checkout.

### Config and credentials

Non-secret repo routing lives in `~/.config/capstan/backends.yaml` on each node
that runs Capstan commands. If the file doesn't exist or doesn't match a repo,
Capstan implicitly uses `repo-files`—there is no `default:` block.

```yaml
# Proposed ~/.config/capstan/backends.yaml
repos:
  github.com/w3irdrobot/*:
    backend: anytype
    space: Personal

  github.com/maple-org/*:
    backend: anytype
    space: Maple

  # Optional per-repo override when project slug shouldn't match repo name:
  # github.com/w3irdrobot/some-repo:
  #   backend: anytype
  #   space: Personal
  #   project: custom-slug

  # Future built-in backend example:
  # github.com/other-org/*:
  #   backend: linear
  #   team: ENG
```

Matching rules: exact `repo_key` match first, then longest `host/owner/*` glob,
then implicit `repo-files`.

Node-local Anytype connection details and API keys live separately in
`~/.config/capstan/anytype.yaml` (mode `0600`, never committed to Git):

```yaml
# Proposed ~/.config/capstan/anytype.yaml (0600, node-local)
url: http://127.0.0.1:31012
api_version: "2025-11-08"
spaces:
  Personal:
    api_key: "..."
  Maple:
    api_key: "..."
```

### Built-in backends

#### `repo-files` (implicit default)

Wraps `ticket_files.py` with today's behavior intact:

- `read_plan`: reads `NNN-*.md` from `<repo>/docs/designs/<feature>/tickets`
  (or the explicit `--tickets` directory).
- `read_ticket` / `read_doc`: reads the corresponding Markdown file directly.
- `set_status`: updates the `status:` line in the ticket's YAML frontmatter in
  place (uncommitted, matching today's retirement model).
- `prepare_worker`: no remote call; returns
  `- Read: <repo-relative-path> (relative to the repository root)`.
- `retires_in_repo = True`.

#### `anytype` (centralized E2EE multi-project workspace)

Uses the local HTTP API (`http://127.0.0.1:31012/v1/...`) exposed by the
official `anytype-cli` daemon (`anytype service install && anytype service start`),
synced initially over Anytype's hosted E2EE network ([D-002](decisions.md#d-002--use-anytype-as-the-centralized-e2ee-backend),
[D-005](decisions.md#d-005--start-on-anytypes-hosted-e2ee-sync-network)).
Switching to self-hosted `any-sync` later changes only `anytype-cli`'s network
config, not Capstan's code.

**Object schema inside each Space** ([D-004](decisions.md#d-004--anytype-space-schema)):

Each Space (`Personal`, `Maple`, etc.) holds multiple projects using four
custom Anytype Types bootstrapped idempotently by `capstan-ticket init-space`:

| Type (`type_key`) | Key properties | Markdown body |
| --- | --- | --- |
| `capstan_project` | `name` (short slug, e.g. `agentfiles`), `repo_key` (`text`, e.g. `github.com/w3irdrobot/agentfiles`), `decisions` (`objects` -> optional project Decisions) | Project overview and lasting context |
| `capstan_feature` | `name` (title), `slug` (`text`, used for `feat/<slug>`), `project` (`objects` -> Project), `status` (`select`: `backlog`, `designing`, `active`, `closed`, `abandoned`), `decisions` (`objects` -> feature Decisions) | **The feature's `design.md`** |
| `capstan_decisions` | `name`, `project` (`objects` -> Project), `feature` (`objects` -> Feature, empty for project-level decisions) | **Append-only `decisions.md`** (`D-001`, `D-002`, ...) |
| `capstan_ticket` | `name` (title), `ticket_id` (`text`, e.g. `"001"`), `project` (`objects` -> Project), `feature` (`objects` -> Feature, optional for backlog tickets), `status` (`select`: `planned`, `blocked`, `in progress`, `checks pending`, `ready for review`, `done`), `depends_on` (`objects` -> other Tickets), `blockers` (`text`, one per line), `os` (`select`: `any`, `linux`, `macos`), `workload` (`select`: `heavy`, `light`), `preserve_commits` (`checkbox`) | Full ticket brief and acceptance criteria |

Two schema choices worth noting:

- `blockers` is a plain `text` property (one blocker per line) rather than
  `multi_select`, so one-off prose blockers don't pollute Space-wide tags.
- Backlogs fit naturally with zero extra types: unshaped ideas are `Feature`
  objects in `status = backlog` (or `Ticket` objects linked to a `Project` with
  no `Feature` yet).
- Resolving `repo_key` to a `Project` matches `capstan_project.repo_key` inside
  the configured Space first (or an explicit `project:` override in
  `backends.yaml`), so one `github.com/w3irdrobot/*` rule covers new projects
  without editing config files.

**Space and key isolation across nodes:**

- Dedicated worker hosts (such as `mac-mini` or Maple nodes) run `anytype-cli`
  with a bot account invited only to the Space(s) that host serves and a
  `--read-only` API key (`anytype auth apikey create ... --space Maple --read-only`).
  A Maple worker node has neither the GitHub PAT nor the Anytype Space key to
  see `Personal` projects.
- Shared PM + worker nodes (such as `agent-node`) run Hamster and local Linux
  workers under the same Unix user, so `anytype.yaml` holds a read-write key
  for Hamster and `common.md` continues to forbid workers from mutating
  tickets (the same trust boundary as `git push feat/*` on `agent-node`).

**Worker read path without prompt bloat** ([D-003](decisions.md#d-003--workers-pull-from-local-anytype-cli-via-capstan-ticket)):

`capstan-sync` already installs `capstan-*` shims on every fleet node, so
`capstan-ticket` is available everywhere workers run.

When `capstan-dispatch` launches a worker for an `anytype`-backed repo:

1. `prepare_worker()` runs a quick pre-flight check on the target worker host
   via `workspaces.run_on(host, checkout, "capstan-ticket show <id> --feature <feature> --check")`
   (or lists tickets for feature checks). If `anytype-cli` is down, missing the
   Space, or hasn't synced the object yet after a short bounded retry (e.g.
   15 seconds for fresh writes), dispatch fails closed and bubbles the error up
   to Alex before burning worker tokens ([D-006](decisions.md#d-006--assume-worker-access-and-fail-closed)).
2. `prepare_worker()` adds concise read commands to `## This job` instead of
   inlining documents:
   - For a ticket role (`implementer`, `deslop`, `ticket-qa`):
     - `capstan-ticket show <id> --feature <feature>`
     - `capstan-ticket doc design --feature <feature>`
     - `capstan-ticket doc decisions --feature <feature>`
   - For a feature check (`cross-os-qa`, `fixer`, `final-reviewer`):
     - `capstan-ticket list --feature <feature>`
     - `capstan-ticket show <id> --feature <feature>`
     - `capstan-ticket doc design --feature <feature>`
     - `capstan-ticket doc decisions --feature <feature>`

**Feature close-out:**

- `retires_in_repo = False`, so Hamster skips the target-repo retirement commit
  and pushes `feat/<feature>` clean.
- Hamster updates open gaps and build decisions in Anytype's `Feature` /
  `Decisions` docs and runs `capstan-ticket close --feature <feature>`, which
  marks the `Feature` `status = closed` in place (no archiving/moving).

#### Future built-in backends (`linear`, `shortcut`)

Not built in this feature, verified against the same interface:

- Both expose REST/GraphQL APIs with native projects/epics, stories/issues,
  docs, and `blocks`/`blocked-by` links.
- `read_plan()` queries the feature's issues, maps states to Capstan statuses,
  and reads optional `os`/`workload`/`preserve_commits` from labels or a fenced
  metadata block.
- `set_status()` transitions the remote issue state; `prepare_worker()` points
  workers at the exact same `capstan-ticket show` / `doc` commands (or
  tracker-native IDs). `retires_in_repo = False`.

### CLI and skill updates

- **`capstan-plan`**, **`capstan-dispatch`**, **`capstan-merge`**,
  **`capstan-handoff`**: resolve the backend uniformly via `--repo` (default `.`)
  and `<feature>`, keeping `<dir>` / `--tickets` / `--docs` as explicit
  `repo-files` overrides.
- **New `capstan-ticket` command** (deterministic CLI across all backends,
  used by Architect, Hamster, and workers; [D-008](decisions.md#d-008--return-project-and-feature-decisions-together),
  [D-009](decisions.md#d-009--deterministic-capstan-ticket-write-subcommands)):
  - Read: `list`, `show <id>`, `doc <design|decisions>` (`decisions` returns
    both the project-level Decisions doc when present and the feature-level
    Decisions doc), `projects`
  - Write (PM/Architect): `status <id> <status>`, `close`, `feature-create`,
    `ticket-create`, `ticket-update`, `doc-set`
  - Setup (Anytype): `init-space --space <name>` (idempotently creates the four
    Capstan types, properties, and select tags in a Space) and `init-project`
- **`capstan-architect` and `capstan-hamster` skills**: use `capstan-ticket`
  for reading/writing status and respect `retires_in_repo` during close-out.
- **Worker role briefs (`capstan/roles/*.md`)**: remove the hard assumption
  that tickets and designs are always files beside the code checkout; read
  whatever `## This job` specifies.

## Tradeoffs

- **Anytype over a centralized Git repo:** Eliminates GitHub PAT / org-repo
  clashes on Maple nodes, gives cryptographic per-Space isolation, and avoids
  Git rebase/push loops—at the cost of running `anytype-cli` on fleet hosts and
  losing plain `.md` files on disk (`rg`, `qmd`, `git diff`).
- **Anytype over Syncthing + `synced-dir`:** Trades a simpler plain-Markdown
  filesystem backend for structured multi-project objects, relations, boards,
  and mobile/desktop apps out of the box.
- **`anytype-cli` on every worker host vs. PM-staged Markdown snapshots:**
  Adds one daemon to install per worker node, in exchange for zero prompt
  bloat, real Space-scoped read-only API keys, and workers able to query
  project-level decisions or sibling tickets on demand.
- **Designs living outside the target code repo:** Keeps code repos clean and
  centralizes history across projects, at the cost that someone cloning only
  the code repo won't see the feature design unless a lasting contract is also
  written into the code repo or PR body.

## Open questions

1. **Live Anytype API v1 verification (enabling check):** Endpoints and
   property formats (`text`, `select`, `checkbox`, `objects`, `markdown` body)
   were verified from `developers.anytype.io`, but not yet run against a live
   `anytype-cli` instance. Ticket `003` is blocked on installing and
   authenticating `anytype-cli` with a test Space on `agent-node` so exact v1
   request/response payloads (including `select` tag keys, `objects` relation
   serialization, `markdown` round-tripping, and cross-node sync latency) are
   verified live and captured as real test fixtures.

## Supporting documents

- [Ticket backends decisions](decisions.md)
- [Capstan design](../capstan/design.md)
- [Capstan decisions](../capstan/decisions.md)
- [Capstan ticket schema](../../../capstan/tickets.md)
