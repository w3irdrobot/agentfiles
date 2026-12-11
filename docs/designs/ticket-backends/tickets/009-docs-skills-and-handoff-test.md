---
id: "009"
status: planned
depends_on: ["008"]
blockers: []
os: any
workload: light
---

# 009 — Update Capstan skills, docs, and handoff test for the structured model and `doc-append`

## Outcome

Capstan's skills, docs, and handoff wording test accurately describe the
structured document model, strict Markdown subset, `--json` / `--format json`
flags, and append-only `doc-append` close-out, and the handoff wording test
pins both `cli.py` and `skills/capstan-hamster/SKILL.md` (with the skill's
missing backticks fixed).

## Scope

Included:

- Update `skills/capstan-hamster/SKILL.md`:
  - Fix the quoted close-out sentence from Final Review 2 so both sentences
    match `cli.hamster_prompt` verbatim (including the backticks around
    `` `capstan-ticket close` `` and trailing punctuation).
  - Switch external-backend close-out from read-edit-`doc-set` to
    `capstan-ticket doc-append design --feature <feature> --file ...` and
    `capstan-ticket doc-append decisions --feature <feature> --file ...`,
    noting that Hamster records each completed append in `<state>/hamster.md`
    (or checks `capstan-ticket doc` on resume before repeating) because
    `doc-append` is not idempotent on blind retry.
- Update `tests/test_capstan_handoff.py`:
  - Extend `test_close_out_sentences_are_the_ones_the_hamster_skill_quotes` so
    it reads `skills/capstan-hamster/SKILL.md` and asserts both exact sentences
    emitted by `cli.hamster_prompt` appear verbatim in the skill file.
- Update `skills/capstan-architect/SKILL.md`:
  - Document the strict Markdown subset (six block types; no frontmatter
    headers, `h5+`, HTML blocks, horizontal rules, indented code, or reference
    links), `--format json`, and `doc-append`.
- Update `capstan/README.md` and `capstan/tickets.md`:
  - Document `capstan-ticket` `--json` on `show` / `doc`, `--format
    markdown|json` on writes, `doc-append`, the strict Markdown subset, and
    native Anytype block fail-closed behavior.
- Review `capstan/roles/*.md` and update only if any line contradicts the
  structured model or `capstan-ticket` CLI flags.

Out of scope:

- Library or backend behavior changes (completed in `006`–`008`).
- Retiring `docs/designs/ticket-backends/tickets/` (Hamster does that at
  close-out).

## Dependencies and decisions

- Depends on `008`.
- Follows [design.md](../design.md) ("CLI and skill updates") and
  [D-011](../decisions.md#d-011--answers-to-the-final-reviews-open-questions),
  [D-012](../decisions.md#d-012--structured-internal-document-model-across-all-backends),
  [D-013](../decisions.md#d-013--native-anytype-v2-blocks-with-fail-closed-reads),
  [D-014](../decisions.md#d-014--repo-files-stores-strict-subset-markdown),
  [D-015](../decisions.md#d-015--plain-block-document-for-decisions-and-append-only-close-out).

## Implementation plan

1. Update `skills/capstan-hamster/SKILL.md` (close-out `doc-append` + resume
   recording, and exact quoted handoff close-out sentences with backticks).
2. Update `tests/test_capstan_handoff.py` to assert `skills/capstan-hamster/SKILL.md`
   contains both exact sentences emitted by `cli.hamster_prompt`.
3. Update `skills/capstan-architect/SKILL.md`, `capstan/README.md`, and
   `capstan/tickets.md` to document the strict Markdown subset, `--json`,
   `--format json`, `doc-append`, and fail-closed native Anytype block reads.
4. Check `capstan/roles/*.md` for any stale wording.

## Acceptance criteria

- [ ] `tests/test_capstan_handoff.py` verifies that both exact close-out
      sentences produced by `cli.hamster_prompt` appear verbatim in
      `skills/capstan-hamster/SKILL.md`, including `` `capstan-ticket close` ``.
- [ ] `skills/capstan-hamster/SKILL.md` instructs external-backend close-out to
      use `capstan-ticket doc-append` and record completed appends in
      `<state>/hamster.md` so resume won't double-append.
- [ ] `skills/capstan-architect/SKILL.md`, `capstan/README.md`, and
      `capstan/tickets.md` accurately document `--json`, `--format
      markdown|json`, `doc-append`, the strict Markdown subset, and fail-closed
      unsupported Anytype blocks, matching the implemented CLI flags.
- [ ] Full test suite passes inside `nix develop`, docs are concise and clear
      to a maintainer, one concern per commit.

## Validation plan

Run inside `nix develop`:

- `nix develop -c python3 -m unittest tests/test_capstan_handoff.py`
- `nix develop -c python3 -m unittest discover -s tests`

## Results

Not started.
