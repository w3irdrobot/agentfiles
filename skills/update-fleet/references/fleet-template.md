# Fleet inventory

Copy to `~/.config/agent-config/fleet.md` and fill in real hosts. Keep it out of
any public repo. Use SSH aliases from `~/.ssh/config.local`, not raw addresses.

## Hosts

### example-host

- SSH: `example-host` (user), `example-host-root` (root)
- OS: Fedora 45
- Reboot: allowed / ask first / never. Boot needs a disk passphrase: yes/no.
- Software to check beyond OS packages:
  - Paseo daemon (systemd --user `paseo.service`)
  - Some service: GitHub releases `org/repo`, installed as `/usr/local/bin/name-<ver>`
- Notes: anything that changes how it's updated.

## Excluded

- `other-host`: why it's out of scope.

## Open items

- YYYY-MM-DD: what's staged or deferred, and where.
