"""Entry point for Capstan's Python commands; capstan/bin/capstan-* dispatch here."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

import backends
import dispatch
import document
import fleet
import gitops
import hosts
import models
import review
import tickets
import workspaces


DEFAULT_HAMSTER_PROVIDER = "claude/claude-opus-5-5"
DEFAULT_HAMSTER_THINKING = "medium"
ROLE_LABEL = "capstan.role"
TICKET_LABEL = "capstan.ticket"
REPO_LABEL = "capstan.repo"
JOB_OSES = (*hosts.KNOWN_OSES, hosts.ANY_OS)
CLEAR_ANSWER = "-"
GATE_FLAGS = ("deslop_passed", "qa_passed")
MERGE_CONFLICT_EXIT = 2
# `git config --get` exits 1 when the key isn't set.
MISSING_CONFIG_EXIT = 1
# `ticket-create` and `ticket-update` write these metadata fields by name.
TICKET_WRITE_FIELDS = tickets.TICKET_WRITE_FIELDS


def fleet_state():
    snapshot = fleet.paseo("snapshot")
    fleet_hosts = hosts.hosts_from_snapshot(snapshot, fleet.load_self_tags())
    return snapshot, fleet_hosts, hosts.heavy_counts(snapshot["agents"])


def match(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-match", description="Pick a host for one heavy job.")
    parser.add_argument("--os", choices=JOB_OSES, default=hosts.ANY_OS,
                        help="OS the job needs (default: any)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    _, fleet_hosts, counts = fleet_state()
    choice = hosts.choose_host(fleet_hosts, counts, args.os)
    if choice.host is None:
        print(f"capstan-match: {choice.reason}", file=sys.stderr)
        return 1
    if args.json:
        result = {"serverId": choice.host.server_id, "label": choice.host.label,
                  "isSelf": choice.host.is_self, "reason": choice.reason}
        print(json.dumps(result, indent=2))
    else:
        print(choice.host.label)
    return 0


def describe_slots(host, counts):
    if host.max_heavy is None:
        return "untagged"
    if not host.agents_known:
        return f"?/{host.max_heavy}"
    return f"{counts.get(host.server_id, 0)}/{host.max_heavy}"


def host_summary(host, counts):
    return {
        "label": host.label,
        "serverId": host.server_id,
        "isSelf": host.is_self,
        "online": host.online,
        "os": host.os,
        "maxHeavy": host.max_heavy,
        "heavyUsed": counts.get(host.server_id, 0) if host.agents_known else None,
        "reserveFor": host.reserve_for,
        "tags": host.tags or {},
    }


def agents_for_feature(agents, feature):
    """Only the agents working on one feature; `None` keeps every agent."""
    if feature is None:
        return agents
    return [agent for agent in agents
            if agent["labels"].get(hosts.FEATURE_LABEL) == feature]


def status(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-status", description="Show hosts, heavy slots, and Capstan agents.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--feature",
                        help="only list this feature's agents (hosts stay fleet-wide)")
    args = parser.parse_args(argv)

    snapshot, fleet_hosts, counts = fleet_state()
    # Only the agent list is filtered: heavy slots are shared across features.
    agents = agents_for_feature(snapshot["agents"], args.feature)
    agents = sorted(agents, key=lambda agent: agent["labels"].get(hosts.FEATURE_LABEL, ""))
    if args.json:
        summaries = [host_summary(host, counts) for host in fleet_hosts]
        print(json.dumps({"hosts": summaries, "agents": agents}, indent=2))
        return 0

    # Only hosts whose agents were listed own them; a stale duplicate registration
    # of the same machine shares its server ID but contributed no agents.
    labels_by_server = {host.server_id: host.label for host in fleet_hosts if host.agents_known}
    print(f"{'HOST':<16} {'OS':<8} {'ONLINE':<7} {'HEAVY':<9} RESERVED SLOT")
    for host in fleet_hosts:
        online = "yes" if host.online else "no"
        reserved = f"1 for {host.reserve_for}" if host.reserve_for else "-"
        print(f"{host.label:<16} {host.os or '-':<8} {online:<7} "
              f"{describe_slots(host, counts):<9} {reserved}")

    if not agents:
        print("\nNo Capstan agents.")
        return 0
    print(f"\n{'FEATURE':<16} {'TICKET':<7} {'ROLE':<12} {'STATUS':<12} {'HOST':<16} TITLE")
    for agent in agents:
        labels = agent["labels"]
        host_label = labels_by_server.get(agent["serverId"], agent["serverId"])
        print(f"{labels.get(hosts.FEATURE_LABEL, '-'):<16} {labels.get(TICKET_LABEL, '-'):<7} "
              f"{labels.get(ROLE_LABEL, '-'):<12} {agent['status']:<12} {host_label:<16} "
              f"{agent['title'] or ''}")
    return 0


def ask(question, default):
    """Prompt with a default; Enter keeps it and CLEAR_ANSWER empties it."""
    shown = f" [{default}]" if default else ""
    answer = input(f"{question}{shown}: ").strip()
    if answer == CLEAR_ANSWER:
        return ""
    return answer or default


def host_memory_gib():
    """Total physical RAM in GiB (rounded up so kernel reservation doesn't drop
    a 16 GiB VM below the 16 GiB tier), or None when unreadable."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    if pages <= 0 or page_size <= 0:
        return None
    gib = 1024 ** 3
    return (pages * page_size + gib - 1) // gib


