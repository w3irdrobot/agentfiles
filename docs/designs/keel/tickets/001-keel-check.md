---
id: "001"
status: ready for review
depends_on: []
blockers: []
os: any
workload: heavy
---

# 001 — `keel-check` validates a fleet directory

## Outcome

I can write a fleet file and node files, run `keel-check <fleet directory>`, and
get either "ok" or a list of exactly what's wrong and where. Keel's commands and
pinned tools exist for every later ticket to build on.

## Scope

Included: the `keel/` layout, the command shim, the fleet and node schema, the
flake's Keel tools, linking Keel's commands, and an example fleet.

Left out: anything that touches a secret, a machine, or the network.

## Dependencies and decisions

None. Read the [design](../design.md), especially "What using it looks like"
and "Two repositories", and decisions
[D-002](../decisions.md#d-002--scripts-i-run-with-no-agent-in-the-loop),
[D-003](../decisions.md#d-003--one-private-fleet-repository-a-directory-per-fleet),
[D-013](../decisions.md#d-013--tools-come-from-nix-where-reasonable).

## Implementation plan

Follow how Capstan is laid out and linked; all paths below are proposed.

1. `keel/bin/keel-command` shim and a `keel/bin/keel-check` link to it, modeled
   on `capstan/bin/capstan-command`, running `keel/lib/cli.py` with the flake's
   Python.
2. `flake.nix`: add a `keel-tools` package with Python (PyYAML), OpenTofu,
   Ansible, ansible-lint, `bws`, `age`, `age-plugin-yubikey`, and `just`. Add
   every tool now so later tickets don't edit the flake. If `bws` is unfree in
   nixpkgs, allow that one package by name and say so in a comment.
3. `keel/lib/fleet.py`: load and validate `fleet.yaml` and `nodes/*.yaml` on
   plain data. Fleet file: Bitwarden project ID, secret names, SSH public keys
   for `root` and the execution user, defaults. Node file: `name`, `provider`
   (`aws`, `proxmox`, `adopt`), `os` (`fedora` only for created nodes), `role`,
   the provider's own block, `tools`, optional `kache` and `agentfiles`.
   `tools` accepts `codex`, `claude`, `agy`, `maple`, `paseo`.
4. Reject, with the file and field named: unknown keys, a missing provider
   block, a provider block for a different provider, a node name that doesn't
   match its file, duplicate names, a malformed SSH public key, anything that
   looks like a private key or token value, and `paseo` selected with no
   provider tool.
5. `link.py --keel` links `keel-*` into `~/.local/bin` the way `--capstan`
   does, and the CI link rehearsal covers it.
6. `keel/examples/fleet/` with a fleet file and one node file per provider, and
   a short `keel/README.md` describing `keel-check`.

## Acceptance criteria

- [ ] `keel-check keel/examples/fleet` exits 0.
- [ ] Each rejection in step 4 has a test that shows the message names the file
      and field, and `keel-check` exits non-zero.
- [ ] `nix build .#keel-tools` succeeds and the result has `tofu`, `ansible`,
      `bws`, `age`, and `age-plugin-yubikey` on its `bin`.
- [ ] `./link.py --home <scratch> --tools codex --keel` links every `keel-*`
      command except the shim, and a second run changes nothing.
- [ ] Existing Capstan tests and the CI link rehearsal still pass.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

`python3 -m unittest discover -s tests -v`, `nix build .#keel-tools`, and
`keel-check` run through the linked command, not by calling the module.

## Results

**Build:** agent-node (x86_64 Linux). Implementer maple/inkling-2-small; Ticket QA codex/gpt-6.2-sol; Deslop maple/glm-5-3-flash, codex/gpt-6-luna, maple/ergo, maple/ergo. 4 QA rounds; the 4th was approved by Alex and limited to his three rulings. History was rewritten every round, so each round got a fresh Deslop pass; none was carried. QA passed 4c3ae2c; squash-merged to feat/keel as 72397c0.

**Checked:** 152 unit tests under umask 022; `nix build .#keel-tools` on x86_64; the linked `keel-check keel/examples/fleet`; the link rehearsal and its no-change second run; nixfmt, shfmt, shellcheck. QA probed every rejection category through the CLI (nonzero exit, file and field on one stderr line) and probed for token values leaking into diagnostics.

**QA findings fixed:**
- r1: token-shaped values passed or were echoed in diagnostics; an ed25519 key with a multiword comment was rejected; a null `adopt:` on an aws node passed; CLI tests didn't assert exit code and file/field; nixfmt failed.
- r2: tokens echoed through composite values and YAML parser errors; weak CLI asserts and a shared fixture directory.
- r3: a multi-line `ssh_keys` value passed; the duplicate-name and YAML-leak tests didn't test what they claimed.

**Choices:** After r3 Alex chose "stop and talk" and ruled: one SSH key per role, so multi-line values are rejected; a test that doesn't test gets fixed; the YAML leak test uses the tag fixture that actually leaked. Hamster pushed back on two r1 findings: the truncated-RSA-body probe (hand-crafted, not a real input) and the `[name]` key traceback (fails closed). Schema calls: proxmox block `node`/`storage`/`cores`/`memory_mb`/`root_gb`/`data_gb`; adopt `address`/`user`; defaults `os`/`role`/`tools`.

**Environment:** on agent-node, `tests/test_cargo_metrics` and `tests/test_node_cleanup` fail under umask 0077 and pass under 022. They predate Keel, and every ticket's suite runs below use umask 022 for that reason.

**Not covered:** a darwin build of keel-tools during this ticket; CI on GitHub.
