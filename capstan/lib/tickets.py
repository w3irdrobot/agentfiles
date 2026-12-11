"""Validate a ticket plan and find the tickets Hamster can start.

Works on frontmatter that has already been parsed, so it runs and tests without
PyYAML. `ticket_files.py` reads the documents.
"""

from dataclasses import dataclass, field
import re


STATUSES = ("planned", "blocked", "in progress", "checks pending", "ready for review", "done")
JOB_OSES = ("any", "linux", "macos")
WORKLOADS = ("heavy", "light")
DEFAULTS = {"os": "any", "workload": "heavy", "preserve_commits": False}
# The frontmatter fields ticket_create and ticket_update accept, in file order.
TICKET_WRITE_FIELDS = ("status", "depends_on", "blockers", "os", "workload",
                       "preserve_commits")

FRONTMATTER_FENCE = "---"
BODY_FRONTMATTER_ERROR = (
    "a body can't start with a `---` frontmatter header; settings go in flags")


def body_starts_with_frontmatter(text):
    """Whether a body's first line is a frontmatter fence.

    Ticket and doc bodies are Markdown only; a leading `---` usually means
    someone pasted frontmatter, whose settings belong in command flags.
    """
    lines = text.splitlines()
    return bool(lines) and lines[0].rstrip() == FRONTMATTER_FENCE

# Ticket IDs are alphanumeric with dashes between the groups: `001`, `ENG-142`.
# They name branches and files, so no spaces, underscores, or leading dashes.
# fullmatch, not `$`: `$` would let a trailing newline through.
TICKET_ID = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
# Stand-in IDs for feature checks (D-022): `qa-linux`, `qa-macos`, `final-review`,
# and a `-2` rerun. A ticket can never take one of these names.
FEATURE_CHECK = re.compile(r"(?:qa-(?P<os>linux|macos)|final-review)(?:-[0-9]+)?")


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


def id_problems(ticket_id):
    """Why `ticket_id` can't name a ticket; an empty list when it can.

    The reserved feature-check names keep a check's stand-in ID from ever
    colliding with a real ticket (D-022).
    """
    if not isinstance(ticket_id, str):
        return ['id must be a quoted string such as "001"']
    if not TICKET_ID.fullmatch(ticket_id):
        return [f"id {ticket_id!r} may use only letters and digits, with dashes "
                'between the groups, such as "001" or "ENG-142"']
    if FEATURE_CHECK.fullmatch(ticket_id):
        return [f"id {ticket_id} is reserved for feature checks"]
    return []


def file_problems(file, ticket_id):
    """The file must be named `<id>-<slug>.md`; sources without a file have no rule."""
    if not file:
        return []
    prefix = f"{ticket_id}-"
    has_slug = len(file) > len(prefix) + len(".md")
    if not file.startswith(prefix) or not file.endswith(".md") or not has_slug:
        return [f"id {ticket_id} doesn't match the file name"]
    return []


def field_problems(file, frontmatter):
    """Problems with one ticket's own fields, before looking at the others."""
    problems = []
    ticket_id = frontmatter.get("id")
    problems += id_problems(ticket_id)
    if not problems:
        problems += file_problems(file, ticket_id)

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
    return [f"{file or ticket_id}: {problem}" for problem in problems]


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
            first = by_id[ticket.id]
            problems.append(
                f"duplicate id {ticket.id} in {first.file or first.id} "
                f"and {ticket.file or ticket.id}")
        by_id[ticket.id] = ticket

    for ticket in tickets:
        # External backends have no file name, so their ID names the source.
        source = ticket.file or ticket.id
        if ticket.id in ticket.depends_on:
            problems.append(f"{source}: depends on itself")
        repeated = sorted({d for d in ticket.depends_on if ticket.depends_on.count(d) > 1})
        if repeated:
            problems.append(f"{source}: lists dependency {', '.join(repeated)} more than once")
        missing = [dependency for dependency in ticket.depends_on if dependency not in by_id]
        if missing:
            problems.append(f"{source}: depends on missing ticket(s) {', '.join(missing)}")
        has_no_reason = not ticket.depends_on and not ticket.blockers
        if ticket.status == "blocked" and has_no_reason:
            problems.append(f"{source}: blocked with no depends_on or blockers")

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