def estimate_max_heavy(cpus=None, ram_gib=None):
    """Estimate concurrent heavy build slots (~4 vCPUs and ~8 GiB each, min 1)."""
    if cpus is None:
        cpus = os.cpu_count()
    if ram_gib is None:
        ram_gib = host_memory_gib()
    limits = []
    if cpus is not None and cpus > 0:
        limits.append(cpus // 4)
    if ram_gib is not None and ram_gib > 0:
        limits.append(ram_gib // 8)
    if not limits:
        return 2
    return max(1, min(limits))


def guess_self_tags():
    machine = platform.machine()
    return {
        "os": "macos" if sys.platform == "darwin" else "linux",
        "arch": "arm64" if machine in ("arm64", "aarch64") else machine,
        "max_heavy": str(estimate_max_heavy()),
        "reserve_for": "",
        "checkout_root": str(Path.home() / "projects"),
    }


def describe_match(is_self, entry):
    if is_self:
        return "this node"
    return f"registration {entry['registrationId']}"


def find_target(snapshot, label):
    """The one host with this label, as (is_self, registration); None when absent."""
    self_entry = snapshot["self"]
    matches = [(False, entry) for entry in snapshot["hosts"] if entry["label"] == label]
    if self_entry["label"] == label:
        matches.append((True, self_entry))
    if len(matches) > 1:
        candidates = ", ".join(describe_match(is_self, entry) for is_self, entry in matches)
        raise fleet.FleetError(f"several hosts are labeled {label} ({candidates}); "
                               "relabel them with `paseo host update` first")
    return matches[0] if matches else None


def current_tags(is_self, target):
    if is_self:
        print(f"{target['label']} is this node; its tags go in {fleet.SELF_TAGS_PATH}.")
        return fleet.load_self_tags() or guess_self_tags()
    is_connected = target["serverId"] is not None and target["status"] == "online"
    if not is_connected:
        raise fleet.FleetError(f"{target['label']} is {target['status']}; wait for it to "
                               "connect, then rerun")
    available = fleet.paseo("providers", "--server", target["serverId"])["providers"]
    names = [entry["provider"] for entry in available if entry["available"]]
    print(f"{target['label']} ({target['status']}) has providers: {', '.join(names) or 'none'}")
    return target["metadata"]


def edit_tags(current):
    print(f"Enter keeps the value in brackets; {CLEAR_ANSWER} clears it.")
    answers = {key: ask(key, current.get(key, "")) for key in fleet.TAG_KEYS}
    return {key: value for key, value in answers.items() if value}


def save_tags(is_self, target, current, tags):
    if is_self:
        fleet.save_self_tags(tags)
        return
    # Paseo replaces the whole metadata map, so keep keys Capstan doesn't own.
    untouched = {key: value for key, value in current.items() if key not in fleet.TAG_KEYS}
    meta_args = [f"--meta={key}={value}" for key, value in {**untouched, **tags}.items()]
    fleet.paseo("set-meta", "--registration", target["registrationId"], *meta_args)


def normalize_tags(raw):
    return {key: raw[key] for key in fleet.TAG_KEYS if raw.get(key)}


def host_add(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-host-add",
        description="Tag a host for Capstan. Connect remote hosts with `paseo host add` first.")
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument(
        "label", nargs="?",
        help="host label from `paseo host ls`, or this node's label")
    target_group.add_argument(
        "--self", dest="is_self", action="store_true",
        help="tag this node (reads its label from the local Paseo daemon)")
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="accept the proposed tags and save without prompting")
    args = parser.parse_args(argv)

    snapshot = fleet.paseo("snapshot")
    if args.is_self:
        is_self, target = True, snapshot["self"]
    else:
        found = find_target(snapshot, args.label)
        if found is None:
            print(f"capstan-host-add: no connected host labeled {args.label}; "
                  "connect it with `paseo host add` first", file=sys.stderr)
            return 1
        is_self, target = found

    current = current_tags(is_self, target)
    tags = normalize_tags(current) if args.yes else edit_tags(current)
    problems = hosts.tag_problems(tags)
    if problems:
        print("capstan-host-add: " + "; ".join(problems), file=sys.stderr)
        return 1

    print(json.dumps(tags, indent=2))
    if not args.yes and input("Save these tags? [y/N]: ").strip().lower() != "y":
        print("Nothing saved.")
        return 1
    save_tags(is_self, target, current, tags)
    print("Saved.")
    return 0


def parse_components(entries):
    """Parse `--component name=path` flags into `{name: [path, ...]}`."""
    components = {}
    for entry in entries or ():
        if "=" not in entry:
            raise review.ReviewError(
                f"invalid --component {entry!r}; expected NAME=PATH (e.g. backend=src/server/)")
        name, path = entry.split("=", 1)
        name, path = name.strip(), path.strip()
        if not name or not path:
            raise review.ReviewError(
                f"invalid --component {entry!r}; both name and path must be non-empty")
        components.setdefault(name, [])
        if path not in components[name]:
            components[name].append(path)
    return components


def hamster_prompt(feature, repo, docs, starts_in_repo, retires_in_repo, stacked_on=None,
                   review_state=None):
    if retires_in_repo:
        retirement = "Retire the tickets in the repository at close-out."
    else:
        retirement = "Close the feature through its ticket backend with `capstan-ticket close`."
    prompt = (
        f"You are Hamster, Capstan's coordinator for the feature `{feature}` in the "
        f"repository checked out at {repo}. Its design and tickets are in {docs}. "
        f"{retirement} "
        "Load the capstan-hamster skill and follow it. The user talks to you directly "
        "from here on."
    )
    if stacked_on:
        prompt += (
            f" The feature stacks on `{stacked_on}`: it starts from that branch and its "
            "pull request targets it, not the default branch."
        )
    if review_state and review_state.get("risk") in ("medium", "high"):
        req = review.required_feature_checks(review_state)
        checks = [*req["design"], *req["independent"], *req["consolidation"]]
        prompt += (
            f" Review risk is `{review_state['risk']}` "
            f"(areas: {', '.join(review_state.get('risk_areas', ())) or 'none'}; "
            f"required reviews: {', '.join(checks)}). "
            "Enforce gates with `capstan-review`."
        )
    if not starts_in_repo:
        prompt += (
            f" Your session's folder isn't that checkout, so pass `--repo {repo}` to "
            f"Capstan's commands and run Git as `git -C {repo}`."
        )
    return prompt


def handoff(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-handoff",
        description="Start Hamster in this Paseo workspace, untracked by the caller.")
    parser.add_argument("feature")
    parser.add_argument("--repo", default=".",
                        help="the target repository's checkout (default: current directory)")
    parser.add_argument("--docs",
                        help="design and ticket directory, relative to the repository or "
                        "absolute (overrides the configured backend)")
    parser.add_argument("--base", metavar="BRANCH",
                        help="stack the feature on this branch on origin, such as another "
                        "feature's feat/<feature> (default: origin's default branch)")
    parser.add_argument("--risk", choices=review.RISK_TIERS,
                        help="review risk tier (default: inferred from risk areas or low)")
    parser.add_argument("--risk-area", action="append", default=[],
                        choices=review.RISK_AREAS,
                        help="risk area triggering extra scrutiny; repeatable")
    parser.add_argument("--component", action="append", default=[], metavar="NAME=PATH",
                        help="map a component to a repo-relative path or glob; repeatable")
    parser.add_argument("--expected-lines", type=int,
                        help="expected code diff size in lines (excluding design docs)")
    parser.add_argument("--specialist", action="append", default=[],
                        choices=review.SPECIALIST_CHECKS,
                        help="extra specialist final reviewer to require; repeatable")
    parser.add_argument("--os", dest="required_os", action="append", choices=("linux", "macos"),
                        help="OS required for Cross-OS QA; repeatable (default: linux and macos)")
    parser.add_argument("--design-review-in-hamster", action="store_true",
                        help="allow handoff before design-review passes; capstan-dispatch "
                        "still blocks implementation tickets until design-review passes")
    parser.add_argument("--provider", default=DEFAULT_HAMSTER_PROVIDER)
    parser.add_argument("--thinking", default=DEFAULT_HAMSTER_THINKING)
    parser.add_argument("--prompt-file", help="use this prompt instead of the default")
    args = parser.parse_args(argv)

    workspace = os.environ.get("PASEO_WORKSPACE_ID")
    if not workspace:
        print("capstan-handoff: run this from the Architect's Paseo session "
              "(PASEO_WORKSPACE_ID is unset)", file=sys.stderr)
        return 1

    repo = repo_root(args.repo)
    gitops.check_name("feature", args.feature)
    key = checkout_key(repo, allow_local=True)

    has_review_opts = any((
        args.risk is not None,
        args.risk_area,
        args.component,
        args.expected_lines is not None,
        args.specialist,
        args.required_os,
    ))
    existing_review = fleet.load_review_state(key, args.feature)
    review_state = None
    if has_review_opts or existing_review:
        review_state = review.configure_review(
            existing_review,
            risk=args.risk,
            risk_areas=args.risk_area,
            components=parse_components(args.component),
            expected_lines=args.expected_lines,
            extra_specialists=args.specialist,
            required_os=args.required_os,
            base=args.base,
        )
        if review.requires_design_review(review_state) and not args.design_review_in_hamster:
            gate = review.evaluate_design_gate(review_state)
            if gate["verdict"] != "PASS":
                raise review.ReviewError(
                    f"handoff blocked ({gate['verdict']}): {'; '.join(gate['reasons'])}. "
                    "Complete independent design-review and resolve blocking findings first "
                    "(or pass --design-review-in-hamster so Hamster runs design-review "
                    "before any implementation ticket starts)")

    if args.prompt_file:
        with open(args.prompt_file) as prompt_file:
            prompt = prompt_file.read()
    else:
        if args.docs is not None:
            docs = args.docs
            retires_in_repo = True
        else:
            backend = backends.resolve_backend(repo, key)
            docs = backend.docs_ref(key, args.feature)
            retires_in_repo = backend.retires_in_repo
        if retires_in_repo:
            docs = repo / docs
            if not docs.is_dir():
                raise fleet.FleetError(f"{docs} isn't a directory; --docs is relative to {repo}")
        # Hamster starts in the workspace's folder, which is where this runs.
        starts_in_repo = Path.cwd().resolve().is_relative_to(repo)
        effective_base = args.base or stacked_on(key, args.feature)
        prompt = hamster_prompt(args.feature, repo, docs, starts_in_repo, retires_in_repo,
                                stacked_on=effective_base, review_state=review_state)
    if args.base is not None:
        # Saved before Hamster starts, so its first dispatch already uses it.
        record_base(repo, args.feature, args.base)
    if review_state is not None:
        fleet.save_review_state(key, args.feature, review_state)

    # Hamster runs unattended like its workers; Capstan's scripts and the
    # skill's rules are its gates, and the PR and deploys still go to the user.
    provider = args.provider.split("/", 1)[0]
    unattended = fleet.load_model_pool().get("unattended", {}).get(provider, {})
    # The helper's SDK client isn't an agent, so Hamster starts with no parent:
    # nothing tracks it or notifies the Architect, and there's nothing to detach.
    launched = fleet.paseo(
        "launch", "--workspace", workspace, "--provider", args.provider,
        "--thinking", args.thinking, *dispatch.unattended_args(unattended),
        "--title", f"Hamster: {args.feature}",
        f"--label={ROLE_LABEL}=hamster", f"--label={hosts.FEATURE_LABEL}={args.feature}",
        f"--label={hosts.WORKLOAD_LABEL}=light",
        prompt=prompt,
    )
    print(json.dumps(launched, indent=2))
    return 0


def record_base(repo, feature, base):
    """Save the branch a stacked feature starts from and merges into, once origin has it."""
    gitops.check_name("feature", feature)
    key = checkout_key(repo)
    gitops.check_base(repo, feature, base)
    fleet.save_feature_state(key, feature, {**fleet.load_feature_state(key, feature),
                                            "base": base})


def stacked_on(key, feature):
    """The branch a stacked feature starts from, or None for the default branch."""
    return (fleet.load_feature_state(key, feature).get("base")
            or fleet.load_review_state(key, feature).get("base"))


def ticket_summary(ticket, ready_ids):
    return {
        "id": ticket.id,
        "file": ticket.file,
        "title": ticket.title,
        "status": ticket.status,
        "depends_on": ticket.depends_on,
        "blockers": ticket.blockers,
        "os": ticket.os,
        "workload": ticket.workload,
        "preserve_commits": ticket.preserve_commits,
        "available": ticket.id in ready_ids,
    }


def read_plan(backend, key, feature):
    documents, read_errors = backend.read_plan(key, feature)
    plan = tickets.build_plan(documents)
    plan.errors[:0] = read_errors
    return plan


def externally_blocked_tickets(ticket_plan):
    """Unfinished tickets carrying external blockers that hold up feature checks."""
    return [ticket for ticket in ticket_plan.tickets
            if ticket.status not in ("done", "ready for review") and ticket.blockers]


def plan_warnings(ticket_plan):
    """Early notes for plans that are valid but will block feature checks later."""
    if ticket_plan.errors:
        return []
    blocked = externally_blocked_tickets(ticket_plan)
    if not blocked:
        return []
    ids = ", ".join(ticket.id for ticket in blocked)
    return [
        f"externally blocked ticket(s) {ids} will prevent feature checks "
        "(qa-linux, qa-macos, reviews) from running until done; move post-merge "
        "or follow-up tickets to another feature with `capstan-ticket ticket-move`"
    ]


def plan_summary(plan, ready):
    ready_ids = {ticket.id for ticket in ready}
    return {
        "errors": plan.errors,
        "warnings": plan_warnings(plan),
        "available": [ticket.id for ticket in ready],
        "tickets": [ticket_summary(ticket, ready_ids) for ticket in plan.tickets],
    }


def ticket_label(ticket):
    """The ticket's title led by its ID, unless the title already starts with it.

    A `repo-files` title comes from the `# 001 — ...` heading and carries the
    ID; an external backend's title is the bare `--title`.
    """
    if not ticket.title:
        return ticket.id
    if re.match(rf"{re.escape(ticket.id)}(?![A-Za-z0-9])", ticket.title):
        return ticket.title
    return f"{ticket.id} — {ticket.title}"


def plan(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-plan", description="Validate a ticket plan and list available tickets.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("directory", nargs="?", help="directory holding ticket files")
    source.add_argument("--feature", help="feature to read through the configured backend")
    parser.add_argument("--repo", default=".", help="repository (default: current directory)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.directory is not None:
        # The positional form works from anywhere, even outside a Git checkout.
        key = ""
        backend = backends.resolve_backend(args.repo, key, tickets_dir=args.directory)
    else:
        gitops.check_name("feature", args.feature)
        repo = repo_root(args.repo)
        key = checkout_key(repo, allow_local=True)
        backend = backends.resolve_backend(repo, key)
    ticket_plan = read_plan(backend, key, args.feature)
    if args.directory is not None and not ticket_plan.tickets and not ticket_plan.errors:
        ticket_plan.errors.append(f"no ticket files in {args.directory}")
    ready = tickets.available(ticket_plan)
    warnings = plan_warnings(ticket_plan)

    if args.json:
        print(json.dumps(plan_summary(ticket_plan, ready), indent=2))
    elif ticket_plan.errors:
        print("Plan errors; nothing is available until they're fixed:")
        for error in ticket_plan.errors:
            print(f"  {error}")
    else:
        if ready:
            print("Available:")
            for ticket in ready:
                print(f"  {ticket_label(ticket)} ({ticket.os}, {ticket.workload})")
        else:
            print("Nothing available.")
        for warning in warnings:
            print(f"Note: {warning}")
    return 1 if ticket_plan.errors else 0


def add_backend_options(command, *, feature=True):
    """The `--repo` and `--feature` options every `capstan-ticket` command takes."""
    command.add_argument("--repo", default=".", help="repository (default: current directory)")
    if feature:
        command.add_argument("--feature", required=True)


def ticket_write_args(parser, *, creating):
    """The options `ticket-create` and `ticket-update` share.

    Creating takes a required title; updating can also clear a list field and
    choose to squash a ticket's commits.
    """
    parser.add_argument("--id", required=True)
    parser.add_argument("--body-file", help="Markdown body file, or - for stdin")
    if creating:
        parser.add_argument("--title", required=True)
        # Unset (`None`) leaves the ticket at its default rather than writing False.
        parser.add_argument("--preserve-commits", action="store_true", default=None)
    else:
        parser.add_argument("--status", choices=tickets.STATUSES)
        parser.add_argument("--preserve-commits", action=argparse.BooleanOptionalAction,
                            help="keep ticket commits, or squash with --no-preserve-commits")
    dependencies = parser.add_mutually_exclusive_group()
    dependencies.add_argument("--depends-on", action="append", help="dependency ID; repeatable")
    blockers = parser.add_mutually_exclusive_group()
    blockers.add_argument("--blocker", dest="blockers", action="append", help="repeatable")
    if not creating:
        dependencies.add_argument("--clear-depends-on", dest="depends_on", action="store_const",
                                  const=[], help="remove every dependency")
        blockers.add_argument("--clear-blockers", dest="blockers", action="store_const",
                              const=[], help="remove every blocker")
    parser.add_argument("--os", choices=tickets.JOB_OSES)
    parser.add_argument("--workload", choices=tickets.WORKLOADS)


def ticket_changes(args):
    """Only the ticket metadata fields set on the command line."""
    options = vars(args)
    return {name: options[name] for name in TICKET_WRITE_FIELDS
            if options.get(name) is not None}


def ticket_text(path):
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise backends.BackendError(f"couldn't read {path}: {error}") from None


def ticket_body(path, input_format):
    """Read a structured body from a file or stdin."""
    text = ticket_text(path)
    try:
        if input_format == "json":
            return document.Document.from_dict(json.loads(text))
        return document.parse_markdown(text)
    except (document.DocumentError, json.JSONDecodeError) as error:
        raise backends.BackendError(f"{path}: {error}") from None


def ticket_record(args, fields, body):
    body = body if body is not None else document.Document([])
    if document.leading_title(body) == args.title.strip():
        body = document.Document(body.blocks[1:])
    metadata = {"status": "planned", "depends_on": [], "blockers": [],
                **tickets.DEFAULTS, **fields}
    return document.TicketRecord(id=args.id, title=args.title, body=body, **metadata)


def print_record(record, as_json, render):
    if as_json:
        print(json.dumps(record.to_dict(), indent=2))
    else:
        sys.stdout.write(render(record))


def ticket_list(backend, key, feature, as_json):
    ticket_plan = read_plan(backend, key, feature)
    if as_json:
        print(json.dumps(plan_summary(ticket_plan, tickets.available(ticket_plan)), indent=2))
    else:
        for error in ticket_plan.errors:
            print(error, file=sys.stderr)
        for ticket in ticket_plan.tickets:
            print(f"{ticket.id}\t{ticket.status}\t{ticket.title}")
    return 1 if ticket_plan.errors else 0


def ticket_command(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-ticket", description="Read and update tickets in the configured backend.")
    commands = parser.add_subparsers(dest="action", required=True)
    listing = commands.add_parser("list", help="list all tickets in the feature plan")
    listing.add_argument("--json", action="store_true")
    show = commands.add_parser("show", help="read one ticket")
    show.add_argument("id")
    show.add_argument("--json", action="store_true")
    show.add_argument("--check", action="store_true",
                      help="check access without printing the ticket")
    doc = commands.add_parser("doc", help="read the design or decisions")
    doc.add_argument("kind", choices=("design", "decisions"))
    doc.add_argument("--json", action="store_true")
    doc.add_argument("--feature-only", action="store_true",
                     help="decisions without the project-level doc or headings")
    projects = commands.add_parser("projects", help="list projects in the backend")
    projects.add_argument("--json", action="store_true")
    init_space = commands.add_parser(
        "init-space", help="create the Capstan types and properties in an Anytype Space")
    init_space.add_argument("--space", required=True,
                            help="Space name from anytype.yaml")
    init_project = commands.add_parser(
        "init-project", help="create this repository's project in Anytype")
    init_project.add_argument("--space", help="override the Space from backends.yaml")
    init_project.add_argument("--project", help="project name/slug to create or reuse")
    status = commands.add_parser("status", help="set a ticket's status")
    status.add_argument("id")
    status.add_argument("status", choices=tickets.STATUSES)
    close = commands.add_parser("close", help="close the feature")
    feature_create = commands.add_parser("feature-create", help="create a feature with its design")
    feature_create.add_argument("--title", required=True)
    feature_create.add_argument("--body-file", help="design file, or - for stdin")
    ticket_create = commands.add_parser("ticket-create", help="create a ticket")
    ticket_write_args(ticket_create, creating=True)
    ticket_update = commands.add_parser("ticket-update", help="update ticket fields or body")
    ticket_write_args(ticket_update, creating=False)
    ticket_move = commands.add_parser(
        "ticket-move", help="move one or more tickets to another feature")
    ticket_move.add_argument("--id", dest="ids", action="append", required=True,
                             help="ticket ID to move; repeatable for a group")
    ticket_move.add_argument("--from", dest="src_feature", required=True,
                             help="source feature")
    ticket_move.add_argument("--to", dest="dst_feature", required=True,
                             help="destination feature")
    ticket_move.add_argument("--convert-deps-to-blockers", action="store_true",
                             help="convert cross-feature depends_on edges into blocker lines")
    doc_set = commands.add_parser("doc-set", help="replace the design or feature decisions")
    doc_set.add_argument("kind", choices=("design", "decisions"))
    doc_set.add_argument("--file", default="-", help="body file (default: stdin)")
    doc_append = commands.add_parser("doc-append", help="append to the design or feature decisions")
    doc_append.add_argument("kind", choices=("design", "decisions"))
    doc_append.add_argument("--file", required=True, help="body file, or - for stdin")

    for command in (feature_create, ticket_create, ticket_update, doc_set, doc_append):
        command.add_argument("--format", choices=("markdown", "json"), default="markdown")

    backend_commands = (listing, show, doc, status, close, feature_create,
                        ticket_create, ticket_update, doc_set, doc_append)
    for command in backend_commands:
        add_backend_options(command)
    # `projects` lists across a backend, `init-project` creates one, and
    # `ticket-move` takes `--from`/`--to`, so none takes `--feature`.
    # `init-space` names its Space directly.
    add_backend_options(projects, feature=False)
    add_backend_options(init_project, feature=False)
    add_backend_options(ticket_move, feature=False)
    args = parser.parse_args(argv)

    if args.action == "init-space":
        backend = backends.anytype.AnytypeBackend(Path.cwd(),
                                                  entry={"space": args.space})
        print(json.dumps(backend.init_space(), indent=2))
        return 0

    repo = repo_root(args.repo)
    key = checkout_key(repo, allow_local=True)
    backend = backends.resolve_backend(repo, key)
    if args.action == "init-project":
        if not isinstance(backend, backends.anytype.AnytypeBackend):
            raise backends.BackendError(
                f"{key} uses the {backend.name} backend; init-project needs anytype")
        if args.space:
            backend.space_name = args.space
        if args.project:
            backend.project_name = args.project
        print(json.dumps(backend.init_project(key), indent=2))
        return 0
    if args.action == "projects":
        entries = backend.list_projects(key)
        if args.json:
            print(json.dumps(entries, indent=2))
        else:
            for entry in entries:
                print(entry["repo_key"])
        return 0
    if args.action == "ticket-move":
        gitops.check_name("feature", args.src_feature)
        gitops.check_name("feature", args.dst_feature)
        result = backend.ticket_move(
            key, args.src_feature, args.dst_feature, args.ids,
            convert_deps_to_blockers=args.convert_deps_to_blockers)
        moved = result["moved"] if isinstance(result, dict) else list(dict.fromkeys(args.ids))
        converted = result.get("converted_dependencies", 0) if isinstance(result, dict) else 0
        suffix = (
            f" (converted {converted} cross-feature "
            f"{'dependency' if converted == 1 else 'dependencies'} to blocker"
            f"{'' if converted == 1 else 's'})"
            if converted else ""
        )
        print(f"Moved ticket{'' if len(moved) == 1 else 's'} {', '.join(moved)} "
              f"from {args.src_feature} to {args.dst_feature}{suffix}.")
        return 0

    feature = args.feature
    gitops.check_name("feature", feature)
    match args.action:
        case "list":
            return ticket_list(backend, key, feature, args.json)
        case "show":
            record = backend.read_ticket(key, feature, args.id)
            if not args.check:
                print_record(record, args.json, document.render_ticket)
        case "doc":
            if args.kind == "design":
                if args.feature_only:
                    raise backends.BackendError(
                        "--feature-only only applies to `doc decisions`")
                record = backend.read_design(key, feature)
                print_record(record, args.json, document.render_design)
            else:
                record = backend.read_decisions(key, feature, feature_only=args.feature_only)
                has_decisions = record.project is not None or record.feature_doc is not None
                if not args.feature_only and not has_decisions:
                    raise backends.BackendError(f"no decisions doc for {feature}")
                if args.json:
                    print(json.dumps(record.to_dict(), indent=2))
                else:
                    rendered = document.render_decisions(record, feature_only=args.feature_only)
                    sys.stdout.write(rendered)
        case "status":
            backend.set_status(key, feature, args.id, args.status)
        case "close":
            backend.close_feature(key, feature)
        case "feature-create":
            if args.body_file:
                design = ticket_body(args.body_file, args.format)
            else:
                design = document.Document([document.HeadingBlock(1, args.title)])
            backend.feature_create(key, feature, args.title, design)
            print(f"Created feature {feature}.")
        case "ticket-create" | "ticket-update":
            fields = ticket_changes(args)
            body = ticket_body(args.body_file, args.format) if args.body_file else None
            if args.action == "ticket-create":
                backend.ticket_create(key, feature, ticket_record(args, fields, body))
                print(f"Created ticket {args.id} in {feature}.")
            else:
                backend.ticket_update(key, feature, args.id, fields, body)
                changed = [*fields, *(["body"] if body is not None else [])]
                print(f"Updated ticket {args.id} in {feature}: "
                      f"{', '.join(changed) or 'no changes'}.")
        case "doc-set":
            backend.doc_set(key, feature, args.kind, ticket_body(args.file, args.format))
            print(f"Replaced the {args.kind} for {feature}.")
        case "doc-append":
            doc = ticket_body(args.file, args.format)
            backend.doc_append(key, feature, args.kind, doc)
            count = len(doc.blocks)
            print(f"Appended {count} block{'' if count == 1 else 's'} "
                  f"to the {args.kind} for {feature}.")
    return 0


def host_models(label):
    """`provider/model` IDs offered on the host with this label, or on this node."""
    snapshot = fleet.paseo("snapshot")
    found = find_target(snapshot, label or snapshot["self"]["label"])
    if found is None:
        raise fleet.FleetError(f"no connected host labeled {label}")
    is_self, target = found
    server_args = [] if is_self else ["--server", target["serverId"]]
    available = fleet.paseo("providers", *server_args)["providers"]
    offered = set()
    for entry in available:
        if entry["available"]:
            provider = entry["provider"]
            listed = fleet.paseo("models", "--provider", provider, *server_args)
            if listed.get("models") is None:
                reason = listed.get("error") or "no models returned"
                raise fleet.FleetError(f"couldn't list {provider} models: {reason}")
            offered.update(f"{provider}/{model['id']}" for model in listed["models"])
    return offered


def model(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-model", description="Pick a model for a Capstan role on a host.")
    parser.add_argument("role")
    parser.add_argument("--host", help="host label (default: this node)")
    parser.add_argument("--avoid-family", action="append", default=[],
                        help="model family to rule out, e.g. the implementer's; repeatable")
    args = parser.parse_args(argv)

    pool = fleet.load_model_pool()
    problems = models.pool_problems(pool)
    if problems:
        print("capstan-model: " + "; ".join(problems), file=sys.stderr)
        return 1
    try:
        choice = models.pick_model(pool, args.role, host_models(args.host), args.avoid_family)
    except models.ModelPoolError as error:
        print(f"capstan-model: {error}", file=sys.stderr)
        return 1
    print(json.dumps(choice, indent=2))
    return 0


def repo_root(path):
    return Path(gitops.output(path, "rev-parse", "--show-toplevel"))


def checkout_key(repo, *, allow_local=False):
    """The repository's `host/owner/name` key.

    `allow_local` falls back to the folder name for a checkout with no origin,
    which `repo-files` can serve without a hosted remote. An origin that exists
    but can't be parsed is never treated as local: a repo routed to an external
    backend would silently write into the checkout instead.
    """
    remote = gitops.git(repo, "config", "--get", "remote.origin.url", check=False)
    if remote.returncode not in (0, MISSING_CONFIG_EXIT):
        raise gitops.GitError(f"couldn't read origin in {repo}: {remote.stderr.strip()}")
    url = remote.stdout.strip()
    if not url:
        if not allow_local:
            raise gitops.GitError(f"{repo} has no origin remote")
        return repo.name
    return gitops.repo_key(url)


@contextmanager
def state_lock(name):
    fleet.STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with open(fleet.STATE_ROOT / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def find_ticket(backend, key, feature, ticket_id):
    """The ticket from the feature's plan, or the stand-in for a feature check.

    Feature checks run before ticket retirement, once every ticket is merged.
    Accept `ready for review` for plans closed out under the old workflow.
    """
    ticket_plan = read_plan(backend, key, feature)
    if ticket_plan.errors or not ticket_plan.tickets:
        problems = "; ".join(ticket_plan.errors) or f"{feature} has no tickets"
        raise fleet.FleetError(f"{problems}; dispatch and merge require the active ticket plan "
                               "(see capstan-plan)")
    check = dispatch.feature_check(ticket_id)
    if check:
        if dispatch.check_requires_tickets_done(ticket_id):
            unfinished = [ticket for ticket in ticket_plan.tickets
                          if ticket.status not in ("done", "ready for review")]
            if unfinished:
                ids = ", ".join(ticket.id for ticket in unfinished)
                blocked = [ticket.id for ticket in unfinished if ticket.blockers]
                detail = (f" (externally blocked: {', '.join(blocked)})"
                          if blocked else "")
                raise fleet.FleetError(
                    f"{ticket_id} checks the whole feature, but ticket(s) {ids} "
                    f"aren't done{detail}; finish them or move post-merge/follow-up "
                    f"tickets out with `capstan-ticket ticket-move --id <id> "
                    f"--from {feature} --to <dst-feature>`")
        return check
    found = [ticket for ticket in ticket_plan.tickets if ticket.id == ticket_id]
    if not found:
        raise fleet.FleetError(f"no ticket {ticket_id} in {feature}")
    return found[0]


def merge(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-merge", description="Land a passed ticket on its feature branch.")
    parser.add_argument("feature")
    parser.add_argument("ticket")
    parser.add_argument("--tickets", help="local ticket directory (overrides the backend)")
    parser.add_argument("--repo", default=".", help="repository (default: current directory)")
    parser.add_argument("--message", help="squash commit message; needed for several wip commits")
    args = parser.parse_args(argv)

    gitops.check_name("feature", args.feature)
    gitops.check_name("ticket id", args.ticket)
    repo = repo_root(args.repo)
    key = checkout_key(repo)
    backend = backends.resolve_backend(repo, key, tickets_dir=args.tickets)
    ticket = find_ticket(backend, key, args.feature, args.ticket)

    with state_lock("merge"):
        # Read under the lock, so the approvals checked are the ones merged.
        state = fleet.load_ticket_state(key, args.feature, args.ticket)
        missing = [flag for flag in GATE_FLAGS if not isinstance(state.get(flag), str)]
        if missing:
            path = fleet.ticket_state_path(key, args.feature, args.ticket)
            raise fleet.FleetError(
                f"{', '.join(missing)} missing in {path}; each names the commit that passed")
        result = gitops.merge_ticket(
            repo, args.feature, args.ticket, qa_commit=state["qa_passed"],
            deslop_commit=state["deslop_passed"],
            preserve_commits=ticket.preserve_commits, message=args.message,
            stacked_on=stacked_on(key, args.feature))
    if result["result"] == "merged":
        # capstan-cleanup removes a worktree only while it's still at the merged tip.
        with state_lock("dispatch"):
            state = fleet.load_ticket_state(key, args.feature, args.ticket)
            state["merged"] = {"tip": result["tip"], "commit": result["commit"]}
            fleet.save_ticket_state(key, args.feature, args.ticket, state)
            if fleet.review_state_path(key, args.feature).exists():
                rstate = fleet.load_review_state(key, args.feature)
                rstate.setdefault("branch_events", []).append({
                    "type": "ticket-merged",
                    "ticket": args.ticket,
                    "commit": result["commit"],
                    "at": review.utc_now(),
                })
                fleet.save_review_state(key, args.feature, rstate)
    print(json.dumps(result, indent=2))
    return MERGE_CONFLICT_EXIT if result["result"] == "conflict" else 0


def place_ticket(repo, key, feature, ticket, role, pick):
    """Match a host and set up the ticket's workspace, for its first dispatch.

    `pick(label)` picks the worker's model on a host or raises; hosts it refuses
    aren't considered, so a placement is never saved on a host that can't run
    the job. Returns the host, placement, and the model picked there.
    """
    _, fleet_hosts, counts = fleet_state()
    picks, refused = {}, []
    for host in fleet_hosts:
        if host.online and ticket.os in (hosts.ANY_OS, host.os):
            try:
                picks[host.label] = pick(host.label)
            except (fleet.FleetError, models.ModelPoolError) as error:
                refused.append(f"; {host.label}: {error}")
    fleet_hosts = [host for host in fleet_hosts if not host.online or host.label in picks]
    need = dispatch.push_need(role)
    while True:
        choice = hosts.choose_host(fleet_hosts, counts, ticket.os)
        if choice.host is None:
            raise fleet.FleetError(choice.reason + "".join(refused))
        host = choice.host
        pushes = None if need == "none" else workspaces.can_push(host, key)
        if pushes is not False or need != "required":
            break
        # Asked only of the host matching picks, so others aren't probed for nothing.
        refused.append(f"; {host.label}: its Git credentials can't push to {key}")
        fleet_hosts = [other for other in fleet_hosts if other is not host]
    base = gitops.feature_base(repo, feature, stacked_on(key, feature))
    title = f"{feature} {ticket.id}"
    workspace = workspaces.set_up(host, repo, key, feature, ticket.id, base, title)
    placement = {
        "host": host.label,
        "server_id": None if host.is_self else host.server_id,
        "workspace_id": workspace.id,
        "directory": workspace.directory,
        "checkout": workspace.checkout,
        "base": base,
        # Where the worktree started; cleanup removes an unmerged one still there.
        "start": workspace.start,
        "can_push": pushes,
        # Set when the repo's hook made the workspace, so cleanup hands it back.
        "hook_files": workspace.hook_files,
    }
    return host, placement, picks[host.label]


def check_placed_host(placement, job_os, heavy, branch):
    """Check a reused placement before launching into it.

    A heavy launch needs a free slot now; the ticket stays on its host
    (D-009), so Hamster retries later rather than moving it. When the worker
    is told its branch, the worktree must still be on it. Returns the host.
    """
    label = placement["host"]
    _, fleet_hosts, counts = fleet_state()
    host = next((host for host in fleet_hosts if host.label == label), None)
    if host is None or not host.online or not host.agents_known:
        raise fleet.FleetError(f"{label} isn't connected, or its agents can't be counted")
    if heavy and hosts.usable_slots(host, counts.get(host.server_id, 0), job_os) <= 0:
        raise fleet.FleetError(f"{label} has no free heavy slot; retry when one frees up")
    if branch:
        workspaces.check_worktree(host, placement["directory"], placement["checkout"], branch)
    return host


def feature_states(key, feature):
    """Every ticket and check state of a feature, by ID."""
    ticket_dir = fleet.STATE_ROOT / key / feature / "tickets"
    return {path.stem: fleet.load_ticket_state(key, feature, path.stem)
            for path in sorted(ticket_dir.glob("*.yaml"))}


def check_feature_not_cleaned(key, feature):
    """A cleaned-up feature's name can't start a new run.

    Its state still holds the old run's merge records, which the old finished PR
    would vouch for, letting cleanup archive the new run's workers early.
    """
    if any("cleaned_placement" in state for state in feature_states(key, feature).values()):
        raise fleet.FleetError(f"feature {feature} was already cleaned up; "
                               "give the new work its own feature name")


def dispatch_worker(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-dispatch",
        description="Start a worker for a ticket on its host and in its workspace.")
    parser.add_argument("feature")
    parser.add_argument("ticket")
    parser.add_argument("--role", required=True)
    parser.add_argument("--tickets", help="local ticket directory (overrides the backend)")
    parser.add_argument("--repo", default=".", help="repository (default: current directory)")
    parser.add_argument("--avoid-family", action="append", default=[],
                        help="model family to rule out; repeatable")
    parser.add_argument("--notes", help="a file of notes for the worker, such as QA findings")
    args = parser.parse_args(argv)

    gitops.check_name("feature", args.feature)
    pool = fleet.load_model_pool()
    if args.role not in pool["roles"]:
        parser.error(f"unknown role {args.role}; known: {', '.join(sorted(pool['roles']))}")
    brief_path = fleet.ROLES_DIR / f"{args.role}.md"
    if not brief_path.is_file():
        parser.error(f"{args.role} isn't a worker role; there's no {brief_path}")
    brief = (fleet.ROLES_DIR / "common.md").read_text() + "\n" + brief_path.read_text()
    specialty = dispatch.check_specialty(args.ticket)
    if specialty:
        spec_path = fleet.ROLES_DIR / "specialties" / f"{specialty}.md"
        if not spec_path.is_file():
            parser.error(f"unknown specialist brief: {spec_path}")
        brief += "\n" + spec_path.read_text()
    if args.notes:
        brief += "\n## From Hamster\n\n" + Path(args.notes).read_text()
    repo = repo_root(args.repo)
    key = checkout_key(repo)
    backend = backends.resolve_backend(repo, key, tickets_dir=args.tickets)
    ticket = find_ticket(backend, key, args.feature, args.ticket)
    gitops.check_name("ticket id", ticket.id)
    workload = dispatch.workload(args.role, ticket.workload)
    branch = f"wip/{args.feature}/{ticket.id}"

    # Held through the launch, so the new agent counts before another dispatch matches.
    with state_lock("dispatch"):
        check_feature_not_cleaned(key, args.feature)
        state = fleet.load_ticket_state(key, args.feature, ticket.id)
        agents = state.setdefault("agents", [])
        avoided = dispatch.families_to_avoid(args.role, agents, args.avoid_family)
        all_states = feature_states(key, args.feature)
        review_state = fleet.load_review_state(key, args.feature)

        if args.role == "implementer" and dispatch.check_kind(ticket.id) is None:
            design_problem = dispatch.design_gate_problem(review_state)
            if design_problem:
                raise fleet.FleetError(design_problem)
        if args.role == "review-consolidator":
            consolidation_problem = dispatch.consolidation_ready_problem(review_state)
            if consolidation_problem:
                raise fleet.FleetError(consolidation_problem)

        preferred_avoid = []
        if args.role in ("final-reviewer", "adversarial-reviewer",
                         "specialist-reviewer", "review-consolidator"):
            avoided = sorted({*avoided, *dispatch.dominant_families(all_states.values())})
        if args.role == "specialist-reviewer":
            preferred_avoid = dispatch.sibling_review_families(all_states, ticket.id)
        elif args.role == "adversarial-reviewer":
            preferred_avoid = dispatch.qa_families(all_states.values())

        problem = dispatch.check_role_problem(ticket.id, args.role, state)
        if problem:
            raise fleet.FleetError(problem)
        def pick(label):
            offered = host_models(label)
            # The roles that may follow this one must be able to run on the same host.
            problem = dispatch.pipeline_problem(pool, args.role, offered)
            if problem:
                raise fleet.FleetError(problem)
            role_avoids = avoided
            if args.role == "implementer":
                role_avoids = [*avoided, *dispatch.unpartnered_families(pool, offered)]
            if preferred_avoid:
                try:
                    return models.pick_model(
                        pool, args.role, offered, [*role_avoids, *preferred_avoid])
                except models.ModelPoolError:
                    pass
            return models.pick_model(pool, args.role, offered, role_avoids)

        if "placement" in state:
            # Every role for a ticket or check runs in the same workspace (D-009),
            # so a Fixer lands in the QA runner's.
            placement = state["placement"]
            if args.role in dispatch.PUSHING_ROLES and placement.get("can_push") is False:
                raise fleet.FleetError(
                    f"{placement['host']} can't push to {key}, so a {args.role} there "
                    f"couldn't hand its work back; bring {ticket.id}'s failure to the user")
            heavy = workload == hosts.HEAVY_WORKLOAD
            host = check_placed_host(placement, ticket.os, heavy, branch)
            choice = pick(placement["host"])
        else:
            host, placement, choice = place_ticket(
                repo, key, args.feature, ticket, args.role, pick)
            state["placement"] = placement
            fleet.save_ticket_state(key, args.feature, ticket.id, state)

        read_lines = backend.prepare_worker(host, key, args.feature, ticket, placement)
        provider = choice["provider"].split("/", 1)[0]
        server = ["--server", placement["server_id"]] if placement["server_id"] else []
        thinking = []
        if "thinkingOptionId" in choice:
            thinking = ["--thinking", choice["thinkingOptionId"]]
        launched = fleet.paseo(
            "launch", "--workspace", placement["workspace_id"], *server,
            "--provider", choice["provider"], *thinking,
            *dispatch.unattended_args(pool.get("unattended", {}).get(provider, {})),
            "--title", f"{args.role}: {args.feature} {ticket.id}",
            f"--label={hosts.WORKLOAD_LABEL}={workload}",
            f"--label={ROLE_LABEL}={args.role}",
            f"--label={hosts.FEATURE_LABEL}={args.feature}",
            f"--label={REPO_LABEL}={key}",
            f"--label={TICKET_LABEL}={ticket.id}",
            prompt=dispatch.worker_prompt(brief, args.feature, ticket.id, read_lines, branch,
                                          placement),
        )
        agents.append({"role": args.role, "agent_id": launched["agentId"],
                       "model": choice["provider"], "family": choice["family"],
                       "host": placement["host"], "workspace_id": placement["workspace_id"]})
        fleet.save_ticket_state(key, args.feature, ticket.id, state)

    print(json.dumps({**placement, "agent_id": launched["agentId"], **choice,
                      "avoided": avoided}, indent=2))
    return 0


def gate(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-gate",
        description="Record the commit a Deslop or QA pass approved, for capstan-merge.")
    parser.add_argument("feature")
    parser.add_argument("ticket")
    parser.add_argument("gate", choices=("deslop", "qa"))
    parser.add_argument("--commit", required=True, help="the approved or skipped wip tip on origin")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--carried-from", metavar="COMMIT",
                      help="Deslop only: carry the pass recorded at COMMIT to --commit "
                      "for a small fix round (D-024)")
    mode.add_argument("--skip-small", action="store_true",
                      help=f"Deslop only: skip for fewer than {gitops.DESLOP_SKIP_LIMIT} "
                      "changed lines and no added files")
    parser.add_argument("--repo", default=".", help="repository (default: current directory)")
    args = parser.parse_args(argv)
    if args.gate != "deslop":
        if args.carried_from:
            parser.error("--carried-from is only for the deslop gate")
        if args.skip_small:
            parser.error("--skip-small is only for the deslop gate")

    gitops.check_name("feature", args.feature)
    gitops.check_name("ticket id", args.ticket)
    repo = repo_root(args.repo)
    key = gitops.repo_key(gitops.output(repo, "config", "--get", "remote.origin.url"))
    branch = f"wip/{args.feature}/{args.ticket}"
    wip = f"refs/heads/{branch}"
    tip = gitops.origin_tip(repo, branch)
    if tip is None:
        raise fleet.FleetError(f"{wip} isn't on origin; the worker hasn't pushed it")
    if tip != args.commit:
        raise fleet.FleetError(f"origin's {wip} is at {tip}, not the passed "
                               f"{args.commit}; the pass doesn't cover what was pushed")

    if args.carried_from or args.skip_small:
        # Make the origin commit available for the ancestry or diff check.
        gitops.git(repo, "fetch", "--quiet", "origin",
                   f"+{wip}:refs/remotes/origin/{branch}")
    if args.carried_from:
        ancestry = gitops.git(repo, "merge-base", "--is-ancestor",
                              args.carried_from, args.commit, check=False)
        if ancestry.returncode != 0:
            raise fleet.FleetError(f"{args.carried_from} isn't an ancestor of {args.commit}; "
                                   "a rewritten branch needs a fresh Deslop pass")

    if args.skip_small:
        lines = gitops.check_deslop_skip(repo, args.feature, args.commit,
                                         stacked_on(key, args.feature))

    with state_lock("dispatch"):
        state = fleet.load_ticket_state(key, args.feature, args.ticket)
        if args.carried_from:
            if state.get("deslop_skipped", {}).get("commit") == args.carried_from:
                raise fleet.FleetError("a Deslop skip cannot be carried; "
                                       "rerun --skip-small or get a Deslop pass")
            if state.get("deslop_passed") != args.carried_from:
                raise fleet.FleetError(f"Deslop's recorded pass is {state.get('deslop_passed')}, "
                                       f"not {args.carried_from}; nothing to carry")
            state.setdefault("deslop_carried", []).append(
                {"from": args.carried_from, "to": args.commit})
        if args.skip_small:
            state["deslop_skipped"] = {"commit": args.commit, "lines": lines}
        elif args.gate == "deslop":
            state.pop("deslop_skipped", None)
        state[f"{args.gate}_passed"] = args.commit
        fleet.save_ticket_state(key, args.feature, args.ticket, state)
    how = f"carried from {args.carried_from} to" if args.carried_from else "passed at"
    if args.skip_small:
        how = f"skipped ({lines} changed lines) at"
    print(f"capstan-gate: {args.gate} {how} {args.commit} for {args.feature} {args.ticket}")
    return 0


def check_pr_finished(repo, key, feature, number):
    """Check the recorded PR's repository, head branch name, and state.

    `--repo` selects the repo the PR targets. The head branch name must match
    `feat/<feature>`, which a fork can also use. Cleanup trusts the PR number
    Hamster recorded for this run (D-001). Tidies, rebases, and squashes can
    change the commits without changing that number. A closed PR counts so
    dropped features can be cleaned up too.
    """
    result = subprocess.run(
        ["gh", "pr", "view", str(number), "--repo", key,
         "--json", "state,headRefName,number"],
        cwd=repo, capture_output=True, text=True)
    pr = json.loads(result.stdout) if result.returncode == 0 else {}
    if not pr:
        raise fleet.FleetError(f"no PR {number} in {key}; nothing cleaned up")
    if pr.get("headRefName") != f"feat/{feature}":
        raise fleet.FleetError(f"PR {number} in {key} is for branch "
                               f"{pr.get('headRefName')}, not feat/{feature}; "
                               "nothing cleaned up")
    if pr.get("state") not in ("MERGED", "CLOSED"):
        raise fleet.FleetError(f"PR {number} for feat/{feature} in {key} is "
                               f"{pr.get('state')}, not merged or closed; "
                               "nothing cleaned up")


def is_feature_agent(agent, key, feature):
    labels = agent["labels"]
    return (labels.get(hosts.FEATURE_LABEL) == feature and labels.get(REPO_LABEL) == key
            and labels.get(ROLE_LABEL) != "hamster")


def archive_feature_agents(snapshot, key, feature):
    """Archive this repo's workers for the feature; Hamster runs cleanup, so it stays."""
    archived = []
    for agent in snapshot["agents"]:
        if not is_feature_agent(agent, key, feature):
            continue
        is_self = agent["serverId"] == snapshot["self"]["serverId"]
        server = [] if is_self else ["--server", agent["serverId"]]
        fleet.paseo("archive-agent", "--agent", agent["id"], *server)
        archived.append(agent["id"])
    return archived


def workspace_is_empty(host, workspace_id):
    """None when nobody is left in the workspace, or why it must be kept.

    Asked live and without a label filter, since archiving a workspace archives
    every agent in it.
    """
    server = [] if host.is_self else ["--server", host.server_id]
    try:
        listed = fleet.paseo("workspace-agents", "--workspace", workspace_id, *server)
    except fleet.FleetError as error:
        return f"couldn't list who's in workspace {workspace_id}: {error}"
    if listed["agents"]:
        names = ", ".join(agent["title"] or agent["id"] for agent in listed["agents"])
        return f"workspace {workspace_id} still holds {names}"
    return None


def wip_tips(repo, feature):
    """Each `wip/<feature>/<ticket>` branch on origin, as ticket ID to commit."""
    prefix = f"refs/heads/wip/{feature}/"
    listed = gitops.output(repo, "ls-remote", "origin", f"{prefix}*")
    return {ref.removeprefix(prefix): commit
            for commit, ref in (line.split() for line in listed.splitlines())}


def ticket_keep_reason(key, feature, ticket_id, state, host, pushed=None):
    """Why a ticket's workspace can't be torn down, or None when it can.

    `pushed` maps ticket IDs to their `wip/` branch tips on origin, for an
    abandoned feature whose tickets never merged.
    """
    placement, merged = state["placement"], state.get("merged")
    # A worktree that never merged, such as a QA run that passed with no fix,
    # goes only while it's still where it started, or where origin has it.
    tip = merged["tip"] if merged else (pushed or {}).get(ticket_id, placement.get("start"))
    if tip is None:
        return "never merged"
    if host is None or not host.online:
        return f"{placement['host']} isn't connected"
    occupied = workspace_is_empty(host, placement["workspace_id"])
    if occupied:
        return occupied
    return workspaces.tear_down(host, key, feature, ticket_id, placement, tip)


def cleanup(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-cleanup",
        description="Tear down a feature after its PR merges or closes; "
                    "keep and report anything unsafe.")
    parser.add_argument("feature")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pr", type=int, metavar="NUMBER",
                      help="the feature's merged or closed PR, as Hamster recorded it")
    mode.add_argument("--abandon", action="store_true",
                      help="tear down a feature dropped before it had a PR")
    parser.add_argument("--repo", default=".", help="repository (default: current directory)")
    args = parser.parse_args(argv)

    gitops.check_name("feature", args.feature)
    repo = repo_root(args.repo)
    key = gitops.repo_key(gitops.output(repo, "config", "--get", "remote.origin.url"))
    if not args.abandon:
        check_pr_finished(repo, key, args.feature, args.pr)
    report = {"archived_agents": [], "removed": [], "kept": []}

    with state_lock("dispatch"):
        ticket_states = feature_states(key, args.feature)
        pushed = wip_tips(repo, args.feature) if args.abandon else None
        snapshot, fleet_hosts, _ = fleet_state()
        by_label = {host.label: host for host in fleet_hosts}
        report["archived_agents"] = archive_feature_agents(snapshot, key, args.feature)

        for ticket_id, state in ticket_states.items():
            if "placement" not in state:
                continue
            host = by_label.get(state["placement"]["host"])
            reason = ticket_keep_reason(key, args.feature, ticket_id, state, host, pushed)
            if reason:
                report["kept"].append({"ticket": ticket_id, "reason": reason})
            else:
                # Its workspace is gone, so a later run has nothing left to do here.
                state["cleaned_placement"] = state.pop("placement")
                fleet.save_ticket_state(key, args.feature, ticket_id, state)
                report["removed"].append(ticket_id)

    for ticket_id in wip_tips(repo, args.feature):
        report["kept"].append({"branch": f"wip/{args.feature}/{ticket_id}",
                               "reason": "still on origin, never merged"})
    print(json.dumps(report, indent=2))
    return 0


def build_matrices_from_args(args):
    matrices = {}
    if getattr(args, "compat_matrix_verified", False) or getattr(args, "compat_no_real_prev_reason", None):
        matrices["compatibility"] = {
            "verified": bool(args.compat_matrix_verified),
            "real_previous_version_used": bool(args.compat_real_prev_version),
            "no_real_previous_version_reason": args.compat_no_real_prev_reason or "",
            "unsupported_explained": bool(args.compat_unsupported_explained),
        }
    if getattr(args, "concurrency_matrix_verified", False) or getattr(args, "concurrency_deterministic", False):
        matrices["concurrency"] = {
            "verified": bool(args.concurrency_matrix_verified),
            "deterministic_sync_used": bool(args.concurrency_deterministic),
        }
    return matrices


def resolve_record_commits(repo, feature, check_id, commit_arg, base_arg, base_sha_arg,
                           stacked_base):
    """Resolve and verify feature SHA, tree SHA, base branch, base SHA, and merge base."""
    base_branch = gitops.resolve_base_branch(repo, base_arg or stacked_base)
    remote_base = f"refs/remotes/origin/{base_branch}"
    if gitops.origin_tip(repo, base_branch) is not None:
        gitops.git(repo, "fetch", "--quiet", "origin",
                   f"+refs/heads/{base_branch}:{remote_base}")
    if base_sha_arg:
        base_sha = base_sha_arg
    elif gitops.ref_exists(repo, remote_base):
        base_sha = gitops.output(repo, "rev-parse", remote_base)
    elif gitops.ref_exists(repo, f"refs/heads/{base_branch}"):
        base_sha = gitops.output(repo, "rev-parse", f"refs/heads/{base_branch}")
    else:
        raise gitops.GitError(f"cannot resolve base commit for {base_branch}; pass --base-sha")

    base_check = review.base_check_id(check_id)
    feat_branch = f"feat/{feature}"
    remote_feat = f"refs/remotes/origin/{feat_branch}"
    if base_check == "design-review":
        feature_sha = commit_arg or gitops.output(repo, "rev-parse", "HEAD")
    else:
        origin_feat = gitops.origin_tip(repo, feat_branch)
        if origin_feat is not None:
            gitops.git(repo, "fetch", "--quiet", "origin",
                       f"+refs/heads/{feat_branch}:{remote_feat}")
        if commit_arg:
            feature_sha = commit_arg
            if origin_feat is not None and commit_arg != origin_feat:
                # Allow recording against a known commit only if it exists in git;
                # freshness will immediately flag it if origin moved.
                if not gitops.ref_exists(repo, f"{commit_arg}^{{commit}}"):
                    raise gitops.GitError(
                        f"commit {commit_arg} does not exist in {repo}")
        elif origin_feat is not None:
            feature_sha = origin_feat
        else:
            raise gitops.GitError(f"origin has no {feat_branch}; pass --commit explicitly")

    feature_tree = (
        gitops.tree_sha(repo, feature_sha)
        if gitops.ref_exists(repo, f"{feature_sha}^{{commit}}") else None
    )
    merge_base_sha = (
        gitops.merge_base(repo, base_sha, feature_sha)
        if (gitops.ref_exists(repo, f"{base_sha}^{{commit}}")
            and gitops.ref_exists(repo, f"{feature_sha}^{{commit}}"))
        else base_sha
    )
    return feature_sha, feature_tree, base_branch, base_sha, merge_base_sha


def review_command(argv):
    parser = argparse.ArgumentParser(
        prog="capstan-review",
        description="Manage risk-tiered review gates, findings, and evidence freshness.")
    commands = parser.add_subparsers(dest="action", required=True)

    def add_common(cmd):
        cmd.add_argument("feature")
        cmd.add_argument("--repo", default=".", help="repository (default: current directory)")
        cmd.add_argument("--json", action="store_true")

    cfg = commands.add_parser("configure", help="set risk tier, areas, components, and required reviews")
    add_common(cfg)
    cfg.add_argument("--risk", choices=review.RISK_TIERS)
    cfg.add_argument("--risk-area", action="append", default=[], choices=review.RISK_AREAS)
    cfg.add_argument("--component", action="append", default=[], metavar="NAME=PATH")
    cfg.add_argument("--expected-lines", type=int)
    cfg.add_argument("--specialist", action="append", default=[], choices=review.SPECIALIST_CHECKS)
    cfg.add_argument("--os", dest="required_os", action="append", choices=("linux", "macos"))
    cfg.add_argument("--require-compat-matrix", action="store_true", default=None)
    cfg.add_argument("--require-concurrency-matrix", action="store_true", default=None)
    cfg.add_argument("--require-design-review", action="store_true", default=None)
    cfg.add_argument("--require-adversarial-review", action="store_true", default=None)
    cfg.add_argument("--base", help="explicit feature base branch")

    esc = commands.add_parser("escalate", help="escalate feature risk tier or add risk areas/specialists")
    add_common(esc)
    esc.add_argument("--risk", choices=review.RISK_TIERS)
    esc.add_argument("--risk-area", action="append", default=[], choices=review.RISK_AREAS)
    esc.add_argument("--specialist", action="append", default=[], choices=review.SPECIALIST_CHECKS)
    esc.add_argument("--reason", required=True)
    esc.add_argument("--by", required=True, help="actor requesting escalation")

    fadd = commands.add_parser("finding-add", help="record a structured review finding")
    add_common(fadd)
    fadd.add_argument("--id", dest="finding_id")
    fadd.add_argument("--phase", choices=review.PHASES)
    fadd.add_argument("--reviewer")
    fadd.add_argument("--severity", choices=review.SEVERITIES)
    fadd.add_argument("--title")
    fadd.add_argument("--impact")
    fadd.add_argument("--prerequisites")
    fadd.add_argument("--evidence-kind", choices=review.EVIDENCE_KINDS)
    fadd.add_argument("--evidence")
    fadd.add_argument("--component")
    fadd.add_argument("--scope-relation", choices=review.SCOPE_RELATIONS, default="in-scope")
    fadd.add_argument("--stage", dest="requirement_stage", choices=review.REQUIREMENT_STAGES,
                      default="merge")
    fadd.add_argument("--owner", default="unassigned")
    fadd.add_argument("--disposition", choices=review.DISPOSITIONS, default="open")
    fadd.add_argument("--preexisting-assessment")
    fadd.add_argument("--feature-depends-on", action="store_true")
    fadd.add_argument("--increases-consequences", action="store_true")
    fadd.add_argument("--out-of-scope-rationale")
    fadd.add_argument("--tracking-ref")
    fadd.add_argument("--authorized-by")
    fadd.add_argument("--from-json", help="JSON file (or -) with one finding dict or a list")

    fupd = commands.add_parser("finding-update", help="update finding disposition, owner, or verification")
    add_common(fupd)
    fupd.add_argument("finding_id")
    fupd.add_argument("--severity", choices=review.SEVERITIES)
    fupd.add_argument("--scope-relation", choices=review.SCOPE_RELATIONS)
    fupd.add_argument("--stage", dest="requirement_stage", choices=review.REQUIREMENT_STAGES)
    fupd.add_argument("--disposition", choices=review.DISPOSITIONS)
    fupd.add_argument("--owner")
    fupd.add_argument("--verification-status", choices=review.VERIFICATION_STATUSES)
    fupd.add_argument("--fixed-in", dest="fixed_in_commit",
                      help="commit SHA where fix landed (optional for design-review)")
    fupd.add_argument("--fixed-in-revision",
                      help="non-git revision or note for design-review fixes")
    fupd.add_argument("--verified-at", dest="verified_at_commit",
                      help="commit SHA where fix was verified (optional for design-review)")
    fupd.add_argument("--verified-at-revision",
                      help="non-git verification reference for design-review fixes")
    fupd.add_argument("--regression-coverage")
    fupd.add_argument("--regression-not-practical", dest="regression_not_practical_reason")
    fupd.add_argument("--out-of-scope-rationale")
    fupd.add_argument("--tracking-ref")
    fupd.add_argument("--preexisting-assessment")
    fupd.add_argument("--feature-depends-on", action=argparse.BooleanOptionalAction, default=None)
    fupd.add_argument("--increases-consequences", action=argparse.BooleanOptionalAction, default=None)
    fupd.add_argument("--authorized-by", help="human authorizer when deferring/downgrading blocking items")

    arisk = commands.add_parser("accept-risk", help="record explicit human-authorized risk acceptance")
    add_common(arisk)
    arisk.add_argument("finding_id")
    arisk.add_argument("--authorized-by", required=True)
    arisk.add_argument("--rationale", required=True)
    arisk.add_argument("--mitigation", required=True)
    arisk.add_argument("--reevaluation", dest="reevaluation_condition", required=True)

    flist = commands.add_parser("findings", help="list structured findings for a feature")
    add_common(flist)
    flist.add_argument("--phase", choices=review.PHASES)
    flist.add_argument("--severity", choices=review.SEVERITIES)
    flist.add_argument("--disposition", choices=review.DISPOSITIONS)
    flist.add_argument("--stage", dest="requirement_stage", choices=review.REQUIREMENT_STAGES)

    rec = commands.add_parser("record", help="record a feature-level review/QA verdict bound to SHAs")
    add_common(rec)
    rec.add_argument("check_id", help="feature check ID, e.g. design-review, qa-linux, review-backend")
    rec.add_argument("--result", required=True, choices=review.VERDICTS)
    rec.add_argument("--role", help="Capstan role (default: inferred from check_id)")
    rec.add_argument("--commit", help="evaluated feature commit SHA (default: origin/feat/<feature>)")
    rec.add_argument("--base", help="base branch (default: feature.yaml base or origin default)")
    rec.add_argument("--base-sha", help="evaluated base commit SHA (default: origin/<base>)")
    rec.add_argument("--path", dest="evaluated_paths", action="append",
                     help="evaluated path/glob; repeatable (default: component paths or '*')")
    rec.add_argument("--model")
    rec.add_argument("--family")
    rec.add_argument("--report", help="path to reviewer report Markdown for contradiction check")
    rec.add_argument("--notes")
    rec.add_argument("--compat-matrix-verified", action="store_true")
    rec.add_argument("--compat-real-prev-version", action="store_true")
    rec.add_argument("--compat-no-real-prev-reason")
    rec.add_argument("--compat-unsupported-explained", action="store_true")
    rec.add_argument("--concurrency-matrix-verified", action="store_true")
    rec.add_argument("--concurrency-deterministic", action="store_true")

    fresh = commands.add_parser("freshness", help="inspect review freshness and base-branch drift")
    add_common(fresh)
    fresh.add_argument("--base", help="override base branch")
    fresh.add_argument("--no-fetch", action="store_true")

    chk = commands.add_parser("check", help="evaluate the feature-level approval gate")
    add_common(chk)
    chk.add_argument("--stage", choices=review.GATE_STAGES, default="pr")
    chk.add_argument("--base", help="override base branch")
    chk.add_argument("--no-fetch", action="store_true")

    rstat = commands.add_parser("status", help="summarize risk profile, required checks, and findings")
    add_common(rstat)

    args = parser.parse_args(argv)
    gitops.check_name("feature", args.feature)
    repo = repo_root(args.repo)
    key = checkout_key(repo, allow_local=True)

    match args.action:
        case "configure":
            with state_lock("dispatch"):
                rstate = review.configure_review(
                    fleet.load_review_state(key, args.feature),
                    risk=args.risk,
                    risk_areas=args.risk_area,
                    components=parse_components(args.component),
                    expected_lines=args.expected_lines,
                    extra_specialists=args.specialist,
                    required_os=args.required_os,
                    require_compat_matrix=args.require_compat_matrix,
                    require_concurrency_matrix=args.require_concurrency_matrix,
                    require_design_review=args.require_design_review,
                    require_adversarial_review=args.require_adversarial_review,
                    base=args.base,
                )
                if args.base is not None:
                    record_base(repo, args.feature, args.base)
                fleet.save_review_state(key, args.feature, rstate)
            summary = {
                "feature": args.feature,
                "risk": rstate["risk"],
                "risk_areas": rstate["risk_areas"],
                "required_checks": review.required_feature_checks(rstate),
                "required_matrices": review.required_matrices(rstate),
                "components": rstate["components"],
            }
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                req = summary["required_checks"]
                print(f"Feature {args.feature}: risk={rstate['risk']} "
                      f"areas={','.join(rstate['risk_areas']) or 'none'}")
                print(f"  design: {', '.join(req['design']) or 'none'}")
                print(f"  qa: {', '.join(req['qa']) or 'none'}")
                print(f"  independent: {', '.join(req['independent']) or 'none'}")
                print(f"  consolidation: {', '.join(req['consolidation']) or 'none'}")
            return 0

        case "escalate":
            with state_lock("dispatch"):
                rstate = review.escalate_review(
                    fleet.load_review_state(key, args.feature),
                    reason=args.reason,
                    by=args.by,
                    risk=args.risk,
                    risk_areas=args.risk_area,
                    extra_specialists=args.specialist,
                )
                fleet.save_review_state(key, args.feature, rstate)
            if args.json:
                print(json.dumps({
                    "risk": rstate["risk"],
                    "risk_areas": rstate["risk_areas"],
                    "required_checks": review.required_feature_checks(rstate),
                    "escalation": rstate["escalations"][-1],
                }, indent=2))
            else:
                print(f"Escalated {args.feature} to risk={rstate['risk']} "
                      f"(by {args.by}: {args.reason})")
            return 0

        case "finding-add":
            with state_lock("dispatch"):
                rstate = fleet.load_review_state(key, args.feature)
                added = []
                if args.from_json:
                    payload = json.loads(ticket_text(args.from_json))
                    items = payload if isinstance(payload, list) else [payload]
                    for item in items:
                        rstate, entry = review.add_finding(
                            rstate,
                            finding_id=item.get("id"),
                            phase=item["phase"],
                            reviewer=item["reviewer"],
                            severity=item["severity"],
                            title=item["title"],
                            impact=item["impact"],
                            prerequisites=item["prerequisites"],
                            evidence_kind=item["evidence_kind"],
                            evidence=item["evidence"],
                            component=item["component"],
                            scope_relation=item.get("scope_relation", "in-scope"),
                            requirement_stage=item.get("requirement_stage", "merge"),
                            owner=item.get("owner", "unassigned"),
                            disposition=item.get("disposition", "open"),
                            preexisting_assessment=item.get("preexisting_assessment"),
                            feature_depends_on=item.get("feature_depends_on", False),
                            increases_consequences=item.get("increases_consequences", False),
                            out_of_scope_rationale=item.get("out_of_scope_rationale"),
                            tracking_ref=item.get("tracking_ref"),
                            deferred_by=item.get("deferred_by"),
                            fixed_in_commit=item.get("fixed_in_commit"),
                            fixed_in_revision=item.get("fixed_in_revision"),
                            verified_at_commit=item.get("verified_at_commit"),
                            verified_at_revision=item.get("verified_at_revision"),
                            verification_status=item.get("verification_status", "unverified"),
                            regression_coverage=item.get("regression_coverage"),
                            regression_not_practical_reason=item.get("regression_not_practical_reason"),
                            risk_acceptance=item.get("risk_acceptance"),
                        )
                        added.append(entry)
                else:
                    missing_opts = [
                        name for name in ("phase", "reviewer", "severity", "title",
                                          "impact", "prerequisites", "evidence_kind",
                                          "evidence", "component")
                        if not getattr(args, name)
                    ]
                    if missing_opts:
                        raise review.ReviewError(
                            "missing required option(s): "
                            + ", ".join(f"--{opt.replace('_', '-')}" for opt in missing_opts))
                    rstate, entry = review.add_finding(
                        rstate,
                        finding_id=args.finding_id,
                        phase=args.phase,
                        reviewer=args.reviewer,
                        severity=args.severity,
                        title=args.title,
                        impact=args.impact,
                        prerequisites=args.prerequisites,
                        evidence_kind=args.evidence_kind,
                        evidence=args.evidence,
                        component=args.component,
                        scope_relation=args.scope_relation,
                        requirement_stage=args.requirement_stage,
                        owner=args.owner,
                        disposition=args.disposition,
                        preexisting_assessment=args.preexisting_assessment,
                        feature_depends_on=args.feature_depends_on,
                        increases_consequences=args.increases_consequences,
                        out_of_scope_rationale=args.out_of_scope_rationale,
                        tracking_ref=args.tracking_ref,
                        deferred_by=args.authorized_by,
                    )
                    added.append(entry)
                fleet.save_review_state(key, args.feature, rstate)
            if args.json:
                print(json.dumps(added if len(added) > 1 else added[0], indent=2))
            else:
                for entry in added:
                    print(f"Recorded {entry['id']} ({entry['severity']}, {entry['evidence_kind']}): "
                          f"{entry['title']}")
            return 0

        case "finding-update":
            updates = {
                "severity": args.severity,
                "scope_relation": args.scope_relation,
                "requirement_stage": args.requirement_stage,
                "disposition": args.disposition,
                "owner": args.owner,
                "verification_status": args.verification_status,
                "fixed_in_commit": args.fixed_in_commit,
                "fixed_in_revision": args.fixed_in_revision,
                "verified_at_commit": args.verified_at_commit,
                "verified_at_revision": args.verified_at_revision,
                "regression_coverage": args.regression_coverage,
                "regression_not_practical_reason": args.regression_not_practical_reason,
                "out_of_scope_rationale": args.out_of_scope_rationale,
                "tracking_ref": args.tracking_ref,
                "preexisting_assessment": args.preexisting_assessment,
                "feature_depends_on": args.feature_depends_on,
                "increases_consequences": args.increases_consequences,
                "authorized_by": args.authorized_by,
            }
            updates = {k: v for k, v in updates.items() if v is not None}
            with state_lock("dispatch"):
                rstate, entry = review.update_finding(
                    fleet.load_review_state(key, args.feature), args.finding_id, updates)
                fleet.save_review_state(key, args.feature, rstate)
            if args.json:
                print(json.dumps(entry, indent=2))
            else:
                print(f"Updated {entry['id']}: disposition={entry['disposition']} "
                      f"verification={entry['verification_status']}")
            return 0

        case "accept-risk":
            with state_lock("dispatch"):
                rstate, entry = review.accept_risk(
                    fleet.load_review_state(key, args.feature),
                    args.finding_id,
                    authorized_by=args.authorized_by,
                    rationale=args.rationale,
                    mitigation=args.mitigation,
                    reevaluation_condition=args.reevaluation_condition,
                )
                fleet.save_review_state(key, args.feature, rstate)
            if args.json:
                print(json.dumps(entry, indent=2))
            else:
                print(f"Accepted risk on {entry['id']} (authorized by {args.authorized_by})")
            return 0

        case "findings":
            rstate = fleet.load_review_state(key, args.feature)
            items = list(rstate.get("findings", ()))
            if args.phase:
                items = [i for i in items if i.get("phase") == args.phase]
            if args.severity:
                items = [i for i in items if i.get("severity") == args.severity]
            if args.disposition:
                items = [i for i in items if i.get("disposition") == args.disposition]
            if args.requirement_stage:
                items = [i for i in items if i.get("requirement_stage") == args.requirement_stage]
            if args.json:
                print(json.dumps(items, indent=2))
            elif not items:
                print("No findings.")
            else:
                print(f"{'ID':<8} {'SEV':<9} {'STAGE':<10} {'DISP':<22} {'VERIF':<11} TITLE")
                for item in items:
                    print(f"{item['id']:<8} {item['severity']:<9} "
                          f"{item['requirement_stage']:<10} {item['disposition']:<22} "
                          f"{item['verification_status']:<11} {item['title']}")
            return 0

        case "record":
            report_text = Path(args.report).read_text(encoding="utf-8") if args.report else None
            feat_sha, feat_tree, base_branch, base_sha, mb_sha = resolve_record_commits(
                repo, args.feature, args.check_id, args.commit, args.base, args.base_sha,
                stacked_on(key, args.feature))
            model_name, family_name = args.model, args.family
            if not model_name or not family_name:
                tstate = fleet.load_ticket_state(key, args.feature, args.check_id)
                agents = tstate.get("agents", [])
                if agents:
                    model_name = model_name or agents[-1].get("model")
                    family_name = family_name or agents[-1].get("family")
            with state_lock("dispatch"):
                rstate, entry = review.record_evidence(
                    fleet.load_review_state(key, args.feature),
                    check_id=args.check_id,
                    result=args.result,
                    feature_sha=feat_sha,
                    feature_tree=feat_tree,
                    base_branch=base_branch,
                    base_sha=base_sha,
                    merge_base_sha=mb_sha,
                    role=args.role,
                    evaluated_paths=args.evaluated_paths,
                    model=model_name,
                    family=family_name,
                    report_text=report_text,
                    matrices=build_matrices_from_args(args),
                    notes=args.notes,
                )
                fleet.save_review_state(key, args.feature, rstate)
            if args.json:
                print(json.dumps(entry, indent=2))
            else:
                print(f"Recorded {entry['check_id']}={entry['result']} "
                      f"(feat={feat_sha[:12]} base={base_branch}@{base_sha[:12]})")
            return 0

        case "freshness":
            rstate = fleet.load_review_state(key, args.feature)
            git_facts = gitops.inspect_branch_state(
                repo, args.feature, rstate,
                stacked_on=args.base or stacked_on(key, args.feature),
                fetch=not args.no_fetch)
            report = review.evaluate_freshness(rstate, git_facts)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                print(f"Feature {args.feature}: feat={report['current_feature_sha'][:12]} "
                      f"base={report['current_base_branch']}@{report['current_base_sha'][:12]} "
                      f"merge_clean={'yes' if report['merge_clean'] else 'NO'}")
                for chk_name, info in report["fresh"].items():
                    print(f"  FRESH  {chk_name} ({info['check_id']}): {info['reason']}")
                for chk_name, info in report["stale"].items():
                    print(f"  STALE  {chk_name} ({info['check_id']}): {'; '.join(info['reasons'])}")
                for sf in report["stale_findings"]:
                    print(f"  STALE-FIX {sf['id']}: {sf['reason']}")
            has_drift = bool(report["stale"] or report["stale_findings"] or not report["merge_clean"])
            return 1 if has_drift else 0

        case "check":
            rstate = fleet.load_review_state(key, args.feature)
            git_facts = None
            if args.stage != "design":
                git_facts = gitops.inspect_branch_state(
                    repo, args.feature, rstate,
                    stacked_on=args.base or stacked_on(key, args.feature),
                    fetch=not args.no_fetch)
            gate_result = review.evaluate_gate(rstate, stage=args.stage, git_facts=git_facts)
            if args.json:
                print(json.dumps(gate_result, indent=2))
            else:
                print(f"Gate ({args.stage}) for {args.feature}: {gate_result['verdict']}")
                for reason in gate_result.get("blocked_reasons", gate_result.get("reasons", ())):
                    if gate_result["verdict"] == "BLOCKED":
                        print(f"  BLOCKED: {reason}")
                for reason in gate_result.get("failure_reasons", ()):
                    print(f"  FAIL: {reason}")
                if gate_result["verdict"] == "FAIL" and "reasons" in gate_result:
                    for reason in gate_result["reasons"]:
                        print(f"  FAIL: {reason}")
            if gate_result["verdict"] == "PASS":
                return 0
            return 2 if gate_result["verdict"] == "BLOCKED" else 1

        case "status":
            rstate = fleet.load_review_state(key, args.feature)
            req = review.required_feature_checks(rstate)
            latest = review.latest_evidence_by_check(rstate)
            issues = review.unresolved_findings(rstate, stage="merge")
            summary = {
                "feature": args.feature,
                "risk": rstate.get("risk", "low"),
                "risk_areas": rstate.get("risk_areas", []),
                "required_checks": req,
                "required_matrices": review.required_matrices(rstate),
                "latest_evidence": {k: {"check_id": v["check_id"], "result": v["result"],
                                        "feature_sha": v["feature_sha"],
                                        "base_sha": v.get("base_sha")}
                                    for k, v in latest.items()},
                "findings": {
                    "total": len(rstate.get("findings", ())),
                    "blocked": len(issues["blocked"]),
                    "unresolved_blocking_or_high": len(issues["blocking"]),
                    "accepted_risk": len(issues["accepted_risk"]),
                    "deferred_out_of_scope": len(issues["deferred_out_of_scope"]),
                },
            }
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                print(f"Feature {args.feature} (risk={summary['risk']})")
                print(f"  Required checks: design={req['design']}, qa={req['qa']}, "
                      f"independent={req['independent']}, consolidation={req['consolidation']}")
                print(f"  Findings: total={summary['findings']['total']}, "
                      f"blocked={summary['findings']['blocked']}, "
                      f"open_blocking_high={summary['findings']['unresolved_blocking_or_high']}, "
                      f"accepted_risk={summary['findings']['accepted_risk']}")
            return 0
    return 0


COMMANDS = {
    "capstan-match": match,
    "capstan-status": status,
    "capstan-host-add": host_add,
    "capstan-handoff": handoff,
    "capstan-plan": plan,
    "capstan-ticket": ticket_command,
    "capstan-model": model,
    "capstan-merge": merge,
    "capstan-dispatch": dispatch_worker,
    "capstan-cleanup": cleanup,
    "capstan-gate": gate,
    "capstan-review": review_command,
}


def main():
    command, *argv = sys.argv[1:]
    try:
        return COMMANDS[command](argv)
    except (fleet.FleetError, gitops.GitError, models.ModelPoolError,
            dispatch.DispatchError, backends.BackendError, document.DocumentError,
            review.ReviewError) as error:
        print(f"{command}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
