---
id: "002"
status: ready for review
depends_on: ["001"]
blockers: []
os: linux
workload: heavy
---

# 002 — `keel-onboard` stores a fleet token and Keel can fetch secrets

## Outcome

`keel-onboard <fleet directory>` takes a Bitwarden machine token through a
hidden prompt, stores it encrypted to my YubiKey on this machine only, and
proves it can fetch a secret. Later commands get a fleet's secrets with one call
and one touch, and a machine that isn't onboarded is told so.

## Scope

Included: the token file, the unlock-and-fetch library, `keel-onboard`, and the
"not onboarded" failure.

Left out: using the secrets for OpenTofu or Ansible, which tickets 003 and 005
do.

## Dependencies and decisions

Ticket 001. Read the design's "Secrets" section and
[D-006](../decisions.md#d-006--a-yubikey-encrypted-bitwarden-token-per-fleet-per-machine).
The YubiKey slot, touch, and PIN policy is an open question: choose touch
required on every decrypt, document the `age-plugin-yubikey` setup command in
`keel/README.md`, and record what you chose in Results.

## Implementation plan

1. `keel/lib/secrets.py` (proposed): token path
   `~/.config/keel/tokens/<fleet>.age`, directory mode 700 and file mode 600.
   Encrypt with `age` to the recipient named in `~/.config/keel/recipient`
   (proposed), which `keel-onboard` writes from `age-plugin-yubikey` on first
   use. Decrypt by running `age` with the plugin identity.
2. Fetch by running `bws` with the token in its environment and returning the
   named secrets from the fleet's project. The token and secret values never
   appear in argv, a file, a log line, or an exception message.
3. `keel-onboard`: check `pcscd` is running and a YubiKey is present, read the
   token without echo, encrypt, write, then decrypt and fetch one secret named
   in the fleet file to prove the round trip. Refuse to overwrite an existing
   token without `--replace`.
4. A shared "unlock" entry point for other commands that fails with
   `this machine isn't onboarded for <fleet>; run keel-onboard` when the token
   file is missing.

## Acceptance criteria

- [ ] With a software `age` identity standing in for the YubiKey and a stub
      `bws` on `PATH`, onboard writes the token file with mode 600, and unlock
      returns the stub's secrets.
- [ ] The token file contains no plaintext of the token, and nothing is written
      inside the fleet directory.
- [ ] A test fails if the token or a secret value appears in argv, stdout,
      stderr, or a raised error. Check argv by having the stubs record it.
- [ ] Unlock on a fleet with no token exits non-zero with the "not onboarded"
      message and does not prompt.
- [ ] A missing `pcscd` or absent YubiKey produces a message naming the fix.
- [ ] Formatter and linter clean, readable to a maintainer, one concern per
      commit.

## Validation plan

Unit tests with the real `age` binary from `keel-tools` and a software identity,
so real encryption and decryption run. `bws` is stubbed, which tests our
arguments and parsing only. Not covered, and to be listed in Results: a real
YubiKey touch, `pcscd`, and a real Bitwarden project.

## Results

**Build:** agent-node. Implementer maple/ergo; Ticket QA claude/claude-opus-5-5; Deslop maple/inkling-2-small (r1) and maple/deepseek-v4-1-flash (r2), both fresh (r2 followed a module rename and force-push). 2 QA rounds. QA passed 1b13ea6; squash-merged as b8f59ec.

**Checked:** 167 unit tests under umask 022 on Python 3.13 and 3.14, with the real `age` and a stub `bws`; a CI-like run (15 ran, 1 real-bws test skipped); `CI=true` without `age` fails instead of skipping. Probes: verify-before-store, atomic replace, no hang without a TTY, the temporary bws config at modes 600/700 with no token in it, no bws state directory written.

**QA findings fixed:**
- r1: onboard stored the token before proving the fetch (a bad token was saved, `--replace` destroyed a good one) and didn't strip input; getpass on /dev/tty hung tests; CI skipped every secrets test; `secrets.py` shadowed the stdlib module; an undocumented `~/.config/keel/identity` fallback; the `age-plugin-yubikey --list` failure named no fix; bws state writes were unchecked.

**Choices:** YubiKey policy: touch always, PIN once (`--touch-policy always --pin-policy once`), documented in `keel/README.md`. bws 2.1.0 writes `~/.config/bws/state/<token-id>` by default, so Keel runs bws with a temporary `BWS_CONFIG_FILE` that sets `state_opt_out=true` and carries `BWS_SERVER_URL`; the user's own bws config is left alone. Hamster skipped QA's Ctrl-C wording nit.

**Not covered:** a real YubiKey touch, `pcscd`, a real Bitwarden project, CI on GitHub. Known edge: bws config keys that need TOML quoting produce invalid TOML (fails closed; real keys don't need it).
