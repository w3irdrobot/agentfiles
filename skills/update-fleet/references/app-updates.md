# App update procedures

These are update paths that worked as of December 2026. Recheck upstream docs
when something looks different, and prefer the matching `install-*` skill when
one exists. Every section assumes the hard rules in SKILL.md.

## Claude Code (native install)

Layout: `~/.local/bin/claude` -> `~/.local/share/claude/versions/<ver>`.

- Latest versions: `curl -fsS https://registry.npmjs.org/@anthropic-ai/claude-code | jq '."dist-tags"'`
  shows `stable` and `latest`. Match the host's `autoUpdatesChannel`; a host
  with no channel set gets stable unless the user says otherwise.
- Install manually, not with `claude install <ver>`. That command prunes older
  versions and resets the auto-update channel default.
  1. Download `https://downloads.claude.ai/claude-code-releases/<ver>/manifest.json`
     and its signature. Verify the signature in a throwaway GNUPGHOME against
     the key fingerprint in the official setup docs.
  2. Download `.../<ver>/<platform>/claude` (`linux-x64` for glibc,
     `darwin-arm64`). Check its checksum and size against the manifest.
  3. On macOS, run `codesign --verify --strict` (Anthropic PBC, team
     Q6L2SF6YDW) and `spctl`.
  4. Copy it to `versions/<ver>` and repoint the symlink.
- A host without gpg (the mac) can pin to the manifest hash you verified on
  another host.
- Leave `DISABLE_AUTOUPDATER` and `autoUpdates` as they are.

## Codex

Layout: `~/.local/share/codex/versions/<ver>/` is the extracted
`codex-package-<target>.tar.gz` release asset (it includes `codex-package.json`);
`~/.local/bin/codex` points to `bin/codex` inside it.

- Latest: `gh api repos/openai/codex/releases/latest` (tag `rust-v<ver>`).
- Targets: `x86_64-unknown-linux-musl`, `aarch64-apple-darwin`.
- Verify against `codex-package_SHA256SUMS`. On Linux, also verify the
  `.sigstore` bundle with `cosign verify-blob`; the identity is the
  `rust-release.yml` workflow at the release tag. The darwin package has no
  sigstore bundle, so use codesign (OpenAI OpCo, team 2DC432GLL2) and `spctl`.
- Diff the file list against the previous version. Helpers must all be present:
  `codex-code-mode-host`, `codex-exec-server`, `codex-path/rg`,
  `codex-resources/bwrap` (Linux), and the voice host.
- A provider-free check: `codex --help`, `codex-exec-server --version`, and
  `codex sandbox -- sh -c pwd`.

## Antigravity CLI (agy)

Follow `install-antigravity` (update path). In short: verify the installer
manifest's SHA-512, cross-check size and SHA-256 against the GitHub release
(`google-antigravity/antigravity-cli`), extract only the `antigravity` binary
to `~/.local/share/agy/versions/<ver>/agy`, and change only the version path in
the `~/.local/bin/agy` launcher. Keep `AGY_CLI_DISABLE_AUTO_UPDATE=true`.

- The manifest URLs returned 403 from the workstation, so fetch them on the
  target host.
- On macOS, `spctl` reports "does not seem to be an app" (exit 3) for the bare
  binary. That's expected; rely on codesign (Google LLC, team EQHXZ8M8AV) and
  the notarization check.

## Paseo

npm package `@getpaseo/cli`, with no self-update command. Upstream docs only
show `npm install -g`, which replaces the install in place, so don't use that.

Keel nodes get Paseo through `keel configure`: bump the pin in agentfiles
(`keel/README.md`, "Upgrading Paseo") instead of the manual steps below.

- Latest: `curl -fsS https://registry.npmjs.org/@getpaseo/cli/latest | jq -r .version`.
- Install with the host's bundled Node/npm into a new prefix
  `~/.local/share/paseo/versions/<ver>`, using `--ignore-scripts`. Then run
  `npm audit signatures` there; it covers registry signatures plus SLSA
  provenance for `@getpaseo/*`, pointing at `getpaseo/paseo` and
  `npm-release.yml`. Check that native modules (node-pty, esbuild) load.
- Back up the old launcher under `~/.local/share/paseo/updates/<ver>-<ts>/`.
- Switch-over (Linux, systemd --user):
  1. `paseo ls -a --json` and confirm nothing is running.
  2. `systemctl --user stop paseo.service`.
  3. Swap the `~/.local/bin/paseo` launcher atomically: `cp` to `.new`, then
     `mv`.
  4. Start the service and run `paseo daemon status`.

  Stop before swapping the launcher, because live agents call `paseo` through
  it.
