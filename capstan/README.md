# Capstan commands

Each `capstan-*` command gets one line, in the order a feature uses them.
See the [Capstan design](../docs/designs/capstan/design.md) for how they fit
together.

## Setup

- `capstan-sync` — update this node for Capstan: build the pinned tools and
  relink what this checkout provides; `--pull` fast-forwards the checkout first.
- `capstan-host-add` — tag a host for Capstan; prompt for its tags and save
  them once you confirm.

## Planning

- `capstan-plan` — validate a ticket plan and list the tickets available to start.
- `capstan-handoff` — start Hamster in this Paseo workspace, untracked by the caller.

## Running

- `capstan-status` — show hosts, heavy slots, and Capstan agents.
- `capstan-match` — pick a host for one heavy job.
- `capstan-model` — pick a model for a Capstan role on a host.
- `capstan-dispatch` — start a worker for a ticket on its host and in its workspace.
- `capstan-gate` — record the commit a Deslop or QA pass approved, for `capstan-merge`.
- `capstan-guard` — refuse a push if gitleaks finds a likely secret.
- `capstan-merge` — land a passed ticket on its feature branch.

## Finishing

- `capstan-cleanup` — tear down a feature after its PR merges; keep and report
  anything unsafe.

## Helper

- `capstan-paseo` — Capstan's only Paseo client; it handles Paseo calls and
  prints JSON.

`capstan-sync` is `link.py` under another name; the rest are shims in
`capstan/bin/` linked into `~/.local/bin`.
