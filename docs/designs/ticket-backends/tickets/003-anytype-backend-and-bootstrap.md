---
id: "003"
status: planned
depends_on: ["002"]
blockers:
  - "Alex needs to install and authenticate anytype-cli on agent-node (running on 127.0.0.1:31012 with a test Space and ~/.config/capstan/anytype.yaml) so the adapter and fixtures are verified against the live local API"
os: linux
workload: light
---

# 003 — Implement `anytype` backend, Space bootstrap, and worker pre-flight check

## Outcome

Repositories configured with `backend: anytype` in `~/.config/capstan/backends.yaml`
store and manage their Projects, Features (designs), Decisions, and Tickets in
an end-to-end encrypted Anytype Space via the local `anytype-cli` HTTP API,
including idempotent Space/Project bootstrap (`init-space`, `init-project`),
deterministic CLI reads and writes, and a worker-host pre-flight sync check.

## Scope

Included:

- Add `ANYTYPE_CONFIG_PATH` (`~/.config/capstan/anytype.yaml`) and
  `load_anytype_config()` to `capstan/lib/fleet.py` (never logging API keys).
- Implement `AnytypeBackend` in `capstan/lib/backends/anytype.py` using Python
  stdlib `urllib.request` + `json` (zero new Nix/pip dependencies):
  - Space lookup by name -> `space_id`, Project lookup by `repo_key` (or
    explicit `project` config override), Feature lookup by `slug`.
  - Schema mapping per [D-004](../decisions.md#d-004--anytype-space-schema):
    `capstan_project`, `capstan_feature` (design doc in `markdown` body),
    `capstan_decisions` (feature + project decisions), `capstan_ticket`
    (`ticket_id`, `project`, `feature`, `status`, `depends_on` object
    relations, `blockers` newline-separated text, `os`, `workload`,
    `preserve_commits`, Markdown body).
  - Full `TicketBackend` implementation (`read_plan`, `read_ticket`,
    `read_doc`, `set_status`, `close_feature`, `feature_create`,
    `ticket_create`, `ticket_update`, `doc_set`, `list_projects`, `docs_ref`)
    with `retires_in_repo = False`.
  - `init_space()` (idempotently creates the four Types, Properties, and
    Select tags in the Space) and `init_project()` (idempotently creates a
    `capstan_project` object with `repo_key`).
  - `prepare_worker()`: runs a bounded pre-flight check on the matched worker
    host (`capstan-ticket show <id> --feature <feature> --check`, or
    `capstan-ticket list --feature <feature>` for feature checks, retrying
    briefly up to ~15s for fresh CRDT sync) and fails closed with a clear
    actionable error if unreachable or missing ([D-006](../decisions.md#d-006--assume-worker-access-and-fail-closed));
    returns concise `capstan-ticket show` / `doc` read lines ([D-003](../decisions.md#d-003--workers-pull-from-local-anytype-cli-via-capstan-ticket)).
- Register `anytype` in `capstan/lib/backends/__init__.py` and expose
  `capstan-ticket init-space` and `capstan-ticket init-project` in
  `capstan/lib/cli.py`.
- Live verification against the real `anytype-cli` test Space on `agent-node`:
  confirm exact v2 API request/response payloads ([D-010](../decisions.md#d-010--use-the-v2-http-api-for-space-scoped-keys)), capture sanitized fixtures
  from real `anytype-cli` responses for `tests/test_capstan_anytype.py`, and
  clean up test objects created in the test Space.

Out of scope:

- Self-hosting `any-sync` ([D-005](../decisions.md#d-005--start-on-anytypes-hosted-e2ee-sync-network)).
- Linear or Shortcut adapters.
- Updating skills, role briefs, and docs (ticket 004).

## Dependencies and decisions

- Depends on `002`.
- Blocked until Alex installs and authenticates `anytype-cli` on `agent-node`
  with a test Space and `~/.config/capstan/anytype.yaml`.
- [design.md](../design.md)
- [D-002](../decisions.md#d-002--use-anytype-as-the-centralized-e2ee-backend)
- [D-003](../decisions.md#d-003--workers-pull-from-local-anytype-cli-via-capstan-ticket)
- [D-004](../decisions.md#d-004--anytype-space-schema)
- [D-005](../decisions.md#d-005--start-on-anytypes-hosted-e2ee-sync-network)
- [D-006](../decisions.md#d-006--assume-worker-access-and-fail-closed)

## Implementation plan

1. Verify live `anytype-cli` v2 API endpoints against the test Space on
   `agent-node` (`GET /v2/spaces`, using `/docs/openapi.json`, type/property/tag creation, object create,
   `PATCH`, `GET` markdown body, `objects` relations, `select` tag keys,
   query filtering) and record any schema/header specifics.
2. Add `ANYTYPE_CONFIG_PATH` and `load_anytype_config()` to
   `capstan/lib/fleet.py`, raising a clear error when config or a Space's API
   key is missing and never including API keys in error messages.
3. Implement `capstan/lib/backends/anytype.py` (proposed) with a small stdlib
   HTTP client, schema bootstrap (`init_space`, `init_project`), CRUD/query
   methods, and `prepare_worker()` with bounded pre-flight retry.
4. Register `anytype` in `capstan/lib/backends/__init__.py` and wire
   `init-space` and `init-project` into `capstan-ticket` in
   `capstan/lib/cli.py`.
5. Build `tests/test_capstan_anytype.py` (proposed) using fixtures generated
   from real `anytype-cli` responses against a local `http.server` stub,
   covering schema bootstrap idempotency, plan validation (`depends_on` object
   ID <-> `ticket_id` mapping, `blockers` lines), combined project + feature
   decisions, status updates, feature close-out, missing Space/key errors, and
   `prepare_worker()` retry + fail-closed behavior.
6. Run an end-to-end smoke check against the real `anytype-cli` test Space on
   `agent-node` (`init-space` twice to verify idempotency, `init-project`,
   `feature-create`, `doc-set`, `ticket-create` with `depends_on`, `capstan-plan`,
   `show`, `doc decisions`, `status`, `close`) and clean up the test Space
   entries afterward.

## Acceptance criteria

- [ ] `capstan-ticket init-space --space <test-space>` is idempotent and
      bootstraps `capstan_project`, `capstan_feature`, `capstan_decisions`,
      and `capstan_ticket` with all required properties and select tags against
      the live `anytype-cli` test Space.
- [ ] Full round-trip works against the live `anytype-cli` test Space:
      `init-project` -> `feature-create` -> `doc-set` -> `ticket-create` (with
      `depends_on` and `blockers`) -> `capstan-plan` -> `capstan-ticket show`
      -> `capstan-ticket doc decisions` (returning project + feature decisions)
      -> `capstan-ticket status` -> `capstan-ticket close`.
- [ ] `prepare_worker()` verifies ticket visibility on the worker host with a
      short bounded retry, fails closed with a clear non-secret error if
      unreachable/missing, and returns concise `capstan-ticket` read commands.
- [ ] API keys are never printed to stdout, stderr, prompts, or state files.
- [ ] `tests/test_capstan_anytype.py` runs offline with system Python using
      fixtures captured from real `anytype-cli` responses, and
      `python3 -m unittest discover -s tests -v` passes completely.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Offline unit suite (any OS, system Python):

```bash
python3 -m unittest discover -s tests -v
```

Live smoke check on `agent-node` (Linux, against the configured test Space in
`~/.config/capstan/anytype.yaml`):

- Run `capstan-ticket init-space` twice and verify no duplicate types/properties.
- Run the full create -> plan -> show -> doc -> status -> close round-trip in a
  temporary scratch repo pointing to the test Space, verify Markdown bodies and
  `depends_on` relations round-trip cleanly, then remove the scratch repo.

## Results

Not started.
