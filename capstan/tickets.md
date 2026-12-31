# Capstan tickets

Tickets stay on the feature branch through final review. Which backend holds
them is set per repository in `~/.config/capstan/backends.yaml` (see the
[README](README.md#ticket-backends)); absent an entry, `repo-files` is used.
With `repo-files`, Hamster deletes them in the last commit before the PR and
fixes links to the deleted files. An external backend such as `anytype` has no
files to retire: Hamster appends open gaps and build decisions in the Space
with `capstan-ticket doc-append` and closes the feature with
`capstan-ticket close`. Either way, open gaps and build decisions go into the
design and decision log. If the feature's design calls for deleting the whole
design directory (`repo-files` only), Hamster deletes it and records the gaps
and decisions in the named lasting contract, or in the PR body if the design
names none. Hamster saves ticket results in the local close-out record and
summarizes validation and relevant gaps in the PR body
([D-032](../docs/designs/capstan/decisions.md#d-032--tickets-are-retired-before-the-pull-request)).

With `repo-files`, a ticket is one Markdown file named `<id>-<slug>.md` in a
feature's ticket directory, with YAML frontmatter. The first four fields are
`design-workflow`'s slice metadata, unchanged; the rest are optional Capstan
fields.

```yaml
---
id: "003"                 # quoted, matches the file's ID prefix
status: planned           # planned, blocked, in progress, checks pending,
                          # ready for review, done
depends_on: ["001", "002"]
blockers: []              # non-empty strings for anything else in the way
os: any                   # any (default), linux, or macos
workload: heavy           # heavy (default) uses a build slot; light doesn't
preserve_commits: false   # true keeps the ticket's commits instead of squashing
---
```

Ticket IDs are letters, digits, and dashes, such as `001` or `ENG-142`
([D-007](../docs/designs/ticket-backends/decisions.md#d-007--relax-ticket-ids-for-non-file-backends)).
`repo-files` still names files `<id>-<slug>.md`. The IDs `design-review`,
`qa-linux`, `qa-macos`, `final-review`, `adversarial-review`,
`review-backend`, `review-db`, `review-client`, `review-compat`,
`review-concurrency`, `review-consolidation`, and their `-N` reruns are
reserved for feature checks and can't be used for tickets. The first `# `
heading is the ticket's title.

Through `capstan-ticket`, a ticket body on any backend is the strict Markdown
subset in the [README](README.md#ticket-documents); writes take `--format
markdown|json` (default `markdown`), and `capstan-ticket show <id> --json`
prints the fields and body as JSON. An external backend keeps the fields as
object properties, so its body carries no frontmatter.

`capstan-plan --feature <feature>` (or `capstan-plan <dir>` for a `repo-files`
ticket directory) checks every ticket and the references between them:
duplicate IDs, missing or self dependencies, cycles, and `blocked` tickets with
no stated reason are plan errors. A ticket is available when its status is
`planned`, it has no blockers, and every dependency is `done`. A plan with any
error has nothing available, so fix the plan before Hamster starts work.

A blocker can name a live trial only the user can run, such as
`"the user's live trial of 001-002"`. Hamster asks for the trial once those
tickets merge and clears the blocker when they report the result: one
`capstan-ticket ticket-update --id <id> --feature <feature>` call passing
`--blocker` once per blocker that stays (each call replaces the whole list),
or `--clear-blockers` when none remain — or the working copy on `repo-files`
([D-034](../docs/designs/capstan/decisions.md#d-034--plans-reach-the-real-thing-before-they-widen)).

On `repo-files`, the ticket directory's `README.md` carries the plan's
`Expected size` in changed lines, excluding design docs; an external backend
puts it in the design body. Hamster measures the feature branch against it
after every merge, excluding design docs from the diff
([D-036](../docs/designs/capstan/decisions.md#d-036--plans-carry-a-size-estimate-and-hamster-watches-it)).

Hamster also dispatches feature checks under reserved IDs: `design-review`
for pre-implementation design review, `qa-linux` and `qa-macos` for cross-OS
QA, `final-review` for low-risk generalist final review, `adversarial-review`
for dedicated adversarial review, `review-backend`, `review-db`,
`review-client`, `review-compat`, and `review-concurrency` for specialist final
reviews, and `review-consolidation` for the consolidation pass, with a `-2`
and so on for reruns in a fresh workspace. They aren't files, and the reserved
IDs keep them from colliding with a ticket
([D-022](../docs/designs/capstan/decisions.md#d-022--feature-checks-run-as-stand-in-tickets)).
