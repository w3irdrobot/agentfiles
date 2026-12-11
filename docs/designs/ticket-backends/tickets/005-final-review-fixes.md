---
id: "005"
status: planned
depends_on: ["004"]
blockers: []
os: linux
workload: light
---

# 005 — Fix final-review findings and settle open questions

## Outcome

The first final review's failure and the fixes the user chose are in place:
Anytype dependencies stay inside their feature, ticket bodies can't silently
carry a frontmatter header, and the open questions answered in
[D-011](../decisions.md#d-011--answers-to-the-final-reviews-open-questions)
are built or documented.

## Scope

Included:

1. **Feature-scoped dependencies (the review's failure).**
   `AnytypeBackend.resolve_dependencies` (`capstan/lib/backends/anytype.py`,
   ~:596) maps `ticket_id` across the whole project, so `--depends-on 001`
   can link another feature's `001`, and a dependency the feature doesn't
   have is accepted at create time. Look it up within the feature, as
   `find_ticket` does, and refuse a dependency the feature doesn't have. Add
   a test with two features that both have `001`.
2. **Refuse a body file with a frontmatter header.** `ticket-create`,
   `ticket-update`, and `doc-set` (all backends) refuse a `--body-file` or
   stdin body whose first line is `---`, with an error saying settings go in
   flags. On repo-files today, a body holding `status: blocked` creates a
   `planned` ticket that `capstan-plan` offers for dispatch. Update the
   Architect skill and template wording from "stays as body text" to
   "refused".
3. **Feature-only decisions.** Add `capstan-ticket doc decisions
   --feature-only` for both backends, and point the Hamster skill's Anytype
   close-out at it instead of hand-dropping the project section.
4. **Pin the handoff wording.** A unit test asserts `hamster_prompt` emits
   exactly the two close-out sentences the Hamster skill quotes.
5. **Paragraph breaks.** On the `Capstan Test` Space, `doc-set decisions`
   a doc with at least three paragraphs, a list, and a fenced code block,
   then read it back with `doc decisions`. If the structure doesn't survive,
   fix the read side (`clean_markdown`) or the write side so it does, and
   capture a sanitized fixture for an offline test. Delete the test objects
   afterward.
6. **Empty ticket directory.** `capstan-plan <dir>` exits non-zero with
   "no ticket files in <dir>" when `<dir>` holds none.
7. **Time-bounded pre-flight.** Replace the three `PREFLIGHT_*` constants
   and `preflight_attempts()` with one overall deadline of about 15 seconds
   and a short interval between attempts.
8. **Case-insensitive routing.** `backends.yaml` matching compares host,
   owner, and repository case-insensitively.
9. **Cheap cleanups from the review.**
   - `capstan/README.md`: `project:` doesn't "default to the repo name". The
     project is found by its `repo_key` property, and only new projects are
     named after the repo. Also add the worker PATH requirement from D-011.
   - `skills/capstan-hamster/SKILL.md`: the rule says repo-files plans always
     pass `--tickets <dir>`, but the pipeline steps omit it. Make them agree.
   - Define the writable ticket fields once and reuse them (`cli.TICKET_WRITE_FIELDS`,
     `repo_files.TICKET_FIELDS`, and the set in `anytype.refuse_unknown_fields`).
   - Drop `AnytypeBackend.__init__`'s unused `tickets_dir`.

Out of scope: everything D-011 marks "won't do", "accepted", or "deferred".

## Dependencies and decisions

- Depends on `004`.
- [design.md](../design.md)
- [D-004](../decisions.md#d-004--anytype-space-schema),
  [D-006](../decisions.md#d-006--assume-worker-access-and-fail-closed),
  [D-010](../decisions.md#d-010--use-the-v2-http-api-for-space-scoped-keys),
  [D-011](../decisions.md#d-011--answers-to-the-final-reviews-open-questions)

## Acceptance criteria

- [ ] In a project with two features that each have `001`, `--depends-on 001`
      links the ticket in the same feature, and a dependency the feature
      lacks is refused at create and update time.
- [ ] A body starting with `---` is refused by `ticket-create`,
      `ticket-update`, and `doc-set` on both backends, and the Architect docs
      say so.
- [ ] `capstan-ticket doc decisions --feature-only` prints only the feature's
      decisions on both backends, and the Hamster close-out uses it.
- [ ] A test pins both `hamster_prompt` close-out sentences.
- [ ] Live on `Capstan Test`: paragraphs, a list, and a fenced code block
      survive `doc-set decisions` then `doc decisions`, with an offline test
      from a sanitized fixture. Test objects are removed.
- [ ] `capstan-plan <dir>` errors on a directory with no ticket files.
- [ ] The pre-flight gives up after about 15 seconds overall.
- [ ] `backends.yaml` routing ignores case in host, owner, and repository.
- [ ] The README, Hamster skill, and code cleanups in scope item 9 are done.
- [ ] `nix develop -c python3 -m unittest discover -s tests -v` passes.
- [ ] Readable to a maintainer, one concern per commit.

## Validation plan

```bash
nix develop -c python3 -m unittest discover -s tests -v
```

Live paragraph check against `Capstan Test` on `agent-node`, through the
`capstan-ticket` CLI in a scratch repo routed to that Space. Never print or
copy `~/.config/capstan/anytype.yaml` or its key, and never touch other
Spaces.

## Results

Not started.
