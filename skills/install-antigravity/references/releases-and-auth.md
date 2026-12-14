# Release and authentication notes

Observed 2026-11-27. Recheck first-party sources before relying on these details.

## Native distribution

Google's [Unix installer](https://antigravity.google/cli/install.sh) selected a
manifest from:

```text
https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/<platform>.json
```

The `linux_amd64` and `darwin_arm64` manifests contained `version`, `url`, and
hex-encoded `sha512` fields. Both resolved to 1.5.18 at inspection time.
Payloads were versioned tarballs under:

```text
https://storage.googleapis.com/antigravity-public/antigravity-cli/
```

The installer expected a member named `antigravity`, installed it as
`~/.local/bin/agy`, then invoked `agy install`. Its manifest did not carry a
signature. Check the corresponding
[GitHub release](https://github.com/google-antigravity/antigravity-cli/releases)
for additional size, SHA-256, signature, or attestation evidence; the Linux
and macOS GitHub asset names differed from their Cloud Storage filenames.
Do not assume those names imply identical bytes without checking.

For 1.5.18, both downloaded archives contained one regular executable named
`antigravity`; the Cloud Storage payloads matched the official GitHub sizes and
SHA-256 digests. GitHub attestation lookup returned 404 for both archive digests.
No Linux publisher signature was verified.

The macOS arm64 binary passed `codesign --verify --strict`, an Apple-anchored
requirement for Google LLC's team `EQHXZ8M8AV`, and `--check-notarization`.
`spctl --assess --type execute` instead reported that the code was valid but
did not seem to be an app. Record that standalone-CLI assessment accurately;
do not call it a successful app assessment or remove quarantine to suppress it.
Verify the selected future release rather than treating this observation as
permission to ignore another signature error.

The default CLI state/update root documented by Google was
`~/.gemini/antigravity-cli`. Check for existing state without reading tokens.
For manual updates, set `AGY_CLI_DISABLE_AUTO_UPDATE=true`. Do not disable
sandboxing or permission prompts as an installation workaround.

## Paseo authentication context

[Paseo's Antigravity guide](https://paseo.sh/docs/supported-providers/antigravity)
documented `agy acp` and required CLI 1.5.1 or later at inspection time.
This is a compatibility floor, not a recommendation to install that old version.

That guide described two credential contexts:

- Under SSH, `agy` reads a token file.
- Outside SSH, it uses the OS keyring.

A user who authenticates over SSH can therefore still have an unauthenticated
systemd or launchd provider. Diagnose using Paseo's Antigravity diagnostic report,
especially the executable, version, and **SSH session** fields. Do not inspect
credential-store contents to compare accounts.

If the user deliberately wants Paseo to use their SSH-terminal login, the guide
documents this provider-scoped configuration:

```json
{
  "agents": {
    "providers": {
      "antigravity": {
        "env": {
          "SSH_CONNECTION": "paseo"
        }
      }
    }
  }
}
```

Merge only the approved fields, run the supported Paseo reload, and have the
user refresh the provider catalog after login. This selects a credential-store
context; it does not forward workstation SSH credentials or create a network
session. Do not apply it globally, silently change existing sign-ins, or use
consumer OAuth for unattended scheduled work.

CLI 1.5.18 also advertised `agy acp --login`, an interactive terminal-only login
flow. Verify the current help before suggesting it; the operator, not the
installer, must complete that flow. ACP `initialize` succeeded without login on
Linux and macOS, but that did not establish account/model access.

The documented default Paseo permission mode was **Full access**. Installing the
CLI does not select that mode for a new task; have the user choose the intended
permission policy.
