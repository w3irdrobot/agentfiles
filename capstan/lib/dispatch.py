"""Decisions `capstan-dispatch` makes about a worker before launching it.

Pure, so they test without Paseo or PyYAML; cli.py does the I/O.
"""

import json

# Roles that build or test, and so use a build slot when the ticket is heavy.
SLOT_ROLES = {"implementer", "fixer", "ticket-qa", "cross-os-qa"}
# A role must come from a different model family than these roles on the ticket.
DIFFERENT_FAMILY_FROM = {"ticket-qa": "implementer", "implementer": "ticket-qa"}
# Roles that can't launch until the role they must differ from is recorded.
NEEDS_OTHER_ROLE = {"ticket-qa"}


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


def unattended_args(provider_settings):
    """capstan-paseo launch flags that let a provider work without asking (D-013)."""
    args = []
    if provider_settings.get("mode"):
        args += ["--mode", provider_settings["mode"]]
    if provider_settings.get("options"):
        args += ["--options", json.dumps(provider_settings["options"])]
    return args


def worker_prompt(role, feature, ticket_id, ticket_path, branch):
    # A placeholder until 005 writes the role briefs.
    where = f"on the branch `{branch}`" if branch else "on its current branch"
    return (
        f"You are the {role} for ticket {ticket_id} of the feature `{feature}`, "
        f"working {where} in this workspace. The ticket is {ticket_path}. "
        "Do your role's part of it, push the branch, and finish with a short Markdown "
        "report: what you did, what you checked, and anything left open."
    )
