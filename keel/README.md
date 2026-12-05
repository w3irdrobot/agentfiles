# Keel

Keel stands up coding nodes: create the machine, install the same tools on it
every time, and say what's left to log into. It's built in stages; see
[the design](../docs/designs/keel/design.md). Today it ships `keel-check`, the
validator later commands build on.

## keel-check

```sh
keel-check <fleet directory>
```

Reads `fleet.yaml` and `nodes/*.yaml` in the directory, checks them, and prints
either `ok` or one line per problem naming the file and field. Exits 0 when the
fleet is valid, 1 otherwise. Nothing is touched, installed, or contacted; this
is a pure check.

A fleet directory looks like this (see [examples/fleet](examples/fleet)):

```text
fleet/
  fleet.yaml        # Bitwarden project, secret names, SSH public keys, defaults
  nodes/
    builder-1.yaml  # one file per node
```

`fleet.yaml`:

```yaml
project_id: 3f6f0b1a-3b4c-4f5e-9a8b-0c1d2e3f4a5b   # Bitwarden Secrets Manager project
secrets:                                           # names only, never values
  - github-token
ssh_keys:                          # OpenSSH public keys, one per role
  root: ssh-ed25519 AAAA... root@example
  execution: ssh-ed25519 AAAA... user@example
defaults:                          # optional; fills in os, role, tools on nodes
  role: builder
```

A node file picks a provider (`aws`, `proxmox`, or `adopt` for an existing
machine), the provider's own block, and the tools to install:

```yaml
name: builder-1                    # must match the file name
provider: aws                      # aws | proxmox | adopt
os: fedora                         # required for created nodes; only fedora for now
role: builder
aws:
  region: us-east-2
  instance_type: c7i.4xlarge
  root_gb: 40
  data_gb: 500
tools: [codex, claude, agy, maple, paseo]
kache:                             # optional
  bucket: example-build-cache
  region: us-east-2
agentfiles:                        # optional
  pull_timer: true
```

Rules worth knowing:

- Unknown keys are rejected everywhere, as are a missing provider block and a
  provider block for a different provider.
- `tools` accepts `codex`, `claude`, `agy`, `maple`, `paseo`. `paseo` needs at
  least one of the other four.
- Values that look like private keys or tokens are refused; secrets live in
  Bitwarden and reach Keel by name, never by value.
- Node names must match their file name and be unique; SSH key material is
  parsed, not just eyeballed.

## Running it

`keel-check` runs with the Python from Keel's pinned tools:

```sh
nix build .#keel-tools --out-link ~/.local/state/keel/tools
```

`./link.py --keel` links `keel-check` into `~/.local/bin` (the `keel-command`
shim itself is not linked). Set `KEEL_TOOLS` to use a different tools build.
