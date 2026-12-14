---
name: configure-node-git
description: Configure an execution user's Git identity, GitHub CLI authentication, Git transport, and optional SSH commit signing on a coding node. Use when preparing repository access and signed commits for agents. Does not copy workstation credentials, create repositories, push commits, or provision a node.
---

# Configure Git on an execution node

Read [the execution-node contract](../provision-execution-node/references/node-contract.md).

## Resolve inputs

Ask for missing target/user, Git hosting account/host, exact author name/email,
Git transport (HTTPS/SSH), and commit-signing policy. If SSH signing is wanted,
ask whether to create a node-local key or use an already configured signer, its
path, and passphrase/unlock expectations for unattended agents. Do not infer
identity from the workstation or confuse SSH Git authentication with signing.

For new GitHub node access, use HTTPS with a separate, node-specific personal
access token (PAT), not a copied workstation credential or the default browser
OAuth flow. Confirm the account, repositories, required operations, and token
expiration. Prefer a fine-grained PAT with only the necessary repository
permissions. If the required workflow needs a classic PAT, explain the limitation
and obtain approval for its scopes instead of silently broadening access.

## Setup

1. Inspect installed Git/gh, effective configuration origins, and existing auth
   status without printing credentials or private config contents. Preserve local
   overrides. Obtain approval to install missing packages and change config.
   On Debian execution nodes, install or update `gh` from GitHub's verified upstream
   release `.deb`, not the Debian repository version. Follow the runtime skill's
   [GitHub CLI installation reference](../configure-node-runtime/references/github-cli.md).
   Inspect and reuse suitable existing installations; do not silently upgrade an
   existing binary or rerun authentication just because Git setup was selected.
2. Have the user create the node's GitHub PAT and enter it privately on that node.
   Never ask for it in chat, create it through an agent-controlled browser, or put
   it in command arguments, shell history, or tracked files. Use the installed
   GitHub CLI's supported token-authentication method; its default `gh auth login`
   browser flow creates an OAuth credential, not the requested PAT.
   `gh auth login --with-token` reads a token from stdin; GitHub recommends
   scoped `GH_TOKEN` injection for fine-grained PATs. Choose the storage/injection
   mechanism explicitly, verify it works from the actual agent service, and do
   not export tokens broadly into shell profiles. Prefer the OS credential
   store and stop if a stored-login flow would fall back to plaintext.
   Configure the agreed HTTPS credential helper and verify both Git and `gh`;
   success in one does not prove the other. For non-GitHub hosts, follow the
   agreed authentication method. Do not import browser stores or copy keys.
3. Set only the agreed identity/transport settings. For SSH signing, use
   `gpg.format=ssh`, the approved signing key, and `commit.gpgsign=true`. Generate
   a new key only when authorized, using exclusive/conflict-safe paths. Let the
   user register its public key as a signing key with the hosting account. Do not
   upload keys, change account settings, or disable signing to bypass failures.
4. Keep node-private keys and authentication stores outside source checkouts with
   restrictive permissions. Do not forward workstation credentials as a shortcut.

## Acceptance

Check account/host authentication without exposing tokens, and use an agreed
repository for a read-only remote-access test. Test a signed commit only in an
approved disposable local repository, including local signature verification
with an appropriate public-key allowed-signers entry. Distinguish local validity
from the hosting service's Verified badge. Do not push test commits without
authorization. Report identity/signing configuration and remaining user actions,
never private key material.
