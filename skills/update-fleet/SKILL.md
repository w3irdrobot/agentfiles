---
name: update-fleet
description: Survey and update software across the user's servers and nodes - OS packages, kernels, agent CLIs and daemons (Claude Code, Codex, agy, Paseo, Maple Agent), containerized services, and self-hosted binaries - with verified downloads, live-session safety, and coordinated reboots. Use when asked what needs updating on the servers, or to update or patch them. Not for first-time installs (use the install-* skills) or provisioning new nodes.
---

# Update the fleet

The host inventory is private and lives outside this repo at
`~/.config/agent-config/fleet.md`. Read it first. If it's missing, build a
candidate list from `~/.ssh/config.local` (skip non-host entries like
`github.com`), ask the user which hosts are in scope, and offer to write the
inventory from [the template](references/fleet-template.md). Don't put hostnames,
IPs, or users in this repo.

Per-app update procedures are in [references/app-updates.md](references/app-updates.md).
Read the section for each app you are about to touch.

## 1. Ask which hosts

Even with an inventory, confirm which hosts to check this run. Respect
per-host notes (for example, "never reboot without asking", "updates only via
the vendor UI").

## 2. Survey, read-only

Use `ssh -o BatchMode=yes`. Prefer the `-root` alias for package work when the
inventory has one. Run hosts in parallel.

- OS and uptime: `uname -sr`, `/etc/os-release` or `sw_vers`.
- Fedora: `dnf -q check-update --refresh` (exit 100 means updates),
  `dnf needs-restarting -r`, installed `kernel-core` versus running.
- Debian: `apt-get update` (root or `sudo -n`), then `apt list --upgradable`,
  `/var/run/reboot-required`.
- macOS: `softwareupdate -l`, `brew outdated` if Homebrew exists.
- Apps listed for the host: compare the installed version with the upstream
  latest (sources in the app reference). For containers, compare the pinned
  digest with the registry's digest for the latest tag.
- Live work: `ps` for agent processes (claude, codex, agy acp, maple-agent acp)
  and the Paseo/Maple daemons. Note what is running and since when.

Refreshing package metadata is fine. Installing anything is not, until the
user approves.

Report per host: package count and highlights (kernel, glibc, openssl, etc.),
app before -> available, reboot needed, live sessions. Then ask about anything
that isn't a conventional default:

- Restarting daemons that have live sessions. The default is to stage the
  update and give the user switch-over commands.
- Version channel when it's ambiguous (for example, Claude stable versus latest;
  match the host's configured channel).
- Which hosts may reboot.

## 3. Apply

- OS packages: run the upgrade as a transient unit so it survives the SSH drop
  when the tailscale package restarts tailscaled:
  `systemd-run --unit=os-upgrade-<date> --collect --property=Type=oneshot --no-block dnf -y upgrade --refresh`.
  On Debian, use `--setenv=DEBIAN_FRONTEND=noninteractive` with
  `apt-get -y -o Dpkg::Options::=--force-confold full-upgrade`.
  Check the result with `journalctl -u`, then re-check for pending updates
  (`dnf check-update` exits 0, the apt upgradable list is empty, `dpkg --audit`
  is clean).
- macOS updates need the user's sudo password. Give them
  `sudo softwareupdate -i -a -R`; don't try to work around it.
- Apps: independent apps can update in parallel (one subagent per app across
  hosts works well). Every brief must carry the hard rules below.

Hard rules for app updates:

- Install the new version side by side in a versioned directory and switch
  with a launcher or symlink change. Keep old versions for rollback.
- Verify every download: checksum, plus signature, attestation, or codesign
  where the publisher offers it. Report which checks ran and which weren't
  available.
- Never kill, signal, or restart processes serving live sessions without
  approval. Running processes keep their old binary, which is fine.
- Don't change auto-update settings, auth, or provider config. Don't run
  login or inference tests.
- Back up the database before upgrading a service that runs migrations on
  start.
- Put scratch in `mktemp -d` outside repos and delete it with the full literal
  path when done.

## 4. Reboot in waves

- Only reboot hosts the user cleared. Some hosts need a disk-decryption
  passphrase at boot (see the inventory). Tell the user which ones before
  rebooting, so they can be at the console.
- Don't reboot redundant pairs together, for example two DNS servers. Reboot
  one, confirm it answers (`dig @host example.com`), then the other.
- Watch for hosts to return with a Monitor that polls SSH and prints
  `uname -r`, uptime, and `systemctl --failed` count per host.
- After boot, verify the new kernel, failed units (mcelog failing on AMD CPUs
  is known noise), and each listed service's health endpoint or status.

## 5. Report

- What changed per host (before -> after), what's staged but not active, and
  the exact switch-over commands.
- Integrity checks that ran.
- What still needs the user (sudo, decryption, reboots they deferred).

Update the inventory's "Open items" with anything staged or deferred, and the
date.
