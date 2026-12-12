---
id: "006"
status: planned
depends_on: ["004"]
blockers: []
os: any
workload: light
---

# 006 — `keel init` checks key files and pins the resolved commit

## Outcome

`keel init` accepts only real public keys for `--root-key` and `--agent-key`,
and never prints a non-public file's contents, even with `DEBUG=1`. It writes
the full commit hash it checked into both module `source` lines, so a fleet
never pins a moving name like `HEAD` or a branch.

## Scope

Included, in `keel/bin/keel` and `tests/test_keel_cli.py`. Keep both changes
small.

- **Key files:** before `read_public_key` reads a file, check that it holds
  exactly one OpenSSH public key. `ssh-keygen -l -f <file>` alone isn't enough,
  because it also accepts private keys. Reject anything else with a message
  naming the flag and the path, not the contents. The file's contents must not
  reach stdout, stderr, or the `DEBUG` xtrace when it's rejected. Keys picked
  from `ssh-add -L` are already public and need no change.
- **Ref:** `resolve_init_ref` resolves `--ref` (or `HEAD` when it's absent)
  with `git -C <checkout> rev-parse --verify <ref>^{commit}` and returns the
  full hash. The pushed-ref check and the rendered `?ref=` both use that hash.
  A ref Git can't resolve fails naming `--ref`, before anything is written.
- **Tests:** use real public keys generated with `ssh-keygen` in the init
  tests' fixtures, instead of strings that only look like keys. Add cases for
  each new refusal and for `--ref HEAD`.

Out of scope: anything else the final review noted (plan `-out` overrides,
`ssh_config` identities, `.gitignore` directories, dangling symlinks). No
README change beyond a word if the help text needs one.

## Dependencies and decisions

- Depends on 004.
- [D-024](../decisions.md#d-024--keel-init-writes-new-fleets-pinned-to-a-pushed-commit):
  the fleet names exactly the module code it runs.
- [D-025](../decisions.md#d-025--login-keys-are-public-key-files-in-the-fleet)
  and *Boundaries and trust*: `keel init` never touches private keys, and
  secrets never land in logs.
- From the first final review: `DEBUG=1 keel init --root-key <private file>`
  traced the file's contents before rejecting it, and a plain text file was
  copied into `keys/root/`. Also, `--ref HEAD` checked the local commit but
  wrote `?ref=HEAD`, which downloaded the remote's default branch.

## Acceptance criteria

- [ ] `--root-key` or `--agent-key` pointing at a private key or a plain text
      file fails naming the flag, writes nothing, and with `DEBUG=1` the
      combined output contains no line of that file.
- [ ] A real `ssh-keygen`-generated `.pub` file is accepted, and its line lands
      in `keys/<role>/<name>.pub` unchanged.
- [ ] `keel init --ref HEAD` (and `--ref <branch>`) writes that commit's full
      40-character hash in both `source` lines. An unresolvable `--ref` fails
      naming `--ref` and writes nothing.
- [ ] `shellcheck`/`shfmt` clean. `python3 -m unittest discover -s tests -v`
      passes under `umask 022` with real `jq` and `ssh-keygen` on `PATH`.

## Validation plan

- `shellcheck keel/bin/keel`; `shfmt -d keel/bin/keel`
- `umask 022; PATH=<keel-tools>/bin:$PATH python3 -m unittest discover -s tests -v </dev/null`

## Results

Not started.
