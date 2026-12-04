"""Pick a host for one heavy job from a snapshot of the Paseo fleet.

Everything here works on plain data so it runs and tests without Paseo.
"""

from dataclasses import dataclass


HEAVY_WORKLOAD = "heavy"
WORKLOAD_LABEL = "workload"
FEATURE_LABEL = "capstan.feature"
# Idle agents keep their context between QA rounds but aren't building anything.
BUSY_STATUSES = {"initializing", "running"}
ANY_OS = "any"
LINUX = "linux"
KNOWN_OSES = (LINUX, "macos")


@dataclass(frozen=True)
class Host:
    server_id: str | None
    label: str
    online: bool
    agents_known: bool
    os: str | None
    max_heavy: int | None
    reserve_for: str | None
    is_self: bool = False
    tags: dict | None = None


@dataclass(frozen=True)
class Choice:
    host: Host | None
    reason: str


def parse_max_heavy(value):
    if value is None or not value.isdigit():
        return None
    return int(value)


def host_from_tags(server_id, label, online, agents_known, tags, is_self=False):
    return Host(
        server_id=server_id,
        label=label,
        online=online,
        agents_known=agents_known,
        os=tags.get("os"),
        max_heavy=parse_max_heavy(tags.get("max_heavy")),
        reserve_for=tags.get("reserve_for") or None,
        is_self=is_self,
        tags=tags,
    )


def hosts_from_snapshot(snapshot, self_tags):
    """Build hosts from `capstan-paseo snapshot` and this node's own tags.

    Paseo can't attach metadata to the daemon doing the listing, so the PM
    node's tags come from `self_tags` (D-020).
    """
    self_entry = snapshot["self"]
    hosts = [
        host_from_tags(self_entry["serverId"], self_entry["label"], online=True,
                       agents_known=True, tags=self_tags, is_self=True)
    ]
    for entry in snapshot["hosts"]:
        is_online = entry["enabled"] and entry["status"] == "online"
        hosts.append(
            host_from_tags(entry["serverId"], display_name(entry), online=is_online,
                           agents_known=entry["agentsKnown"], tags=entry["metadata"])
        )
    return hosts


def display_name(entry):
    """A host's label, falling back to IDs: Paseo allows unlabeled registrations,
    and a host that has never connected has no server ID yet."""
    return entry["label"] or entry["serverId"] or entry["registrationId"]


def heavy_counts(agents):
    """Busy heavy agents per server ID, across every feature and Hamster."""
    counts = {}
    for agent in agents:
        is_heavy = agent["labels"].get(WORKLOAD_LABEL) == HEAVY_WORKLOAD
        is_busy = agent["status"] in BUSY_STATUSES
        if is_heavy and is_busy:
            server_id = agent["serverId"]
            counts[server_id] = counts.get(server_id, 0) + 1
    return counts


def usable_slots(host, used, job_os):
    """Free heavy slots this job may take, holding one back on reserved hosts."""
    free = host.max_heavy - used
    job_needs_this_os = job_os == host.reserve_for
    if host.reserve_for and not job_needs_this_os:
        return free - 1
    return free


def choose_host(hosts, counts, job_os):
    """Pick the host for one heavy job that needs `job_os` (or "any").

    General Linux hosts win, then other unreserved hosts, then reserved ones;
    within those, the host with the most usable slots, then the label so the
    choice is stable.
    """
    candidates = []
    skipped = []
    for host in hosts:
        # Tags can also be written with `paseo host update`, so check them here too.
        problems = tag_problems(host.tags or {})
        if problems:
            skipped.append(f"{host.label}: {'; '.join(problems)}")
            continue
        if not host.online:
            skipped.append(f"{host.label}: offline")
            continue
        if not host.agents_known:
            skipped.append(f"{host.label}: can't count its agents")
            continue
        os_matches = job_os == ANY_OS or host.os == job_os
        if not os_matches:
            continue
        used = counts.get(host.server_id, 0)
        slots = usable_slots(host, used, job_os)
        if slots <= 0:
            skipped.append(no_slot_reason(host, used))
            continue
        candidates.append((host, slots))

    if not candidates:
        detail = "; ".join(skipped) or "no host runs that OS"
        return Choice(None, f"no host for a job needing os={job_os}: {detail}")
    chosen, slots = min(candidates, key=preference)
    return Choice(chosen, f"{chosen.label} has {slots} usable heavy slot(s)")


def no_slot_reason(host, used):
    is_full = used >= host.max_heavy
    if is_full:
        return f"{host.label}: full ({used}/{host.max_heavy} heavy)"
    return f"{host.label}: last slot reserved for {host.reserve_for} jobs"


def preference(candidate):
    host, slots = candidate
    is_reserved = host.reserve_for is not None
    is_linux = host.os == LINUX
    return (is_reserved, not is_linux, -slots, host.label)


def tag_problems(tags):
    """Reasons these host tags would mislead matching; empty when they're fine."""
    problems = []
    if tags.get("os") not in KNOWN_OSES:
        problems.append(f"os must be one of {', '.join(KNOWN_OSES)}")
    reserve_for = tags.get("reserve_for")
    if reserve_for and reserve_for not in KNOWN_OSES:
        problems.append(f"reserve_for must be empty or one of {', '.join(KNOWN_OSES)}")
    max_heavy = tags.get("max_heavy", "")
    if not max_heavy.isdigit():
        problems.append("max_heavy must be a whole number")
    return problems
