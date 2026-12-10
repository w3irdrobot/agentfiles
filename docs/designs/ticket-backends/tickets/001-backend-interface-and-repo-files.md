---
id: "001"
status: planned
depends_on: []
blockers: []
os: any
workload: light
---

# 001 — Add backend interface, config resolver, relaxed ticket IDs, and `repo-files` adapter

## Outcome

Capstan can resolve a target repository's ticket backend from
`~/.config/capstan/backends.yaml` (defaulting implicitly to `repo-files`),
validate relaxed alphanumeric ticket IDs, and perform all plan/ticket/doc read
and write operations against the `repo-files` backend cleanly behind one
Python interface.

## Scope

Included:

- Relax ticket ID validation in `capstan/lib/tickets.py` to allow alphanumeric
  characters and `-` (e.g. `"001"`, `"ENG-142"`) while continuing to reject
  reserved feature-check IDs (`qa-linux`, `qa-macos`, `final-review`, and `-N`
  reruns) and requiring file-prefix matching when a file name is present.
- Add `BACKENDS_CONFIG_PATH` (`~/.config/capstan/backends.yaml`) and
  `load_backends_config()` to `capstan/lib/fleet.py`.
- Create `capstan/lib/backends/` package with the backend protocol/interface,
  repo-key resolver (exact match, longest `host/owner/*` glob, implicit
  `repo-files` fallback, no `default:` stanza), and explicit built-in registry.
- Implement `RepoFilesBackend` in `capstan/lib/backends/repo_files.py` wrapping
  `capstan/lib/ticket_files.py`:
  - `read_plan(repo_key, feature)`
  - `read_ticket(repo_key, feature, ticket_id)`
  - `read_doc(repo_key, feature, kind)` where `kind="decisions"` returns both
    project-level decisions (when `docs/decisions.md` exists) and the feature's
    `decisions.md`, clearly headed
  - `set_status(repo_key, feature, ticket_id, status)` updating YAML
    frontmatter in place without mangling the rest of the file
  - `feature_create`, `ticket_create`, `ticket_update`, `doc_set`,
    `close_feature`, `list_projects`
  - `docs_ref(repo_key, feature)` and `prepare_worker(...)` returning today's
    repo-relative `- Read: ...` line
- Unit tests in `tests/test_capstan_tickets.py` and `tests/test_capstan_backends.py`.

Out of scope:

- Changing CLI entrypoints in `capstan/lib/cli.py` or `dispatch.py` (ticket 002).
- Anytype HTTP client and Space bootstrap (ticket 003).
- Skill, role brief, and README updates (ticket 004).

## Dependencies and decisions

- [design.md](../design.md)
- [D-001](../decisions.md#d-001--built-in-backends-with-repo-files-as-implicit-default)
- [D-007](../decisions.md#d-007--relax-ticket-ids-for-non-file-backends)
- [D-008](../decisions.md#d-008--return-project-and-feature-decisions-together)
- [D-009](../decisions.md#d-009--deterministic-capstan-ticket-write-subcommands)

## Implementation plan

1. Update `capstan/lib/tickets.py` and `capstan/lib/ticket_files.py`:
   - Allow alphanumeric + `-` IDs in `tickets.field_problems()` and
     `ticket_files.TICKET_FILE` (e.g. `^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-.+\.md$`
     or matching prefix up to slug, ensuring `id` matches the filename prefix
     and never matches `FEATURE_CHECK` reserved names). Keep `tickets.py` pure
     (no PyYAML import).
   - Add frontmatter status-update helper in `ticket_files.py` that preserves
     comments, ordering, and Markdown body while refusing duplicate keys.
2. Add `BACKENDS_CONFIG_PATH` and `load_backends_config()` in
   `capstan/lib/fleet.py`.
3. Create `capstan/lib/backends/__init__.py` (proposed) defining the backend
   interface, config matcher (exact `repo_key` -> longest `host/owner/*` glob
   -> implicit `repo-files`), and `resolve_backend(...)` helper that honors an
   explicit `tickets_dir` override as `repo-files`.
4. Create `capstan/lib/backends/repo_files.py` (proposed) implementing
   `RepoFilesBackend` over `ticket_files.py`, with `retires_in_repo = True`.
5. Expand `tests/test_capstan_tickets.py` and add
   `tests/test_capstan_backends.py` (proposed) covering relaxed IDs, reserved
   feature-check rejection, config matching precedence, unknown backend errors,
   and `RepoFilesBackend` read/write/status/doc operations on temp dirs.

## Acceptance criteria

- [ ] `tickets.build_plan` accepts alphanumeric-with-dash ticket IDs (such as
      `"001"` and `"ENG-142"`) and rejects reserved feature-check IDs
      (`"qa-linux"`, `"qa-macos"`, `"final-review"`, `"qa-linux-2"`),
      empty/non-string IDs, and IDs with invalid characters or whitespace.
- [ ] Backend config resolution picks exact `repo_key` before `host/owner/*`
      globs, falls back to `repo-files` when `~/.config/capstan/backends.yaml`
      is absent or has no match, and raises a clear error on an unknown
      backend name.
- [ ] `RepoFilesBackend` reads plans and tickets, combines project-level and
      feature-level decisions in `read_doc(..., "decisions")`, updates
      `status:` in place without corrupting the rest of the ticket file, and
      creates features/tickets/docs deterministically in a temp repo.
- [ ] `python3 -m unittest discover -s tests -v` passes with system Python
      (no new third-party dependencies).
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Run on any OS with system Python (and inside `capstan-tools` if available):

```bash
python3 -m unittest discover -s tests -v
```

Verify both the new unit tests (`test_capstan_tickets.py`,
`test_capstan_backends.py`) and all existing Capstan tests pass unchanged.

## Results

Not started.
