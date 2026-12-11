---
id: "004"
status: planned
depends_on: ["001", "002", "003"]
blockers: []
os: any
workload: heavy
---

# 004 — `keel init` writes a new fleet from a pinned template

## Outcome

In an empty directory the user runs `keel init`, answers a few prompts (or
passes flags), and gets a ready fleet: module sources pinned to a pushed
agentfiles commit, `terraform.tfvars`, their root and agent keys under `keys/`,
a `.gitignore`, and `tofu init` already run. The next step is `keel plan
--bootstrap-ssh`.

## Scope

Included:

- **Template** `keel/templates/aws-fleet/` (proposed), replacing
  `keel/examples/aws-fleet/` (delete it):
  - `variables.tf`: `fleet_name` (lowercase letters, digits, `-`, starting
    with a letter, validated), `aws_region` (default `us-east-2`),
    `instance_type` (default `t3.medium`), `bootstrap_ssh_cidr` (default
    `null`).
  - `main.tf`: provider with `default_tags` `keel:fleet = var.fleet_name` and
    `keel:managed-by = "keel"`; `module "network"` named `var.fleet_name`;
    `module "node_1"` named `"${var.fleet_name}-1"`; key lists read from
    `keys/root/*.pub` and `keys/agent/*.pub` with `fileset`, sorted and
    whitespace-trimmed, passed as `root_ssh_public_keys` and
    `exec_ssh_public_keys` (module variables from 002). Module `source` lines
    are `git::https://github.com/w3irdrobot/agentfiles.git//keel/tofu/modules/<module>?ref=@KEEL_REF@`;
    `keel init` replaces the placeholder.
  - `outputs.tf`: `nodes` keyed by `"${var.fleet_name}-1"` with the six fields
    `keel ssh` and later Ansible read.
  - `versions.tf` as today.
- **`keel init` scaffolding** in `keel/bin/keel`, when the fleet directory (the
  current one or `--fleet`, created if missing) has no `*.tf` files (D-024):
  - Values, each from its flag or else a prompt with the default shown:
    `--name` (default: the directory's basename), `--region`,
    `--instance-type`, `--key-name` (default: the login name, lowercased),
    `--root-key <file>`, `--agent-key <file>`. Key prompts list `ssh-add -L`
    lines numbered and take a number; root and agent may be the same key.
    Validate the fleet and key names against the rules above.
  - Prompt only when stdin is a terminal. Otherwise use the defaults and fail,
    naming the flag, for any key not given.
  - The ref is `--ref <commit>` or `git -C <agentfiles checkout> rev-parse
    HEAD`. Refuse (before writing anything) when
    `git -C <checkout> branch -r --contains <ref>` is empty, saying to push
    first.
  - Write the four `.tf` files with the ref filled in, `terraform.tfvars`
    (`fleet_name`, `aws_region`, `instance_type`),
    `keys/root/<key-name>.pub`, `keys/agent/<key-name>.pub`, and `.gitignore`
    lines `.terraform/` and `tfplan` (append missing lines to an existing
    `.gitignore`). Refuse before writing anything if any other target file
    already exists.
  - Then run `tofu -chdir=<fleet> init [args after --]`.
  - With `*.tf` files present, `keel init` just runs `tofu init` as today; the
    scaffolding flags are then a usage error.
- **Tests** in `tests/test_keel_cli.py` with stub `tofu`, `ssh-add`, and a
  temporary Git repository standing in for the agentfiles checkout (or a
  `--ref` plus a stubbed `git`), covering flags-only runs, prompted runs (drive
  them through a pseudo-terminal, e.g. Python's `pty`), refusals, and the
  rendered files. Move the example-fleet contract tests to the template: the
  `nodes` output still carries every field `keel ssh` reads.

Out of scope: `keel ssh` key handling (003), README (005), migrating existing
fleets, any AWS calls.

## Dependencies and decisions

- Depends on 001 (CLI parsing, `--fleet`), 002 (module variable names), and 003
  (same file).
- [Keel design](../design.md), *Writing a new fleet with `keel init`* and
  *Creating an AWS node*.
- [D-024](../decisions.md#d-024--keel-init-writes-new-fleets-pinned-to-a-pushed-commit),
  [D-025](../decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet),
  [D-026](../decisions.md#d-026--one-fleet-name-drives-node-names-and-tags),
  [D-018](../decisions.md#d-018--fleet-and-node-definitions-stay-in-opentofu-tf-files).
- Trust: fleet files and the operator are trusted (D-020); `keel init` reads
  only public keys and never a private key.

## Implementation plan

1. Create `keel/templates/aws-fleet/` from the old example; delete
   `keel/examples/aws-fleet/`.
2. Add scaffolding functions to `keel/bin/keel` (value collection, ref check,
   rendering, writing), keeping `main` thin.
3. Tests, then update `usage` for the new `init` flags.

## Acceptance criteria

- [ ] `keel init --name personal --root-key r.pub --agent-key a.pub --key-name
      alex --ref <commit>` in an empty directory, with no terminal, writes
      `main.tf` (both sources at `?ref=<commit>`), `variables.tf`,
      `outputs.tf`, `versions.tf`, `terraform.tfvars` (`fleet_name =
      "personal"`, default region and instance type), `keys/root/alex.pub`,
      `keys/agent/alex.pub`, and `.gitignore` with `.terraform/` and `tfplan`,
      then calls `tofu -chdir=<dir> init`.
- [ ] Without `--root-key` and with no terminal it fails naming
      `--root-key` and writes nothing.
- [ ] Through a pseudo-terminal, pressing Enter at the text prompts takes the
      defaults, and choosing numbers from a stubbed `ssh-add -L` list writes
      those exact key lines.
- [ ] A ref no remote-tracking branch contains is refused before anything is
      written; an existing `main.tf` or `terraform.tfvars` is refused; an
      existing `.gitignore` gets only the missing lines appended.
- [ ] A bad fleet name (e.g. `Personal`, `1abc`) or key name is rejected.
- [ ] In a directory that already has `.tf` files, `keel init` runs only `tofu
      init`; passing `--name` there is a usage error.
- [ ] The rendered fleet, with sources pointed at the local modules, passes
      `tofu init -backend=false && tofu validate` in a temporary directory
      with the pinned tofu and a sample key in each `keys/` folder.
- [ ] `shellcheck`/`shfmt` clean; `tofu fmt -check -recursive keel/templates`
      passes on the template; `python3 -m unittest discover -s tests -v`
      passes under `umask 022` with real `jq` on `PATH`.

## Validation plan

- `shellcheck keel/bin/keel`; `shfmt -d keel/bin/keel`
- `tofu fmt -check -recursive keel/templates` (placeholder lines are plain
  strings, so they format), using `tofu` from `nix build .#keel-tools`.
- Render a fleet into a temporary directory, rewrite its two sources to the
  absolute local `keel/tofu/modules/...` paths, add sample keys, and run `tofu
  init -backend=false && tofu validate`. Leave no `.terraform` in the repo.
- `umask 022; PATH=<keel-tools>/bin:$PATH python3 -m unittest discover -s tests -v`

## Results

Not started.
