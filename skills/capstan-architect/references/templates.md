# Document shapes

Starting points, not forms to fill. Use the repository's own locations and
formats when it has them, drop sections that don't apply, and replace every
placeholder with real content.

## Design: `docs/designs/<feature>/design.md`

```markdown
# <Feature>

<What we're building and the problem it solves, in a short opening.>

Status: <draft or accepted direction; only what's known.>

## The problem

<Who needs this, what they do today, and what's missing.>

## What using it looks like

<One or two concrete scenarios, API examples, or flows. Label pseudocode.>

## Boundaries and trust

<What this deliberately doesn't do. Who writes its inputs, who it trusts, and
who it has to hold up against. QA and reviewers hold the build to this section
and challenge omissions during design review.>

## Risk tier and invariants

<Include for medium/high-risk features; omit for ordinary low-risk changes.
State the risk tier (`low`, `medium`, `high`), active risk areas, affected
components, and the non-negotiable invariants every ticket and review must
preserve.>

## Compatibility matrix

<Include whenever persistent data, APIs, SDK behavior, or serialization formats
change. Cover applicable combinations: old->new, new->old, shared persistent
state, existing clients on new server, rollback after new writes, and partial
deployment/migration states. Name the real previous-version producer/consumer
used to test each row, and explain any unsupported combination.>

## Concurrency and lifecycle matrix

<Include for stateful features. Map in-flight operations against invalidating
events (revocation, credential removal, password change, logout, account switch,
session refresh, client replacement), noting the deterministic synchronization
method and expected return value + final persisted and client state.>

## Merge vs. production-enablement gates

<Include when code can merge before rollout. Separate requirements that block
merging from requirements that block enabling the feature in production.>

## Current behavior

<For a change to existing code: the code paths and contracts it touches, and
where docs and code disagree.>

## The approach

<Responsibilities, data and control flow, integration points, and why this shape
fits. Topic subsections as needed.>

## Tradeoffs

<Alternatives actually considered and the costs we accept. Link decisions.>

## Open questions

<What needs deciding, why it matters, and which tickets it blocks.>

## Supporting documents

<Decision log and existing specs. Not the tickets, which are deleted once the
feature merges.>
```

## Decision log: `decisions.md`

```markdown
# <Feature> decisions

Significant accepted choices for [<feature>](design.md). Proposals stay in the
design's open questions until accepted.

## D-001 — <Choice>

Accepted: <YYYY-MM-DD>

**Choice:** <What we decided.>

**Why:** <Context, and why this fits better than the alternatives considered.>

**Tradeoff:** <Costs and limits we accept.>
```

Use the next unused ID. To change a decision, add a new entry with
`Supersedes: D-00N` and mark the old one `Superseded by:`; keep its rationale.

## Ticket index: `tickets/README.md`

```markdown
# <Feature> tickets

The ticket plan for [<feature>](../design.md). Each file's frontmatter is
canonical over this list. Hamster starts every available ticket once the user
approves the plan.

Expected size: about <N> changed lines (tests included, excluding design docs).

1. [001 — <Observable outcome>](001-<slug>.md) — planned.
2. [002 — <Observable outcome>](002-<slug>.md) — planned; depends on 001.
3. [003 — <Observable outcome>](003-<slug>.md) — planned; depends on 002, and
   waits on the user's live trial of 001–002.
```

Hamster reads the estimate from the `Expected size` line, so keep that label.

## Ticket: `tickets/NNN-<slug>.md`

`capstan-plan` checks the frontmatter:

- `id`: a quoted ID matching the file's prefix, such as `"001"`. Letters,
  digits, and dashes between alphanumeric groups, such as `001` or `ENG-142`;
  no leading, trailing, or doubled dashes. `qa-linux`, `qa-macos`,
  `final-review`, and their `-N` reruns are reserved for feature checks.
- `status`: `planned`, `blocked`, `in progress`, `checks pending`,
  `ready for review`, or `done`. New tickets are `planned`; Hamster moves them.
- `depends_on`: quoted IDs of tickets that must be `done` first, or `[]`. No
  cycles, and no ticket depending on itself.
- `blockers`: non-empty strings for anything else in the way, or `[]`. A
  `blocked` ticket needs a dependency or a blocker. A ticket that waits on a
  live trial says so here, naming the tickets the user has to try first:
  `"the user's live trial of 001-002"`.
- `os` (optional): `any` (default), `linux`, or `macos`.
- `workload` (optional): `heavy` (default) takes a build slot; `light` doesn't.
- `preserve_commits` (optional): `true` lands the ticket's commits as they are
  instead of squashing them into one.

With an external ticket backend there is no frontmatter: `--body-file` takes
the body only, from `## Outcome` down. Leave the `# <id> — <outcome>` heading
out too: `--title` names the ticket, and Anytype already shows that name as
the page heading. On `ticket-update`, a body that opens with a `# ` heading
renames the ticket. `feature-create`,
`ticket-create`, `ticket-update`, `doc-set`, and `doc-append` all refuse a
body whose first non-empty line is `---`, including after a UTF-8 BOM, so
leave frontmatter out; settings go in flags. `ticket-create` takes each field
above as a flag (`--os`, `--workload`, `--preserve-commits`, `--depends-on`,
`--blocker`), and anything not passed as a flag takes the default — pass every
non-default field explicitly.

```markdown
---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — <Observable outcome>

## Outcome

<What someone can do after this ticket that they can't now.>

## Scope

<Included behavior, and the adjacent work deliberately left out.>

## Dependencies and decisions

<Earlier tickets, design and decision links, and blockers. "None" if none.>

## Implementation plan

<Likely files and modules, marked proposed where they don't exist yet.>

1. <Concrete step.>
2. <Integration and tests.>

## Acceptance criteria

- [ ] <Observable behavior, checkable against a file, a test, or a command.>
- [ ] <A failure case or boundary that matters.>
- [ ] <Formatter and linter clean, readable to a maintainer, one concern per
      commit.>

## Validation plan

<The real commands, inputs and their sizes, and environments to check on.>

## Results

Not started.
```
