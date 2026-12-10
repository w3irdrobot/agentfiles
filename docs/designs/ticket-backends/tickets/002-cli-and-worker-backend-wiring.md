---
id: "002"
status: planned
depends_on: ["001"]
blockers: []
os: any
workload: light
---

# 002 — Wire Capstan CLI commands and worker prompts through backends and add `capstan-ticket`

## Outcome

`capstan-plan`, `capstan-dispatch`, `capstan-merge`, and `capstan-handoff` all
resolve the active backend uniformly via `--repo` and `--feature` (keeping
positional `<dir>`, `--tickets`, and `--docs` working as `repo-files`
overrides), `dispatch.worker_prompt()` renders backend-provided read
instructions, and the new `capstan-ticket` CLI exposes deterministic read and
write commands across backends.

## Scope

Included:

- Add `capstan/bin/capstan-ticket` symlink pointing to `capstan-command` so
  `link.py` / `capstan-sync` installs it on every fleet host automatically.
- Update `capstan/lib/dispatch.py`:
  - Update `worker_prompt()` to accept backend-supplied read instruction lines
    (preserving exact existing output for `repo-files` when given a single
    repo-relative document path).
- Update `capstan/lib/cli.py`:
  - `capstan-plan`: accept either positional `<directory>` (legacy `repo-files`)
    or `--feature <feature> [--repo <path>]` resolved through the backend.
  - `capstan-dispatch` and `capstan-merge`: make `--tickets` optional; resolve
    through the backend from `--repo` + `<feature>` when omitted, and call
    `backend.prepare_worker(...)` during dispatch.
  - `capstan-handoff`: make `--docs` optional; resolve `backend.docs_ref(...)`
    and include whether the feature retires in-repo in `hamster_prompt()`.
  - Add `capstan-ticket` command with subcommands:
    - `list` (`--feature`, `--repo`, `--json`)
    - `show <id>` (`--feature`, `--repo`, `--check` for pre-flight verification)
    - `doc <design|decisions>` (`--feature`, `--repo`)
    - `projects` (`--repo`, `--json`)
    - `status <id> <status>` (`--feature`, `--repo`)
    - `close` (`--feature`, `--repo`)
    - `feature-create` (`--feature`, `--title`, `--repo`, `--body-file`)
    - `ticket-create` (`--feature`, `--id`, `--title`, `--repo`, `--depends-on`,
      `--blocker`, `--os`, `--workload`, `--preserve-commits`, `--body-file`)
    - `ticket-update` (`--feature`, `--id`, `--repo`, updatable fields/body)
    - `doc-set <design|decisions>` (`--feature`, `--repo`, `--file` / stdin)
- Tests in `tests/test_capstan_dispatch.py`, `tests/test_capstan_handoff.py`,
  `tests/test_capstan_merge.py`, and new `tests/test_capstan_ticket_cli.py`.

Out of scope:

- `anytype` backend implementation and `init-space` / `init-project` (ticket 003).
- Skill, role brief, and README updates (ticket 004).

## Dependencies and decisions

- Depends on `001`.
- [design.md](../design.md)
- [D-001](../decisions.md#d-001--built-in-backends-with-repo-files-as-implicit-default)
- [D-003](../decisions.md#d-003--workers-pull-from-local-anytype-cli-via-capstan-ticket)
- [D-008](../decisions.md#d-008--return-project-and-feature-decisions-together)
- [D-009](../decisions.md#d-009--deterministic-capstan-ticket-write-subcommands)

## Implementation plan

1. Create symlink `capstan/bin/capstan-ticket -> capstan-command`.
2. Update `dispatch.worker_prompt()` in `capstan/lib/dispatch.py` to accept a
   list of read instruction lines from the backend (keeping compatibility with
   existing tests or updating tests cleanly).
3. Update `capstan/lib/cli.py`:
   - Replace direct `ticket_files.read_documents` calls in `plan` and
     `find_ticket` with `backends.resolve_backend(...)`.
   - Call `backend.prepare_worker(host, key, args.feature, ticket, placement)`
     in `dispatch_worker()` after placement is known and before `fleet.paseo("launch", ...)`.
   - Make `--tickets` optional on `dispatch_worker` and `merge`, `--docs`
     optional on `handoff`, and `<directory>` optional on `plan` when
     `--feature` is provided.
   - Register `capstan-ticket` in `COMMANDS` and implement its subcommands
     against the backend interface.
4. Add unit tests in `tests/test_capstan_ticket_cli.py` (proposed) covering
   every `capstan-ticket` subcommand against `RepoFilesBackend` and a stub
   external backend (verifying `retires_in_repo=False`, `prepare_worker`
   prompt lines, and backwards compatibility of `--tickets` / `<directory>`),
   and update existing CLI tests as needed.
5. Verify `link.py` rehearsal still links `capstan-ticket` cleanly.

## Acceptance criteria

- [ ] `capstan-plan --feature <f> --repo <r>`, `capstan-dispatch`,
      `capstan-merge`, and `capstan-handoff` all resolve the backend uniformly
      from config when `--tickets` / `--docs` are omitted, and existing
      positional `<dir>` / `--tickets <dir>` / `--docs <dir>` invocations
      continue to work as `repo-files`.
- [ ] `capstan-dispatch` invokes `backend.prepare_worker(...)` and puts its
      returned read lines into `## This job` instead of hardcoding a
      repo-relative path.
- [ ] `capstan-ticket` exposes deterministic read and write subcommands
      (`list`, `show`, `doc`, `projects`, `status`, `close`, `feature-create`,
      `ticket-create`, `ticket-update`, `doc-set`), with `show --check`
      exiting non-zero when a ticket is missing and `doc decisions` printing
      both project-level and feature-level decisions when present.
- [ ] `capstan/bin/capstan-ticket` is a symlink to `capstan-command` and the
      CI link rehearsal (`./link.py --home <tmp> ... --capstan`) links it cleanly.
- [ ] `python3 -m unittest discover -s tests -v` passes with system Python.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

```bash
python3 -m unittest discover -s tests -v
link_home="$(mktemp -d)"
./link.py --home "$link_home" --tools maple,codex,claude,opencode,antigravity --capstan
test "$link_home/.local/bin/capstan-ticket" -ef capstan/bin/capstan-ticket
rm -rf "$link_home"
```

## Results

Not started.
