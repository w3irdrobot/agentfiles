"""Pick a model for a Capstan role from the pool in capstan/models.yaml.

Works on the parsed pool, so it runs and tests without PyYAML.
"""

import random


class ModelPoolError(ValueError):
    pass


def pool_problems(pool):
    """Reasons the pool is unusable; empty when it's fine."""
    problems = []
    excluded = set(pool.get("excluded", []))
    known = pool.get("models", {})
    for model, details in known.items():
        if not details.get("family"):
            problems.append(f"{model} has no family")
    roles = pool.get("roles", {})
    for role in pool.get("role_thinking", {}):
        if role not in roles:
            problems.append(f"role_thinking lists unknown role {role}")
    for role, models in roles.items():
        for model in models:
            if model in excluded:
                problems.append(f"role {role} lists excluded model {model}")
            elif model not in known:
                problems.append(f"role {role} lists {model}, which isn't under models")
    return problems


def pick_model(pool, role, host_models, avoid_families=(), rng=random):
    """A random model for `role` that the host offers, outside `avoid_families`.

    `host_models` holds `provider/model` IDs the host's available providers list;
    having the provider isn't enough, since each host's CLI offers its own models.

    Returns the launch settings: provider/model, family, and thinkingOptionId
    only when the model has thinking options.
    """
    roles = pool["roles"]
    if role not in roles:
        raise ModelPoolError(f"unknown role {role}; known: {', '.join(sorted(roles))}")

    excluded = set(pool["excluded"])
    avoided = set(avoid_families)
    candidates = []
    for model in roles[role]:
        details = pool["models"][model]
        runs_on_host = model in host_models
        is_allowed = model not in excluded and details["family"] not in avoided
        if runs_on_host and is_allowed:
            candidates.append(model)

    if not candidates:
        raise ModelPoolError(
            f"no {role} model is both offered on this host and outside families "
            f"{', '.join(sorted(avoided)) or '(none)'}; role models: "
            f"{', '.join(roles[role])}"
        )

    model = rng.choice(candidates)
    details = pool["models"][model]
    choice = {"provider": model, "family": details["family"]}
    if details.get("thinking"):
        role_thinking = pool.get("role_thinking", {})
        choice["thinkingOptionId"] = role_thinking.get(role, details["thinking"])
    return choice
