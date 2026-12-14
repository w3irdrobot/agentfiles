---
name: install-antigravity
description: Install, update, and verify Google's Antigravity CLI (agy) on an existing Linux or macOS node. Covers native release verification, interactive authentication, self-update policy, and Paseo ACP discovery. Use for agy setup or troubleshooting its installation and login context; not the Antigravity desktop app, IDE, Python SDK, node provisioning, or automatic account migration.
---

# Install Antigravity CLI

Read [the execution-node contract](../provision-execution-node/references/node-contract.md).
Keep the host's existing OS and provider accounts.

## Resolve the installation

Confirm target/user/home, OS/libc/architecture, exact version or latest-stable
policy, install path, authentication method, and intended consumers. Inspect
existing binaries, links, state directories, service PATHs, and active work.
An existing install is an update: preserve its configuration and obtain approval
before interrupting it. Do not install the desktop app or a Node toolchain.

Use these first-party sources:

- [CLI quickstart](https://antigravity.google/docs/getting-started?tab=cli)
- [Official installer](https://antigravity.google/cli/install.sh)
- [CLI releases](https://github.com/google-antigravity/antigravity-cli/releases)
- [Authentication](https://antigravity.google/docs/install?tab=cli)
- [Troubleshooting](https://antigravity.google/docs/cli/troubleshooting/)

Read [release and authentication notes](references/releases-and-auth.md) before
downloading or configuring a daemon. They describe observed formats, not a
permanent release pin.

## Verify and install

1. Read the current official installer without executing it. Resolve the selected
   platform manifest and pin its exact version, artifact URL, and checksum.
   The reviewed installer used `linux_amd64` for Linux x86-64/glibc and
   `darwin_arm64` for Apple Silicon; do not infer these for another target.
2. Download into private staging outside repositories. Verify the manifest's
   SHA-512 before extraction; check size and SHA-256 against the corresponding
   official GitHub asset when available. Look for publisher signatures or build
   attestations and verify them when offered. State what was unavailable; an
   HTTPS checksum is not an independent signature.
3. Inspect archive names, entry types, links, permissions, and expanded size.
   Extract only the expected native executable. Verify its architecture. On
   macOS verify its code signature, publisher, and applicable Gatekeeper
   assessment before execution. Do not strip signatures, remove quarantine,
   disable Gatekeeper, or change keychain policy to clear an installation error.
4. Prefer a versioned user-owned installation with a launcher on the existing
   user PATH. Refuse conflicting paths. Keep the old binary and non-secret
   provenance for updates. Do not silently edit shell startup files or run
   `agy install`, which can change shell integration.
5. For a manually managed installation, disable background self-updates with
   `AGY_CLI_DISABLE_AUTO_UPDATE=true` in its launcher and verify the installed
   version. Keep the signed/checksummed executable unmodified. Do not rerun the
   first-install bootstrap over an existing binary or delete a live updater
   lock.

The vendor bootstrap has cleared macOS quarantine and handed off to
`agy install`. Do not blindly execute it just because the docs use
`curl | bash`; choose and review those effects separately.

## Authenticate and connect consumers

Have the user launch `agy` in their own terminal, in an agreed directory, and
complete setup, workspace trust, sign-in, terms, and data-use choices. Never
capture login URLs, codes, tokens, or credential-store contents. Do not
automatically accept customization imports or change telemetry preferences.

For personal Google sign-in, check the SSH-versus-keyring distinction in the
reference. A successful SSH login does not establish authentication for a
systemd or launchd consumer. Do not copy credentials, unlock a keychain, invent
an SSH session globally, or switch accounts to work around this.

For Paseo, use its current
[Antigravity guide](https://paseo.sh/docs/supported-providers/antigravity).
The built-in adapter runs `agy acp`; preserve `acp` in any command override.
Verify the daemon's actual executable lookup and authentication context.
If a provider-specific environment override is needed, show it and get approval
before editing `~/.paseo/config.json`; preserve unrelated settings. Prefer a
supported reload over a restart, and never interrupt active agents for discovery.
Review the permission mode with the user: the documented adapter default has
been **Full access**, not approval-on-every-action.

Consumer OAuth is for interactive personal use. For unattended or scheduled
runs, follow the current supported API-key or agent-platform authentication
path only when selected; that may have separate billing.

## Acceptance

- Verify exact version, native architecture, ownership, launcher path, and
  disabled self-update policy in a fresh login.
- Run `agy --help` and `agy acp --help`; when practical, exercise ACP
  initialization without creating a session or requesting inference.
- After user login, check account/model availability in the intended consumer's
  authentication context without displaying credentials. Distinguish binary
  discovery, ACP startup, authentication, and real tool execution.
- Only with approval, run a bounded tool-use task in disposable scratch and
  verify its working directory. Explain provider allowance/cost first.
- Report pending login, discovery, or execution checks plainly. Creating this
  skill does not authorize deploying shared configuration or restarting hosts.
