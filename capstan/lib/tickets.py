"""Validate a ticket plan and find the tickets Hamster can start.

Works on frontmatter that has already been parsed, so it runs and tests without
PyYAML. `ticket_files.py` reads the documents.
"""

from dataclasses import dataclass, field


STATUSES = ("planned", "blocked", "in progress", "checks pending", "ready for review", "done")
JOB_OSES = ("any", "linux", "macos")
WORKLOADS = ("heavy", "light")
DEFAULTS = {"os": "any", "workload": "heavy", "preserve_commits": False}


@dataclass
class Ticket:
    id: str
    file: str
    title: str
    status: str
    depends_on: list
    blockers: list
    os: str = DEFAULTS["os"]
    workload: str = DEFAULTS["workload"]
    preserve_commits: bool = DEFAULTS["preserve_commits"]


@dataclass
class Plan:
    tickets: list = field(default_factory=list)
    errors: list = field(default_factory=list)


def is_list_of_strings(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def field_problems(file, frontmatter):
    """Problems with one ticket's own fields, before looking at the others."""
    problems = []
    ticket_id = frontmatter.get("id")
    file_prefix = file.split("-", 1)[0]
    if not isinstance(ticket_id, str):
        problems.append('id must be a quoted string such as "001"')
    elif ticket_id != file_prefix:
        problems.append(f"id {ticket_id} doesn't match the file name")

    if frontmatter.get("status") not in STATUSES:
        problems.append(f"status must be one of: {', '.join(STATUSES)}")
    for list_field in ("depends_on", "blockers"):
        if not is_list_of_strings(frontmatter.get(list_field)):
            problems.append(f"{list_field} must be a list of non-empty strings, or []")

    if frontmatter.get("os", DEFAULTS["os"]) not in JOB_OSES:
        problems.append(f"os must be one of: {', '.join(JOB_OSES)}")
    if frontmatter.get("workload", DEFAULTS["workload"]) not in WORKLOADS:
        problems.append(f"workload must be one of: {', '.join(WORKLOADS)}")
    if not isinstance(frontmatter.get("preserve_commits", False), bool):
        problems.append("preserve_commits must be true or false")
    return [f"{file}: {problem}" for problem in problems]


def ticket_from(file, title, frontmatter):
    return Ticket(
        id=frontmatter["id"],
        file=file,
        title=title,
        status=frontmatter["status"],
        depends_on=frontmatter["depends_on"],
        blockers=frontmatter["blockers"],
        os=frontmatter.get("os", DEFAULTS["os"]),
        workload=frontmatter.get("workload", DEFAULTS["workload"]),
        preserve_commits=frontmatter.get("preserve_commits", DEFAULTS["preserve_commits"]),
    )


def reference_problems(tickets):
    problems = []
    by_id = {}
    for ticket in tickets:
        if ticket.id in by_id:
            first_file = by_id[ticket.id].file
            problems.append(f"duplicate id {ticket.id} in {first_file} and {ticket.file}")
        by_id[ticket.id] = ticket

    for ticket in tickets:
        if ticket.id in ticket.depends_on:
            problems.append(f"{ticket.file}: depends on itself")
        repeated = sorted({d for d in ticket.depends_on if ticket.depends_on.count(d) > 1})
        if repeated:
            problems.append(f"{ticket.file}: lists dependency {', '.join(repeated)} more than once")
        missing = [dependency for dependency in ticket.depends_on if dependency not in by_id]
        if missing:
            problems.append(f"{ticket.file}: depends on missing ticket(s) {', '.join(missing)}")
        has_no_reason = not ticket.depends_on and not ticket.blockers
        if ticket.status == "blocked" and has_no_reason:
            problems.append(f"{ticket.file}: blocked with no depends_on or blockers")

    cycle = find_cycle(by_id)
    if cycle:
        problems.append("dependency cycle: " + " -> ".join(cycle))
    return problems


def find_cycle(by_id):
    """One dependency cycle as a list of IDs, or None."""
    visiting, finished = set(), set()

    def visit(ticket_id, path):
        if ticket_id in finished or ticket_id not in by_id:
            return None
        if ticket_id in visiting:
            return path[path.index(ticket_id):] + [ticket_id]
        visiting.add(ticket_id)
        for dependency in by_id[ticket_id].depends_on:
            cycle = visit(dependency, path + [ticket_id])
            if cycle:
                return cycle
        visiting.discard(ticket_id)
        finished.add(ticket_id)
        return None

    for ticket_id in sorted(by_id):
        cycle = visit(ticket_id, [])
        if cycle:
            return cycle
    return None


def build_plan(documents):
    """Validate `(file, title, frontmatter)` documents into a Plan."""
    plan = Plan()
    for file, title, frontmatter in documents:
        problems = field_problems(file, frontmatter)
        if problems:
            plan.errors.extend(problems)
            continue
        plan.tickets.append(ticket_from(file, title, frontmatter))
    plan.errors.extend(reference_problems(plan.tickets))
    return plan


def available(plan):
    """Tickets Hamster may start: planned, unblocked, every dependency done.

    A plan with any error has nothing available; a broken plan isn't evidence
    that work can start.
    """
    if plan.errors:
        return []
    done = {ticket.id for ticket in plan.tickets if ticket.status == "done"}
    ready = []
    for ticket in plan.tickets:
        is_planned = ticket.status == "planned"
        dependencies_done = all(dependency in done for dependency in ticket.depends_on)
        if is_planned and not ticket.blockers and dependencies_done:
            ready.append(ticket)
    return ready