- macOS uses launchd `ai.paseo.daemon`: run `paseo daemon stop`, swap the
  launcher, then `launchctl kickstart gui/$(id -u)/ai.paseo.daemon`.
- A Paseo restart starts provider probes, including a short-lived
  `maple-agent` client connection. Don't mistake that for user activity.

## Maple Agent

Follow `install-maple-agent` for verification:

- Get the Minisign key from the Maple source at the release commit
  (`apps/maple-agent/release-profiles.json`), never from the manifest.
- Verify the raw manifest bytes with `minisign -V`, then the manifest fields,
  then the artifact size and SHA-256 before extraction.
- Inspect the archive, and on Linux run the upstream `validate_bundle`.
- Feeds: Linux is `https://updates.maple.ai/agent/stable/linux/latest.json`;
  macOS arm64 uses the default `https://updates.maple.ai/agent/stable/latest.json`.
  There is no `darwin/` feed. The Linux feed wraps the manifest as a JSON string in its
  `manifest` field; verify those raw bytes.

There's no headless update command; the in-app updater is desktop-only. Stage
the update, then swap the bundle:

- Linux, where `~/.local/maple-agent.app` is launched by `maple-agent.service`:
  ```sh
  D=<staging dir>
  systemctl --user stop maple-agent.service
  mv ~/.local/maple-agent.app "$D/maple-agent.app.before"
  mv "$D/extract/maple-agent.app" ~/.local/maple-agent.app
  systemctl --user start maple-agent.service
  ```
- macOS, `/Applications/Maple Agent.app`, launchd `ai.maple.agent-host`:
  run `"/Applications/Maple Agent.app/Contents/MacOS/maple-agent" host stop`
  and `launchctl bootout`, `mv` the app out and the
  new one in, then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/ai.maple.agent-host.plist`.
  No sudo is needed. If `mv` fails with "Operation not permitted", grant App
  Management to the terminal or sshd.
- `maple-agent acp` children belong to Paseo sessions. If one is running,
  the host is in use.

## Containers under Podman quadlets

Images are pinned by digest in `Image=` lines in `.container` files: system
quadlets in `/etc/containers/systemd/`, user quadlets in
`~/.config/containers/systemd/`.

- Find the digest for the new tag from the registry with an anonymous token:
  ```sh
  T=$(curl -fsS "https://ghcr.io/token?scope=repository:<org>/<name>:pull" | jq -r .token)
  curl -fsSI -H "Authorization: Bearer $T" \
    -H "Accept: application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json" \
    "https://ghcr.io/v2/<org>/<name>/manifests/<tag>" | grep -i docker-content-digest
  ```
  For Docker Hub, use
  `https://auth.docker.io/token?service=registry.docker.io&scope=repository:<repo>:pull`
  and `registry-1.docker.io`. If `latest` and the version tag share the
  installed digest, the image is current.
- Try `gh attestation verify oci://<image>@<digest> -R <repo>` and cosign. Say
  so when neither is available.
- If the service migrates a database on start, `pg_dump -Fc` it first into the
  service's backups directory with `umask 077`, and check the dump with
  `pg_restore -l`.
- Copy the `.container` file to backups, `podman pull` the digest, `sed` the
  `Image=` line, `daemon-reload` (`--user` for user quadlets, with
  `XDG_RUNTIME_DIR=/run/user/$(id -u)`), and restart.
- Verify the image version label, the service's health endpoint, migration log
  lines, and `NRestarts`.

## Self-hosted release binaries (systemd service)

The pattern is `/usr/local/bin/<name>-<ver>`, with an unversioned symlink and a
unit `ExecStart` that points at the versioned path.

- Confirm the installed binary's hash matches the previous release asset, so
  you know it came from releases and not a source build.
- Download the new assets and check them against the release's SHA256SUMS.
  The file names inside the sums file may differ from the asset names; match
  by hash. Try `gh attestation verify`.
- Read the release notes for migrations or config changes.
- `install -m 0755` the versioned binary and `restorecon` it on SELinux hosts.
  Back up the unit file with a non-unit suffix (`.bak-<old>`), point
  `ExecStart` at the new version, and repoint the symlinks.
- `daemon-reload`, restart, then confirm the logs show normal startup.

## macOS system

`softwareupdate -l` lists updates. Installing needs sudo with a password, so
the user runs `sudo softwareupdate -i -a -R`. Afterward, check `sw_vers`,
`softwareupdate -l` (empty), and that the launchd agents came back.
