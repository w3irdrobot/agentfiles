# Capstan tickets

Tickets stay on the feature branch through final review. Hamster deletes
them in the last commit before the PR and fixes links to the deleted files.
Open gaps and build decisions go into the design and decision log. If the
feature's design calls for deleting the whole design directory, Hamster
deletes it and records the gaps and decisions in the named lasting contract,
or in the PR body if the design names none. Ticket Results go in the PR body
([D-032](../docs/designs/capstan/decisions.md#d-032--tickets-are-retired-before-the-pull-request)).

A ticket is one Markdown file named `NNN-<slug>.md` in a feature's ticket
directory, with YAML frontmatter. The first four fields are `design-workflow`'s
slice metadata, unchanged; the rest are optional Capstan fields.

```yaml
---
id: "003"                 # quoted, matches the file's numeric prefix
status: planned           # planned, blocked, in progress, checks pending,
                          # ready for review, done
depends_on: ["001", "002"]
blockers: []              # non-empty strings for anything else in the way
os: any                   # any (default), linux, or macos
workload: heavy           # heavy (default) uses a build slot; light doesn't
preserve_commits: false   # true keeps the ticket's commits instead of squashing
---
```

The first `# ` heading is the ticket's title.

`capstan-plan <dir>` checks every ticket and the references between them:
duplicate IDs, missing or self dependencies, cycles, and `blocked` tickets with
no stated reason are plan errors. A ticket is available when its status is
`planned`, it has no blockers, and every dependency is `done`. A plan with any
error has nothing available, so fix the plan before Hamster starts work.

A blocker can name a live trial only the user can run, such as
`"the user's live trial of 001-002"`. Hamster asks for the trial once those
tickets merge and clears the blocker in its working copy when they report the
result
([D-034](../docs/designs/capstan/decisions.md#d-034--plans-reach-the-real-thing-before-they-widen)).

The ticket directory's `README.md` carries the plan's `Expected size` in
changed lines. Hamster measures the feature branch against it after every merge
([D-036](../docs/designs/capstan/decisions.md#d-036--plans-carry-a-size-estimate-and-hamster-watches-it)).

Hamster also dispatches feature checks under reserved IDs: `qa-linux` and
`qa-macos` for cross-OS QA, `final-review` for the Final Reviewer, with a `-2`
and so on for a rerun in a fresh workspace. They aren't files, and since ticket
IDs are all digits, they can't collide with one
([D-022](../docs/designs/capstan/decisions.md#d-022--feature-checks-run-as-stand-in-tickets)).
