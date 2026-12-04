# Capstan CLI polish

Two small conveniences for running Capstan by hand, and Capstan's first
end-to-end trial (ticket 005 of the [Capstan design](../capstan/design.md)).

Status: proposed.

## The problem

`capstan-status` lists every Capstan agent on every host, across all features.
With two Hamsters running, finding one feature's workers means reading past the
other's. And there's no single page listing the `capstan-*` commands and what
each is for; you have to read `cli.py` or the design.

## What using it looks like

```bash
capstan-status --feature cli-polish          # only this feature's agents
capstan-status --feature cli-polish --json   # same filter, JSON output
```

Hosts are still listed in full, since slots are shared across features.

`capstan/README.md` gets a short command reference: one line per command, the
order Hamster uses them in, and a link to the design.

## The approach

- `status()` in `capstan/lib/cli.py` takes `--feature` and keeps agents whose
  `capstan.feature` label matches, in both text and JSON output. Unknown
  features just list no agents.
- `capstan/README.md` is new, docs only.

The two don't touch the same files, so they can be built in parallel.

## Supporting documents

- [Ticket plan](tickets/README.md)
