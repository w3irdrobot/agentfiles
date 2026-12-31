"""Decisions `capstan-dispatch` makes about a worker before launching it.

Pure, so they test without Paseo or PyYAML; cli.py does the I/O.
"""

from collections import Counter
import json

import review
import tickets

# Roles that build or test, and so use a build slot when the ticket is heavy.
SLOT_ROLES = {"implementer", "fixer", "ticket-qa", "cross-os-qa"}
# A role must come from a different model family than these roles on the ticket.
DIFFERENT_FAMILY_FROM = {"ticket-qa": "implementer", "implementer": "ticket-qa"}
# Roles that can't launch until the role they must differ from is recorded.
NEEDS_OTHER_ROLE = {"ticket-qa"}
# Runs over the whole feature branch after every ticket merges (D-010). The
# names are reserved, so a ticket ID can never collide with one. A `-2` and so
# on names a rerun that needs its own workspace.
FEATURE_CHECK = tickets.FEATURE_CHECK


def workload(role, ticket_workload):
    return ticket_workload if role in SLOT_ROLES else "light"


class DispatchError(ValueError):
    pass


def families_to_avoid(role, agents, requested=()):
    """`requested` plus the families of any role this one must differ from.

    Ticket QA is refused when no Implementer is recorded, since then the rule
    would silently not apply. A replacement Implementer avoids any QA's family.
    """
    avoided = set(requested)
    other_role = DIFFERENT_FAMILY_FROM.get(role)
    if other_role:
        families = {agent["family"] for agent in agents if agent["role"] == other_role}
        if not families and role in NEEDS_OTHER_ROLE:
            raise DispatchError(f"no {other_role} is recorded for this ticket, so {role} "
                                "can't be kept to a different model family")
        avoided |= families
    return sorted(avoided)


def check_kind(check_id):
    """Category of a reserved feature-check ID, or None for ordinary tickets."""
    found = FEATURE_CHECK.fullmatch(check_id)
    if not found:
        return None
    if found["os"]:
        return "qa"
    if found["specialty"]:
        return "specialist"
    base = review.base_check_id(check_id)
    if base in ("design-review", "final-review", "adversarial-review"):
        return base
    if base == "review-consolidation":
        return "consolidation"
    return None


def check_specialty(check_id):
    """The specialty name (`backend`, `db`, `client`, `compat`, `concurrency`), or None."""
    found = FEATURE_CHECK.fullmatch(check_id)
    return found["specialty"] if found else None


def check_requires_tickets_done(check_id):
    """Whether this feature check requires every planned ticket to be done first."""
    return check_kind(check_id) != "design-review"


def feature_check(check_id):
    """A ticket standing in for a feature check, or None if `check_id` isn't one.

    It gives a check the same placement, gates, and merge path as a ticket, so a
    Fixer's change in a QA runner's workspace lands like any other.
    """
    found = FEATURE_CHECK.fullmatch(check_id)
    if not found:
        return None
    job_os = found["os"] or "any"
    return tickets.Ticket(
        id=check_id, file=None, title=check_id, status="in progress",
        depends_on=[], blockers=[], os=job_os,
        workload="heavy" if found["os"] else "light")


# Roles that push their branch, so their host's credentials must allow it.
PUSHING_ROLES = {"implementer", "deslop", "fixer"}


def push_need(first_role):
    """How placing for `first_role` treats push access: `required` excludes hosts
    that can't push, `recorded` notes it for a later Fixer, `none` skips asking."""
    if first_role in PUSHING_ROLES:
        return "required"
    return "recorded" if first_role == "cross-os-qa" else "none"


# The roles each kind of feature check accepts. A QA check starts with its QA
# runner; a Fixer and Deslop only work where it found something.
CHECK_ROLES = {
    "design-review": ("design-reviewer",),
    "qa": ("cross-os-qa", "fixer", "deslop"),
    "final-review": ("final-reviewer",),
    "adversarial-review": ("adversarial-reviewer",),
    "specialist": ("specialist-reviewer",),
    "consolidation": ("review-consolidator",),
}
CHECK_FIRST_ROLE = {
    "design-review": "design-reviewer",
    "qa": "cross-os-qa",
    "final-review": "final-reviewer",
    "adversarial-review": "adversarial-reviewer",
    "specialist": "specialist-reviewer",
    "consolidation": "review-consolidator",
}


def check_role_problem(ticket_id, role, state):
    """Why `role` can't run on this feature check now, or None (also for tickets)."""
    kind = check_kind(ticket_id)
    if not kind:
        return None
    if role not in CHECK_ROLES[kind]:
        return f"{role} doesn't run on {ticket_id}; it takes {', '.join(CHECK_ROLES[kind])}"
    first = CHECK_FIRST_ROLE[kind]
    started = any(agent["role"] == first for agent in state.get("agents", []))
    if role != first and not started:
        return f"{ticket_id} has no {first} run yet for {role} to work in"
    return None


def design_gate_problem(review_state):
    """Why implementation tickets cannot start yet, or None when allowed."""
    if not review_state:
        return None
    gate = review.evaluate_design_gate(review_state)
    if gate["verdict"] == "PASS":
        return None
    return (
        f"design gate is {gate['verdict']}; implementation cannot start until "
        f"resolved: {'; '.join(gate['reasons'])}"
    )


def consolidation_ready_problem(review_state):
    """Why `review-consolidation` cannot run yet, or None when independent reviews are done."""
    if not review_state:
        return None
    req = review.required_feature_checks(review_state)
    latest = review.latest_evidence_by_check(review_state)
    missing = [check for check in req["independent"] if check not in latest]
    if missing:
        return (
            "independent reviewers must finish before review-consolidation starts; "
            f"still missing: {', '.join(missing)}"
        )
    return None


def sibling_review_families(ticket_states_by_id, current_check_id):
    """Model families already used by sibling independent specialist/adversarial reviews."""
    current_base = review.base_check_id(current_check_id)
    families = set()
    for check_id, state in ticket_states_by_id.items():
        if review.base_check_id(check_id) == current_base:
            continue
        if check_kind(check_id) in ("specialist", "adversarial-review"):
            for agent in state.get("agents", ()):
                if agent.get("family"):
                    families.add(agent["family"])
    return sorted(families)


def qa_families(ticket_states):
    """Model families used by ordinary QA roles (ticket-qa and cross-os-qa)."""
    families = set()
    for state in ticket_states:
        for agent in state.get("agents", ()):
            if agent.get("role") in ("ticket-qa", "cross-os-qa") and agent.get("family"):
                families.add(agent["family"])
    return sorted(families)


def offered_families(pool, role, offered):
    excluded = set(pool["excluded"])
    return {pool["models"][model]["family"] for model in pool["roles"][role]
            if model in offered and model not in excluded}


# The roles that may have to follow the first one on the same host (D-009).
FOLLOWING_ROLES = {"implementer": ("deslop",), "cross-os-qa": ("fixer", "deslop")}


def pipeline_problem(pool, first_role, offered):
    """Why a host can't run the roles that may follow `first_role` there, or None.

    A ticket or check stays on its first host, so a fix round needs its Fixer
    and Deslop models there too. Ticket QA's family is handled by
    `unpartnered_families`.
    """
    missing = [role for role in FOLLOWING_ROLES.get(first_role, ())
               if not offered_families(pool, role, offered)]
    if missing:
        return f"offers no {' or '.join(missing)} model"
    return None


def unpartnered_families(pool, offered):
    """Implementer families this host has no Ticket QA model from another family for."""
    qa = offered_families(pool, "ticket-qa", offered)
    return sorted(family for family in offered_families(pool, "implementer", offered)
                  if not qa - {family})


def dominant_families(ticket_states):
    """The families that implemented the most tickets, for the Final Reviewer to avoid.

    Each ticket counts once per family that implemented it, so a replaced
    Implementer counts for both families. When multiple implementing families all
    have the same count, none dominates; otherwise, every top-count family does.
    """
    counts = Counter()
    for state in ticket_states:
        counts.update({agent["family"] for agent in state.get("agents", [])
                       if agent["role"] == "implementer"})
    if not counts:
        return []
    if len(counts) > 1 and len(set(counts.values())) == 1:
        return []
    top = max(counts.values())
    return sorted(family for family, count in counts.items() if count == top)


def unattended_args(provider_settings):
    """capstan-paseo launch flags that let a provider work without asking (D-031)."""
    args = []
    if provider_settings.get("mode"):
        args += ["--mode", provider_settings["mode"]]
    if provider_settings.get("options"):
        args += ["--options", json.dumps(provider_settings["options"])]
    return args


def worker_prompt(brief, feature, subject, read_lines, branch, placement):
    """The role's brief from capstan/roles, then where this particular job is.

    The brief goes in the prompt since a worker's checkout is the target repo,
    not agentfiles. `read_lines` are the backend's instructions for reading the
    job's ticket. A workspace hook can put the checkout in a folder of the
    workspace, and the worker starts in the workspace, so it's told where.
    """
    where = f"the branch `{branch}`" if branch else "the branch already checked out"
    job_lines = [
        f"{brief.rstrip()}\n\n## This job\n\n"
        f"- Feature: `{feature}`\n"
        f"- Ticket or check: `{subject}`",
        *read_lines,
        f"- Work on {where}, in this workspace.",
    ]
    prompt = "\n".join(job_lines) + "\n"
    checkout = placement["checkout"]
    if checkout != placement["directory"]:
        prompt += (
            f"- The repository is checked out at `{checkout}`, a folder of this "
            "workspace. Run Git and the repository's commands from there; the "
            "rest of the workspace is its environment.\n"
        )
    return prompt
