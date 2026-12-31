"""Risk-tiered review policy, structured findings, and evidence freshness gates.

Pure Python on plain dicts/lists so unit tests run with the system stdlib
without PyYAML, Git, or Paseo. `cli.py`, `fleet.py`, and `gitops.py` handle
persistence and Git inspection.
"""

from datetime import datetime, timezone
import fnmatch
import re


RISK_TIERS = ("low", "medium", "high")
RISK_ORDER = {tier: index for index, tier in enumerate(RISK_TIERS)}

RISK_AREAS = (
    "auth",
    "crypto",
    "credentials",
    "sensitive_data",
    "migration",
    "compatibility",
    "concurrency",
    "large_cross_component",
)
HIGH_RISK_AREAS = frozenset({
    "auth",
    "crypto",
    "credentials",
    "sensitive_data",
    "migration",
    "compatibility",
    "concurrency",
})
DESIGN_REVIEW_MEDIUM_AREAS = frozenset({"migration", "compatibility", "concurrency"})
COMPAT_MATRIX_AREAS = frozenset({"compatibility", "migration"})
CONCURRENCY_MATRIX_AREAS = frozenset({"concurrency", "credentials", "auth"})

LARGE_CHANGE_LINES = 2000
MULTI_COMPONENT_COUNT = 3

SPECIALIST_CHECKS = (
    "review-backend",
    "review-db",
    "review-client",
    "review-compat",
    "review-concurrency",
)
SPECIALIST_BY_COMPONENT = {
    "backend": "review-backend",
    "server": "review-backend",
    "api": "review-backend",
    "db": "review-db",
    "database": "review-db",
    "migrations": "review-db",
    "migration": "review-db",
    "client": "review-client",
    "sdk": "review-client",
    "compat": "review-compat",
    "compatibility": "review-compat",
    "deploy": "review-compat",
    "deployment": "review-compat",
    "rollback": "review-compat",
    "concurrency": "review-concurrency",
    "state": "review-concurrency",
}
AREA_SPECIALISTS = {
    "auth": ("review-backend",),
    "crypto": ("review-backend",),
    "sensitive_data": ("review-backend", "review-db"),
    "migration": ("review-db", "review-compat"),
    "compatibility": ("review-compat",),
    "credentials": ("review-client", "review-concurrency"),
    "concurrency": ("review-concurrency",),
}

PHASES = (
    "design-review",
    "ticket-qa",
    "cross-os-qa",
    "adversarial-review",
    "specialist-review",
    "consolidation",
    "final-review",
)
SEVERITIES = ("blocking", "high", "medium", "low", "note")
BLOCKING_SEVERITIES = frozenset({"blocking", "high"})
EVIDENCE_KINDS = ("reproduced", "source-inspection", "missing-verification")
SCOPE_RELATIONS = ("in-scope", "pre-existing", "out-of-scope")
REQUIREMENT_STAGES = ("merge", "production-enablement")
DISPOSITIONS = (
    "open",
    "fixed",
    "accepted-risk",
    "out-of-scope-deferred",
    "pre-existing-unaffected",
    "invalid",
)
VERIFICATION_STATUSES = ("unverified", "verified", "reopened")
VERDICTS = ("pass", "fail", "blocked")
GATE_STAGES = ("design", "pr", "merge", "production-enablement")

# Agents and automation roles cannot self-authorize human risk acceptance or
# defer in-scope blocking findings.
DISALLOWED_AUTHORIZERS = frozenset({
    "hamster",
    "capstan",
    "capstan-hamster",
    "capstan-architect",
    "architect",
    "implementer",
    "deslop",
    "fixer",
    "ticket-qa",
    "cross-os-qa",
    "final-reviewer",
    "design-reviewer",
    "adversarial-reviewer",
    "specialist-reviewer",
    "review-consolidator",
    "reviewer",
    "agent",
    "bot",
    "ai",
    "llm",
    "auto",
    "claude",
    "codex",
    "gemini",
    "ergo",
})

RERUN_SUFFIX = re.compile(r"^(?P<base>.+)-(?P<num>[0-9]+)$")
REPORT_RESULT_LINE = re.compile(r"(?m)^Result:\s*(?P<result>[A-Za-z0-9_-]+)\s*$")
REPORT_BLOCKING_LINE = re.compile(
    r"(?mi)^\s*[-*]?\s*Severity:\s*(?:blocking|high)\b"
)


class ReviewError(ValueError):
    pass


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def base_check_id(check_id):
    """Strip a `-N` rerun suffix from a feature-check ID (`qa-linux-2` -> `qa-linux`)."""
    match = RERUN_SUFFIX.match(check_id)
    return match.group("base") if match else check_id


def check_role_for(check_id):
    """The primary Capstan role for a feature check ID."""
    base = base_check_id(check_id)
    if base == "design-review":
        return "design-reviewer"
    if base in ("qa-linux", "qa-macos"):
        return "cross-os-qa"
    if base == "final-review":
        return "final-reviewer"
    if base == "adversarial-review":
        return "adversarial-reviewer"
    if base in SPECIALIST_CHECKS:
        return "specialist-reviewer"
    if base == "review-consolidation":
        return "review-consolidator"
    raise ReviewError(f"unknown check ID {check_id!r}")


def phase_for_check(check_id):
    base = base_check_id(check_id)
    if base == "design-review":
        return "design-review"
    if base in ("qa-linux", "qa-macos"):
        return "cross-os-qa"
    if base == "adversarial-review":
        return "adversarial-review"
    if base in SPECIALIST_CHECKS:
        return "specialist-review"
    if base == "review-consolidation":
        return "consolidation"
    if base == "final-review":
        return "final-review"
    return "ticket-qa"


def validate_authorizer(authorized_by, action="authorize this decision"):
    if not isinstance(authorized_by, str) or not authorized_by.strip():
        raise ReviewError(f"a human authorizer is required to {action}")
    cleaned = authorized_by.strip()
    lowered = cleaned.lower()
    if lowered in DISALLOWED_AUTHORIZERS or lowered.startswith(("capstan-", "agent-", "bot-")):
        raise ReviewError(
            f"{cleaned!r} cannot {action}; an explicit human authorizer is required")
    return cleaned


def assess_risk(*, risk_areas=(), expected_lines=None, components=None, explicit_risk=None):
    """Compute effective risk tier from explicit tier, risk areas, size, and components.

    Explicit risk can escalate above the automatic assessment; automatic high-risk
    signals cannot be silently downgraded to `low`.
    """
    areas = sorted(set(risk_areas))
    unknown_areas = [area for area in areas if area not in RISK_AREAS]
    if unknown_areas:
        raise ReviewError(
            f"unknown risk area(s): {', '.join(unknown_areas)}; "
            f"expected from {', '.join(RISK_AREAS)}")
    if explicit_risk is not None and explicit_risk not in RISK_TIERS:
        raise ReviewError(f"risk must be one of: {', '.join(RISK_TIERS)}")

    comp_map = components or {}
    if expected_lines is not None and expected_lines >= LARGE_CHANGE_LINES:
        if "large_cross_component" not in areas:
            areas.append("large_cross_component")
    if len(comp_map) >= MULTI_COMPONENT_COUNT and "large_cross_component" not in areas:
        areas.append("large_cross_component")
    areas = sorted(set(areas))

    inferred = "low"
    if any(area in HIGH_RISK_AREAS for area in areas):
        inferred = "high"
    elif "large_cross_component" in areas:
        inferred = "medium"

    if explicit_risk is None:
        effective = inferred
    elif RISK_ORDER[explicit_risk] >= RISK_ORDER[inferred]:
        effective = explicit_risk
    else:
        raise ReviewError(
            f"cannot set risk to {explicit_risk!r}: active risk areas "
            f"({', '.join(areas)}) require at least {inferred!r}")
    return effective, areas


def select_specialists(risk, risk_areas, components=None, extra_specialists=()):
    """Select specialist final reviewers for the feature's risk areas and components."""
    unknown = [spec for spec in extra_specialists if spec not in SPECIALIST_CHECKS]
    if unknown:
        raise ReviewError(
            f"unknown specialist(s): {', '.join(unknown)}; "
            f"known: {', '.join(SPECIALIST_CHECKS)}")

    if risk == "low" and not extra_specialists:
        return []

    selected = set(extra_specialists)
    for area in risk_areas:
        selected.update(AREA_SPECIALISTS.get(area, ()))
    for comp_name in (components or {}):
        mapped = SPECIALIST_BY_COMPONENT.get(comp_name.lower())
        if mapped:
            selected.add(mapped)

    # Auth touching client/SDK also needs client credential review.
    comp_names = {name.lower() for name in (components or {})}
    if "auth" in risk_areas and ({"client", "sdk"} & comp_names):
        selected.add("review-client")

    if risk == "high" and not selected:
        selected.update(("review-backend", "review-compat"))

    return [spec for spec in SPECIALIST_CHECKS if spec in selected]


def required_matrices(state):
    """Which structured test matrices are required for this feature."""
    areas = set(state.get("risk_areas", ()))
    explicit_compat = bool(state.get("require_compat_matrix"))
    explicit_conc = bool(state.get("require_concurrency_matrix"))
    return {
        "compatibility": explicit_compat or bool(areas & COMPAT_MATRIX_AREAS),
        "concurrency": explicit_conc or bool(areas & CONCURRENCY_MATRIX_AREAS),
    }


def requires_design_review(state):
    if not state:
        return False
    if state.get("require_design_review") is not None:
        return bool(state["require_design_review"])
    risk = state.get("risk", "low")
    if risk == "high":
        return True
    areas = set(state.get("risk_areas", ()))
    return risk == "medium" and bool(areas & DESIGN_REVIEW_MEDIUM_AREAS)


def required_feature_checks(state):
    """Ordered required feature checks by phase for this review state.

    Returns a dict with:
      - `design`: list of pre-implementation check IDs
      - `qa`: list of cross-OS QA check IDs
      - `independent`: list of independent review check IDs (adversarial + specialists, or final-review)
      - `consolidation`: list of consolidation check IDs
    """
    risk = (state or {}).get("risk", "low")
    os_list = (state or {}).get("required_os")
    if os_list is None:
        os_list = ["linux", "macos"]
    qa_checks = [f"qa-{os_name}" for os_name in os_list]

    design_checks = ["design-review"] if requires_design_review(state) else []
    specialists = list((state or {}).get("specialists", ()))

    if risk == "low" and not specialists:
        return {
            "design": design_checks,
            "qa": qa_checks,
            "independent": ["final-review"],
            "consolidation": [],
        }

    independent = []
    if risk == "high" or (state or {}).get("require_adversarial_review"):
        independent.append("adversarial-review")
    independent.extend(specialists)
    if not independent:
        independent.append("final-review")

    needs_consolidation = (
        risk == "high"
        or len(independent) > 1
        or any(check in SPECIALIST_CHECKS or check == "adversarial-review"
               for check in independent)
    )
    consolidation = ["review-consolidation"] if needs_consolidation else []
    return {
        "design": design_checks,
        "qa": qa_checks,
        "independent": independent,
        "consolidation": consolidation,
    }


def configure_review(existing, *, risk=None, risk_areas=(), components=None,
                     expected_lines=None, extra_specialists=(), required_os=None,
                     require_compat_matrix=None, require_concurrency_matrix=None,
                     require_design_review=None, require_adversarial_review=None,
                     base=None):
    """Create or update a feature's review configuration in plain dict form."""
    state = dict(existing or {})
    merged_areas = sorted(set(state.get("risk_areas", ())) | set(risk_areas))
    merged_components = dict(state.get("components", {}))
    if components:
        for name, patterns in components.items():
            existing_patterns = list(merged_components.get(name, ()))
            for pat in patterns:
                if pat not in existing_patterns:
                    existing_patterns.append(pat)
            merged_components[name] = existing_patterns

    lines = expected_lines if expected_lines is not None else state.get("expected_lines")
    # Preserve an already-escalated risk tier unless an even higher explicit tier is given.
    prior_risk = state.get("risk")
    requested_risk = risk
    if prior_risk and requested_risk is not None and RISK_ORDER[requested_risk] < RISK_ORDER[prior_risk]:
        raise ReviewError(
            f"cannot downgrade risk from {prior_risk!r} to {requested_risk!r}; "
            "review risk can only escalate")
    if requested_risk is None and prior_risk is not None:
        requested_risk = prior_risk

    effective_risk, final_areas = assess_risk(
        risk_areas=merged_areas,
        expected_lines=lines,
        components=merged_components,
        explicit_risk=requested_risk,
    )
    prior_specialists = list(state.get("specialists", ()))
    specialists = select_specialists(
        effective_risk, final_areas, merged_components,
        extra_specialists=tuple(dict.fromkeys([*prior_specialists, *extra_specialists])),
    )

    state["risk"] = effective_risk
    state["risk_areas"] = final_areas
    state["components"] = merged_components
    if lines is not None:
        state["expected_lines"] = lines
    state["specialists"] = specialists
    if required_os is not None:
        for os_name in required_os:
            if os_name not in ("linux", "macos"):
                raise ReviewError(f"unknown OS {os_name!r}; expected linux or macos")
        state["required_os"] = list(dict.fromkeys(required_os))
    elif "required_os" not in state:
        state["required_os"] = ["linux", "macos"]
    if require_compat_matrix is not None:
        state["require_compat_matrix"] = bool(require_compat_matrix)
    if require_concurrency_matrix is not None:
        state["require_concurrency_matrix"] = bool(require_concurrency_matrix)
    if require_design_review is not None:
        state["require_design_review"] = bool(require_design_review)
    if require_adversarial_review is not None:
        state["require_adversarial_review"] = bool(require_adversarial_review)
    if base is not None:
        state["base"] = base

    state.setdefault("findings", [])
    state.setdefault("evidence", [])
    state.setdefault("escalations", [])
    state.setdefault("branch_events", [])
    return state


def escalate_review(existing, *, reason, by, risk=None, risk_areas=(),
                    extra_specialists=(), require_design_review=None,
                    require_adversarial_review=None):
    """Explicitly escalate risk, adding audit trail without dropping existing requirements."""
    if not isinstance(reason, str) or not reason.strip():
        raise ReviewError("escalation requires a non-empty reason")
    if not isinstance(by, str) or not by.strip():
        raise ReviewError("escalation requires a non-empty --by actor")

    before_risk = (existing or {}).get("risk", "low")
    target_risk = risk
    if target_risk is None and not risk_areas and not extra_specialists:
        # Default escalation bumps one tier up (low -> medium -> high).
        next_index = min(len(RISK_TIERS) - 1, RISK_ORDER[before_risk] + 1)
        target_risk = RISK_TIERS[next_index]

    updated = configure_review(
        existing,
        risk=target_risk,
        risk_areas=risk_areas,
        extra_specialists=extra_specialists,
        require_design_review=require_design_review,
        require_adversarial_review=require_adversarial_review,
    )
    updated["escalations"].append({
        "at": utc_now(),
        "by": by.strip(),
        "from_risk": before_risk,
        "to_risk": updated["risk"],
        "added_areas": sorted(set(risk_areas)),
        "added_specialists": list(extra_specialists),
        "reason": reason.strip(),
    })
    return updated


def next_finding_id(state, phase):
    prefix = "DR" if phase == "design-review" else "F"
    existing_nums = []
    pattern = re.compile(rf"^{prefix}-([0-9]+)$")
    for finding in state.get("findings", ()):
        match = pattern.match(str(finding.get("id", "")))
        if match:
            existing_nums.append(int(match.group(1)))
    return f"{prefix}-{(max(existing_nums, default=0) + 1):03d}"


def validate_finding(finding):
    """Return a list of schema or policy violations on a single finding dict."""
    errors = []
    if not finding.get("id"):
        errors.append("finding id is required")
    if finding.get("phase") not in PHASES:
        errors.append(f"phase must be one of: {', '.join(PHASES)}")
    if not finding.get("reviewer"):
        errors.append("reviewer is required")
    if finding.get("severity") not in SEVERITIES:
        errors.append(f"severity must be one of: {', '.join(SEVERITIES)}")
    for field in ("title", "impact", "prerequisites", "evidence", "component", "owner"):
        if not isinstance(finding.get(field), str) or not finding[field].strip():
            errors.append(f"{field} must be a non-empty string")
    if finding.get("evidence_kind") not in EVIDENCE_KINDS:
        errors.append(f"evidence_kind must be one of: {', '.join(EVIDENCE_KINDS)}")
    if finding.get("scope_relation") not in SCOPE_RELATIONS:
        errors.append(f"scope_relation must be one of: {', '.join(SCOPE_RELATIONS)}")
    if finding.get("requirement_stage") not in REQUIREMENT_STAGES:
        errors.append(f"requirement_stage must be one of: {', '.join(REQUIREMENT_STAGES)}")
    if finding.get("disposition") not in DISPOSITIONS:
        errors.append(f"disposition must be one of: {', '.join(DISPOSITIONS)}")
    if finding.get("verification_status") not in VERIFICATION_STATUSES:
        errors.append(f"verification_status must be one of: {', '.join(VERIFICATION_STATUSES)}")

    severity = finding.get("severity")
    scope = finding.get("scope_relation")
    disposition = finding.get("disposition")
    evidence_kind = finding.get("evidence_kind")

    if scope == "pre-existing":
        assessment = finding.get("preexisting_assessment")
        if not isinstance(assessment, str) or not assessment.strip():
            errors.append(
                "pre-existing findings require a non-empty preexisting_assessment "
                "explaining whether the feature depends on it or increases its consequences")
        amplified = bool(finding.get("feature_depends_on")) or bool(finding.get("increases_consequences"))
        if severity in BLOCKING_SEVERITIES and amplified and disposition in (
            "pre-existing-unaffected",
            "out-of-scope-deferred",
        ):
            errors.append(
                "a blocking/high pre-existing finding that the feature depends on or "
                "amplifies cannot be dismissed as pre-existing-unaffected or deferred")

    if disposition == "pre-existing-unaffected" and scope != "pre-existing":
        errors.append("pre-existing-unaffected disposition requires scope_relation='pre-existing'")

    if disposition == "out-of-scope-deferred":
        if not str(finding.get("out_of_scope_rationale") or "").strip():
            errors.append("out-of-scope-deferred requires out_of_scope_rationale")
        if not str(finding.get("tracking_ref") or "").strip():
            errors.append("out-of-scope-deferred requires a tracking_ref (issue, ticket, or open question)")
        if scope == "in-scope" and severity in BLOCKING_SEVERITIES:
            try:
                validate_authorizer(finding.get("deferred_by"), "defer an in-scope blocking/high finding")
            except ReviewError as error:
                errors.append(str(error))

    if disposition == "accepted-risk":
        acceptance = finding.get("risk_acceptance")
        if not isinstance(acceptance, dict):
            errors.append("accepted-risk requires a structured risk_acceptance record")
        else:
            try:
                validate_authorizer(acceptance.get("authorized_by"), "accept risk")
            except ReviewError as error:
                errors.append(str(error))
            for key in ("rationale", "mitigation", "reevaluation_condition"):
                if not isinstance(acceptance.get(key), str) or not acceptance[key].strip():
                    errors.append(f"risk_acceptance.{key} must be a non-empty string")

    if disposition == "fixed":
        is_design = finding.get("phase") == "design-review"
        if not is_design and not str(finding.get("fixed_in_commit") or "").strip():
            errors.append("fixed findings require fixed_in_commit")
        if finding.get("verification_status") == "verified":
            if not is_design and not str(finding.get("verified_at_commit") or "").strip():
                errors.append("verified fixed findings require verified_at_commit")
            has_reg = bool(str(finding.get("regression_coverage") or "").strip())
            has_excuse = bool(str(finding.get("regression_not_practical_reason") or "").strip())
            if not (has_reg or has_excuse):
                errors.append(
                    "verified fixed findings require regression_coverage or "
                    "regression_not_practical_reason")

    if evidence_kind == "missing-verification" and disposition == "pre-existing-unaffected":
        errors.append("missing-verification cannot be dismissed as pre-existing-unaffected")

    return errors


def add_finding(state, *, phase, reviewer, severity, title, impact, prerequisites,
                evidence_kind, evidence, component, finding_id=None,
                scope_relation="in-scope", requirement_stage="merge",
                owner="unassigned", disposition="open",
                preexisting_assessment=None, feature_depends_on=False,
                increases_consequences=False, out_of_scope_rationale=None,
                tracking_ref=None, deferred_by=None, fixed_in_commit=None,
                fixed_in_revision=None, verified_at_commit=None,
                verified_at_revision=None, verification_status="unverified",
                regression_coverage=None, regression_not_practical_reason=None,
                risk_acceptance=None):
    """Add one validated finding to `state['findings']` and return it."""
    state = dict(state or {})
    findings = list(state.get("findings", ()))
    fid = finding_id or next_finding_id(state, phase)
    if any(item.get("id") == fid for item in findings):
        raise ReviewError(f"finding {fid} already exists")

    entry = {
        "id": fid,
        "phase": phase,
        "reviewer": reviewer,
        "severity": severity,
        "title": title,
        "impact": impact,
        "prerequisites": prerequisites,
        "evidence_kind": evidence_kind,
        "evidence": evidence,
        "component": component,
        "scope_relation": scope_relation,
        "requirement_stage": requirement_stage,
        "disposition": disposition,
        "owner": owner,
        "verification_status": verification_status,
        "recorded_at": utc_now(),
    }
    if scope_relation == "pre-existing" or preexisting_assessment is not None:
        entry["preexisting_assessment"] = preexisting_assessment or ""
        entry["feature_depends_on"] = bool(feature_depends_on)
        entry["increases_consequences"] = bool(increases_consequences)
    if out_of_scope_rationale is not None:
        entry["out_of_scope_rationale"] = out_of_scope_rationale
    if tracking_ref is not None:
        entry["tracking_ref"] = tracking_ref
    if deferred_by is not None:
        entry["deferred_by"] = deferred_by
    if fixed_in_commit is not None:
        entry["fixed_in_commit"] = fixed_in_commit
    if fixed_in_revision is not None:
        entry["fixed_in_revision"] = fixed_in_revision
    if verified_at_commit is not None:
        entry["verified_at_commit"] = verified_at_commit
    if verified_at_revision is not None:
        entry["verified_at_revision"] = verified_at_revision
    if regression_coverage is not None:
        entry["regression_coverage"] = regression_coverage
    if regression_not_practical_reason is not None:
        entry["regression_not_practical_reason"] = regression_not_practical_reason
    if risk_acceptance is not None:
        entry["risk_acceptance"] = risk_acceptance

    problems = validate_finding(entry)
    if problems:
        raise ReviewError(f"finding {fid}: " + "; ".join(problems))

    findings.append(entry)
    state["findings"] = findings
    return state, entry


def find_finding(state, finding_id):
    for index, entry in enumerate(state.get("findings", ())):
        if entry.get("id") == finding_id:
            return index, entry
    raise ReviewError(f"no finding {finding_id!r}")


def update_finding(state, finding_id, updates):
    """Update a finding while enforcing every disposition rule fail-closed."""
    state = dict(state or {})
    findings = [dict(item) for item in state.get("findings", ())]
    index, existing = find_finding(state, finding_id)
    candidate = dict(existing)

    # Guard against silent demotion of severity on an open blocking/high finding
    # without human authorization.
    if ("severity" in updates
            and existing.get("severity") in BLOCKING_SEVERITIES
            and updates["severity"] not in BLOCKING_SEVERITIES):
        validate_authorizer(
            updates.get("authorized_by"),
            f"downgrade severity of {finding_id} from {existing['severity']} to {updates['severity']}")

    # Guard against silent dismissal via scope_relation flip from in-scope to out-of-scope.
    if ("scope_relation" in updates
            and existing.get("scope_relation") == "in-scope"
            and updates["scope_relation"] == "out-of-scope"
            and existing.get("severity") in BLOCKING_SEVERITIES):
        validate_authorizer(
            updates.get("authorized_by"),
            f"reclassify in-scope {existing['severity']} finding {finding_id} as out-of-scope")

    if updates.get("disposition") == "out-of-scope-deferred" and updates.get("authorized_by"):
        candidate["deferred_by"] = updates["authorized_by"]

    for key, value in updates.items():
        if key == "authorized_by":
            continue
        if value is not None:
            candidate[key] = value
    candidate["updated_at"] = utc_now()

    problems = validate_finding(candidate)
    if problems:
        raise ReviewError(f"finding {finding_id}: " + "; ".join(problems))

    findings[index] = candidate
    state["findings"] = findings
    return state, candidate


def accept_risk(state, finding_id, *, authorized_by, rationale, mitigation,
                reevaluation_condition):
    """Record an explicit, human-authorized risk acceptance on a finding."""
    authorizer = validate_authorizer(authorized_by, f"accept risk on {finding_id}")
    acceptance = {
        "authorized_by": authorizer,
        "authorized_at": utc_now(),
        "rationale": rationale,
        "mitigation": mitigation,
        "reevaluation_condition": reevaluation_condition,
    }
    return update_finding(state, finding_id, {
        "disposition": "accepted-risk",
        "risk_acceptance": acceptance,
    })


def check_report_contradictions(result, report_text):
    """Catch obvious contradictions between a recorded verdict and the reviewer's report."""
    if not report_text:
        return []
    problems = []
    match = REPORT_RESULT_LINE.search(report_text)
    if match:
        reported = match.group("result").strip().lower()
        if result == "pass" and reported != "pass":
            problems.append(
                f"report header declares `Result: {reported}`, which contradicts recording `pass`")
        elif result == "fail" and reported == "pass":
            problems.append(
                "report header declares `Result: pass`, which contradicts recording `fail`")
    if result == "pass" and REPORT_BLOCKING_LINE.search(report_text):
        problems.append(
            "report contains `Severity: blocking` or `Severity: high` entries; "
            "cannot record an unconditional `pass` with unresolved high/blocking findings")
    return problems


def validate_matrices(state, check_id, result, matrices):
    """Enforce compatibility & concurrency matrix attestations on pass verdicts."""
    if result != "pass":
        return []
    req = required_matrices(state)
    base = base_check_id(check_id)
    problems = []
    mats = matrices or {}

    if base == "review-compat" and req["compatibility"]:
        compat = mats.get("compatibility")
        if not isinstance(compat, dict) or not compat.get("verified"):
            problems.append(
                "review-compat cannot pass without verified compatibility matrix evidence")
        else:
            if not compat.get("real_previous_version_used"):
                reason = str(compat.get("no_real_previous_version_reason") or "").strip()
                if not reason:
                    problems.append(
                        "compatibility matrix must use actual previous-version producers/consumers "
                        "or provide an explicit no_real_previous_version_reason")
            if not compat.get("unsupported_explained"):
                problems.append(
                    "compatibility matrix must explicitly explain any unsupported combinations")

    if base == "review-concurrency" and req["concurrency"]:
        conc = mats.get("concurrency")
        if not isinstance(conc, dict) or not conc.get("verified"):
            problems.append(
                "review-concurrency cannot pass without verified concurrency & lifecycle matrix evidence")
        elif not conc.get("deterministic_sync_used"):
            problems.append(
                "concurrency verification must attest deterministic synchronization/barriers/clocks "
                "(or explain why under missing-verification -> blocked)")

    return problems


def record_evidence(state, *, check_id, result, feature_sha, base_branch, base_sha,
                    merge_base_sha, feature_tree=None, role=None, evaluated_paths=None,
                    model=None, family=None, report_text=None, matrices=None,
                    notes=None):
    """Record a feature-level review/QA verdict bound to exact feature and base SHAs.

    Mechanically prevents recording `pass` when:
      - the report contradicts `pass`,
      - this check has open blocking/high merge-stage findings or missing-verification blockers,
      - required compatibility/concurrency matrix attestations are absent,
      - `review-consolidation` is recorded as `pass` while required independent reviews
        haven't completed or unresolved blocking/high findings remain.
    """
    if result not in VERDICTS:
        raise ReviewError(f"result must be one of: {', '.join(VERDICTS)}")
    resolved_role = role or check_role_for(check_id)
    base_check = base_check_id(check_id)

    state = dict(state or {})
    findings = state.get("findings", ())

    # Prevent burying unresolved blocking/high findings on a `pass` verdict.
    if result == "pass":
        report_problems = check_report_contradictions(result, report_text)
        if report_problems:
            raise ReviewError("; ".join(report_problems))

        own_findings = [
            item for item in findings
            if base_check_id(item.get("reviewer", "")) == base_check
        ]
        missing_ver = [
            item["id"] for item in own_findings
            if item.get("evidence_kind") == "missing-verification"
            and item.get("severity") in BLOCKING_SEVERITIES
            and item.get("disposition") == "open"
        ]
        if missing_ver:
            raise ReviewError(
                f"cannot record pass for {check_id}: missing critical verification "
                f"({', '.join(missing_ver)}) requires a `blocked` verdict")

        open_blockers = [
            item["id"] for item in own_findings
            if item.get("severity") in BLOCKING_SEVERITIES
            and item.get("requirement_stage") == "merge"
            and item.get("disposition") == "open"
        ]
        if open_blockers:
            raise ReviewError(
                f"cannot record pass for {check_id}: unresolved blocking/high finding(s) "
                f"{', '.join(open_blockers)}")

        matrix_problems = validate_matrices(state, check_id, result, matrices)
        if matrix_problems:
            raise ReviewError("; ".join(matrix_problems))

        if base_check == "review-consolidation":
            req = required_feature_checks(state)
            latest = latest_evidence_by_check(state)
            missing_ind = [
                check for check in req["independent"]
                if check not in latest
            ]
            if missing_ind:
                raise ReviewError(
                    "cannot pass review-consolidation before independent reviewer(s) "
                    f"complete: {', '.join(missing_ind)}")
            # Also ensure no unresolved blocking/high merge findings exist anywhere.
            gate_issues = unresolved_findings(state, stage="merge")
            if gate_issues["blocked"]:
                ids = ", ".join(item["id"] for item in gate_issues["blocked"])
                raise ReviewError(
                    f"cannot pass review-consolidation while missing-verification finding(s) "
                    f"{ids} remain unresolved; record `blocked` instead")
            if gate_issues["blocking"]:
                ids = ", ".join(item["id"] for item in gate_issues["blocking"])
                raise ReviewError(
                    f"cannot pass review-consolidation with unresolved blocking/high "
                    f"finding(s): {ids}")

    paths = list(evaluated_paths) if evaluated_paths is not None else default_paths_for_check(state, base_check)

    entry = {
        "check_id": check_id,
        "base_check": base_check,
        "role": resolved_role,
        "phase": phase_for_check(check_id),
        "result": result,
        "feature_sha": feature_sha,
        "feature_tree": feature_tree,
        "base_branch": base_branch,
        "base_sha": base_sha,
        "merge_base_sha": merge_base_sha,
        "evaluated_paths": paths,
        "model": model,
        "family": family,
        "matrices": matrices or {},
        "notes": notes or "",
        "recorded_at": utc_now(),
    }

    evidence = list(state.get("evidence", ()))
    evidence.append(entry)
    state["evidence"] = evidence
    return state, entry


def default_paths_for_check(state, base_check):
    """Map specialist checks to their configured component paths, or `['*']`."""
    if base_check not in SPECIALIST_CHECKS:
        return ["*"]
    components = (state or {}).get("components", {})
    matched = []
    for comp_name, patterns in components.items():
        if SPECIALIST_BY_COMPONENT.get(comp_name.lower()) == base_check:
            matched.extend(patterns)
    return sorted(dict.fromkeys(matched)) if matched else ["*"]


def latest_evidence_by_check(state):
    """Most recent evidence record per base check ID (e.g. `review-backend`)."""
    latest = {}
    for entry in (state or {}).get("evidence", ()):
        base = entry.get("base_check") or base_check_id(entry["check_id"])
        latest[base] = entry
    return latest


def path_matches_any(path, patterns):
    """Whether a repo-relative file path falls under any glob or directory prefix."""
    if not patterns or "*" in patterns:
        return True
    normalized = path.lstrip("./")
    for pattern in patterns:
        pat = pattern.lstrip("./")
        if pat == "*" or pat == "":
            return True
        if pat.endswith("/"):
            if normalized.startswith(pat) or normalized == pat.rstrip("/"):
                return True
        elif any(ch in pat for ch in "*?["):
            if fnmatch.fnmatch(normalized, pat):
                return True
        else:
            if normalized == pat or normalized.startswith(pat + "/"):
                return True
    return False


def paths_overlap(changed_files, evaluated_paths):
    if not changed_files:
        return False
    if not evaluated_paths or "*" in evaluated_paths:
        return True
    return any(path_matches_any(path, evaluated_paths) for path in changed_files)


def unresolved_findings(state, *, stage="merge", phases=None):
    """Classify findings that block a release gate at `stage`.

    Returns:
      - `blocked`: findings whose missing critical verification forces `BLOCKED`
      - `blocking`: unresolved/unverified blocking or high findings, or invalid records
      - `deferred_out_of_scope`: tracked out-of-scope findings (informational)
      - `accepted_risk`: human-accepted risks (informational)
    """
    applicable_stages = {"merge"} if stage in ("pr", "merge", "design") else {"merge", "production-enablement"}
    blocked = []
    blocking = []
    deferred = []
    accepted = []

    for finding in (state or {}).get("findings", ()):
        if phases is not None and finding.get("phase") not in phases:
            continue
        if finding.get("requirement_stage", "merge") not in applicable_stages:
            continue

        # Always re-validate schema/policy in case state was edited externally.
        schema_errors = validate_finding(finding)
        if schema_errors:
            blocking.append({
                "id": finding.get("id", "<unknown>"),
                "reason": "invalid finding record: " + "; ".join(schema_errors),
            })
            continue

        severity = finding["severity"]
        disposition = finding["disposition"]
        evidence_kind = finding["evidence_kind"]
        scope = finding["scope_relation"]

        if disposition == "accepted-risk":
            accepted.append(finding)
            continue
        if disposition == "out-of-scope-deferred":
            deferred.append(finding)
            continue
        if disposition in ("invalid", "pre-existing-unaffected"):
            continue

        if disposition == "fixed":
            if severity in BLOCKING_SEVERITIES and finding["verification_status"] != "verified":
                blocking.append({
                    "id": finding["id"],
                    "reason": (
                        f"fixed {severity} finding {finding['id']} is "
                        f"{finding['verification_status']}, not verified"),
                })
            continue

        # disposition == "open"
        if scope == "out-of-scope":
            blocking.append({
                "id": finding["id"],
                "reason": (
                    f"out-of-scope finding {finding['id']} ({severity}) has no explicit disposition"),
            })
            continue

        if evidence_kind == "missing-verification" and severity in BLOCKING_SEVERITIES:
            blocked.append({
                "id": finding["id"],
                "reason": f"missing critical verification ({finding['id']}): {finding['title']}",
            })
            continue

        if severity in BLOCKING_SEVERITIES:
            blocking.append({
                "id": finding["id"],
                "reason": f"unresolved {severity} finding {finding['id']}: {finding['title']}",
            })

    return {
        "blocked": blocked,
        "blocking": blocking,
        "deferred_out_of_scope": deferred,
        "accepted_risk": accepted,
    }


def evaluate_freshness(state, git_facts, *, checks=None):
    """Determine which recorded evidence entries are fresh vs stale/invalidated.

    `git_facts` is plain data collected by `gitops.inspect_branch_state`:
      - `current_feature_sha`: str
      - `current_feature_tree`: str | None
      - `current_base_branch`: str
      - `current_base_sha`: str
      - `current_merge_base_sha`: str
      - `base_is_ancestor`: bool
      - `merge_clean`: bool
      - `merge_conflicts`: list[str]
      - `per_evidence`: dict[base_check, {
            "feature_is_ancestor": bool,
            "feature_changed_files": list[str],
            "base_changed_files": list[str],
            "new_base_consumers": list[dict],  # {"path", "matched_refs", "reason"}
            "base_overlapping_files": list[str],
        }]
      - `per_finding_verification`: dict[finding_id, {
            "verified_is_ancestor": bool,
            "changed_files_since_verified": list[str],
        }]
    """
    latest = latest_evidence_by_check(state)
    target_checks = list(checks) if checks is not None else sorted(latest)

    fresh = {}
    stale = {}
    missing = []
    stale_findings = []

    current_feat = git_facts["current_feature_sha"]
    current_tree = git_facts.get("current_feature_tree")
    current_base_branch = git_facts["current_base_branch"]
    current_base_sha = git_facts["current_base_sha"]
    current_merge_base = git_facts["current_merge_base_sha"]
    merge_clean = git_facts.get("merge_clean", True)
    per_ev = git_facts.get("per_evidence", {})

    for base_check in target_checks:
        if base_check not in latest:
            missing.append(base_check)
            continue
        ev = latest[base_check]
        # Design review is bound to design phase, not feature branch tip drift,
        # unless design docs themselves changed after design-review.
        if base_check == "design-review":
            fresh[base_check] = {"check_id": ev["check_id"], "reason": "design review recorded"}
            continue

        facts = per_ev.get(base_check, {})
        reasons = []
        evaluated_paths = ev.get("evaluated_paths") or ["*"]
        is_whole_feature = (
            base_check not in SPECIALIST_CHECKS
            or "*" in evaluated_paths
        )

        # 1. Base branch switched (e.g. stacked branch retargeted to default branch).
        if ev.get("base_branch") != current_base_branch:
            reasons.append(
                f"base-branch-changed ({ev.get('base_branch')} -> {current_base_branch})")

        # 2. Rebase detected (merge-base changed or prior evaluated feature SHA is not ancestor).
        rebased = (
            (ev.get("merge_base_sha") and ev["merge_base_sha"] != current_merge_base)
            or (ev["feature_sha"] != current_feat and not facts.get("feature_is_ancestor", False))
        )
        feat_changed = facts.get("feature_changed_files", [])
        base_changed = facts.get("base_changed_files", [])
        new_consumers = facts.get("new_base_consumers", [])
        base_overlap = facts.get("base_overlapping_files", [])

        if rebased:
            combined_changed = sorted(set(feat_changed) | set(base_changed))
            if is_whole_feature or not combined_changed or paths_overlap(combined_changed, evaluated_paths):
                reasons.append(
                    f"rebased (evaluated {ev['feature_sha'][:12]} on base "
                    f"{(ev.get('merge_base_sha') or ev.get('base_sha') or '')[:12]}, "
                    f"now {current_feat[:12]} on {current_merge_base[:12]})")
            elif new_consumers:
                reasons.append(
                    f"rebased with new base consumer(s): "
                    f"{', '.join(c['path'] for c in new_consumers)}")
        elif ev["feature_sha"] != current_feat:
            same_tree = (
                current_tree is not None
                and ev.get("feature_tree") is not None
                and ev["feature_tree"] == current_tree
            )
            if not same_tree:
                if is_whole_feature or paths_overlap(feat_changed, evaluated_paths):
                    reasons.append(
                        f"feature-changed ({ev['feature_sha'][:12]} -> {current_feat[:12]}; "
                        f"{len(feat_changed)} file(s) changed)")

        # 3. Base branch drifted since this check ran.
        if ev.get("base_sha") != current_base_sha:
            if not merge_clean:
                reasons.append(
                    f"base-merge-conflict (base moved {ev.get('base_sha', '')[:12]} -> "
                    f"{current_base_sha[:12]} with merge conflicts)")
            if new_consumers:
                # Specialists with narrow paths are invalidated when consumers touch
                # their scope or for compat/consolidation/QA/adversarial checks.
                consumer_paths = [c["path"] for c in new_consumers]
                if is_whole_feature or base_check == "review-compat" or paths_overlap(consumer_paths, evaluated_paths):
                    reasons.append(
                        f"new-base-consumer (base moved {ev.get('base_sha', '')[:12]} -> "
                        f"{current_base_sha[:12]}; new consumer(s): {', '.join(consumer_paths)})")
            if base_overlap:
                if is_whole_feature or base_check == "review-compat" or paths_overlap(base_overlap, evaluated_paths):
                    reasons.append(
                        f"base-overlapping-change ({', '.join(base_overlap)})")

        if reasons:
            stale[base_check] = {
                "check_id": ev["check_id"],
                "evaluated_feature_sha": ev["feature_sha"],
                "evaluated_base_sha": ev.get("base_sha"),
                "reasons": reasons,
                "new_base_consumers": new_consumers,
            }
        else:
            note = "exact SHA match"
            if ev["feature_sha"] != current_feat or ev.get("base_sha") != current_base_sha:
                note = "unaffected by non-overlapping changes"
            fresh[base_check] = {
                "check_id": ev["check_id"],
                "evaluated_feature_sha": ev["feature_sha"],
                "evaluated_base_sha": ev.get("base_sha"),
                "reason": note,
            }

    # Check whether any verified fixed findings were invalidated by later changes.
    per_finding = git_facts.get("per_finding_verification", {})
    components = (state or {}).get("components", {})
    for finding in (state or {}).get("findings", ()):
        if finding.get("phase") == "design-review":
            continue
        if finding.get("disposition") != "fixed" or finding.get("verification_status") != "verified":
            continue
        if finding.get("severity") not in BLOCKING_SEVERITIES:
            continue
        fid = finding["id"]
        ffacts = per_finding.get(fid)
        if not ffacts:
            continue
        if not ffacts.get("verified_is_ancestor", True):
            stale_findings.append({
                "id": fid,
                "reason": f"verified_at_commit {finding.get('verified_at_commit', '')[:12]} is no longer an ancestor of {current_feat[:12]}",
            })
            continue
        changed_after = ffacts.get("changed_files_since_verified", [])
        comp_patterns = components.get(finding.get("component", ""), ["*"])
        if changed_after and paths_overlap(changed_after, comp_patterns):
            stale_findings.append({
                "id": fid,
                "reason": (
                    f"component {finding['component']} changed after verification at "
                    f"{finding.get('verified_at_commit', '')[:12]}: {', '.join(changed_after)}"),
            })

    return {
        "current_feature_sha": current_feat,
        "current_base_branch": current_base_branch,
        "current_base_sha": current_base_sha,
        "current_merge_base_sha": current_merge_base,
        "base_is_ancestor": git_facts.get("base_is_ancestor", True),
        "merge_clean": merge_clean,
        "merge_conflicts": git_facts.get("merge_conflicts", []),
        "fresh": fresh,
        "stale": stale,
        "missing": missing,
        "stale_findings": stale_findings,
    }


def evaluate_design_gate(state):
    """Can implementation start? Checks required design review and design findings."""
    if not requires_design_review(state):
        # Even on low-risk features, if design findings were explicitly logged and
        # remain blocking/open, don't let them slip silently.
        issues = unresolved_findings(state, stage="design", phases=("design-review",))
        if issues["blocked"]:
            return {
                "verdict": "BLOCKED",
                "stage": "design",
                "reasons": [item["reason"] for item in issues["blocked"]],
            }
        if issues["blocking"]:
            return {
                "verdict": "FAIL",
                "stage": "design",
                "reasons": [item["reason"] for item in issues["blocking"]],
            }
        return {"verdict": "PASS", "stage": "design", "reasons": []}

    latest = latest_evidence_by_check(state)
    design_ev = latest.get("design-review")
    issues = unresolved_findings(state, stage="design", phases=("design-review",))

    if issues["blocked"]:
        return {
            "verdict": "BLOCKED",
            "stage": "design",
            "reasons": [item["reason"] for item in issues["blocked"]],
        }

    reasons = [item["reason"] for item in issues["blocking"]]
    if design_ev is None:
        return {
            "verdict": "BLOCKED",
            "stage": "design",
            "reasons": ["required independent design-review has not been completed", *reasons],
        }
    if design_ev["result"] == "blocked":
        return {
            "verdict": "BLOCKED",
            "stage": "design",
            "reasons": [f"design-review ({design_ev['check_id']}) verdict is blocked", *reasons],
        }
    if design_ev["result"] != "pass":
        reasons.insert(0, f"design-review ({design_ev['check_id']}) verdict is {design_ev['result']}")
    if reasons:
        return {"verdict": "FAIL", "stage": "design", "reasons": reasons}
    return {"verdict": "PASS", "stage": "design", "reasons": []}


def evaluate_gate(state, *, stage="pr", git_facts=None):
    """Evaluate the feature-level release gate for `design`, `pr`, `merge`, or `production-enablement`.

    Returns a structured dict with:
      - `verdict`: `PASS` | `FAIL` | `BLOCKED`
      - `stage`: stage evaluated
      - `risk`: effective risk tier
      - `required_checks`: dict of required checks
      - `missing_reviewers`: list of required checks with no recorded pass
      - `stale_checks`: dict of stale required checks (when `git_facts` provided)
      - `blocked_reasons`: list of reasons causing BLOCKED
      - `failure_reasons`: list of reasons causing FAIL
      - `freshness`: full freshness report (when `git_facts` provided)
      - `findings_summary`: counts and lists of unresolved / accepted / deferred findings
    """
    if stage not in GATE_STAGES:
        raise ReviewError(f"stage must be one of: {', '.join(GATE_STAGES)}")
    if stage == "design":
        return evaluate_design_gate(state)

    state = state or {}
    req = required_feature_checks(state)
    all_required = [*req["design"], *req["qa"], *req["independent"], *req["consolidation"]]
    latest = latest_evidence_by_check(state)

    blocked_reasons = []
    failure_reasons = []
    missing_reviewers = []

    # 1. Design gate must hold for high/medium features requiring it.
    if req["design"]:
        design_gate = evaluate_design_gate(state)
        if design_gate["verdict"] == "BLOCKED":
            blocked_reasons.extend(design_gate["reasons"])
        elif design_gate["verdict"] == "FAIL":
            failure_reasons.extend(design_gate["reasons"])

    # 2. Every required feature check must be present and passed.
    for check in [*req["qa"], *req["independent"], *req["consolidation"]]:
        ev = latest.get(check)
        if ev is None:
            missing_reviewers.append(check)
            blocked_reasons.append(f"missing required reviewer/check: {check}")
        elif ev["result"] == "blocked":
            blocked_reasons.append(f"required check {check} ({ev['check_id']}) is blocked")
        elif ev["result"] != "pass":
            failure_reasons.append(
                f"required check {check} ({ev['check_id']}) ended with {ev['result']}")
        else:
            # Re-verify matrix requirements on pass records.
            matrix_problems = validate_matrices(state, check, "pass", ev.get("matrices"))
            for problem in matrix_problems:
                blocked_reasons.append(problem)

    # 3. Required matrices must have been verified by at least one passed check.
    req_mats = required_matrices(state)
    if req_mats["compatibility"]:
        compat_ev = latest.get("review-compat")
        if compat_ev is None or compat_ev.get("result") != "pass":
            msg = "required mixed-version compatibility matrix has not been verified by review-compat"
            if msg not in blocked_reasons:
                blocked_reasons.append(msg)
    if req_mats["concurrency"]:
        conc_ev = latest.get("review-concurrency")
        if conc_ev is None or conc_ev.get("result") != "pass":
            msg = "required concurrency & lifecycle matrix has not been verified by review-concurrency"
            if msg not in blocked_reasons:
                blocked_reasons.append(msg)

    # 4. Structured finding disposition rules.
    issues = unresolved_findings(state, stage=stage)
    for item in issues["blocked"]:
        blocked_reasons.append(item["reason"])
    for item in issues["blocking"]:
        failure_reasons.append(item["reason"])

    # 5. Freshness and base-branch drift checks (when live git facts are provided).
    freshness = None
    stale_checks = {}
    if git_facts is not None:
        freshness = evaluate_freshness(
            state, git_facts,
            checks=[*req["qa"], *req["independent"], *req["consolidation"]],
        )
        stale_checks = freshness["stale"]
        if not freshness["merge_clean"]:
            failure_reasons.append(
                f"feature branch does not merge cleanly with current base "
                f"{freshness['current_base_branch']} ({freshness['current_base_sha'][:12]}): "
                f"{', '.join(freshness['merge_conflicts']) or 'conflict'}")
        for check, detail in stale_checks.items():
            failure_reasons.append(
                f"stale evidence for {check} ({detail['check_id']}): "
                f"{'; '.join(detail['reasons'])}")
        for stale_finding in freshness["stale_findings"]:
            failure_reasons.append(
                f"stale fix verification for {stale_finding['id']}: {stale_finding['reason']}")
        if stage in ("merge", "production-enablement") and not freshness["base_is_ancestor"]:
            # If base moved ahead of feat/<feature>, require integration before merge
            # whenever any check was invalidated or merge isn't clean; even for clean
            # unrelated drift, merge stage requires the branch to be integrated with base.
            failure_reasons.append(
                f"origin/{freshness['current_base_branch']} ({freshness['current_base_sha'][:12]}) "
                f"is not an ancestor of origin/feat ({freshness['current_feature_sha'][:12]}); "
                "rebase/integrate against current base and verify affected checks before merging")

    if blocked_reasons:
        verdict = "BLOCKED"
    elif failure_reasons:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    return {
        "verdict": verdict,
        "stage": stage,
        "risk": state.get("risk", "low"),
        "risk_areas": state.get("risk_areas", []),
        "required_checks": req,
        "required_matrices": req_mats,
        "missing_reviewers": missing_reviewers,
        "stale_checks": stale_checks,
        "blocked_reasons": blocked_reasons,
        "failure_reasons": failure_reasons,
        "freshness": freshness,
        "findings_summary": {
            "total": len(state.get("findings", ())),
            "blocked": len(issues["blocked"]),
            "unresolved_blocking_or_high": len(issues["blocking"]),
            "accepted_risk": len(issues["accepted_risk"]),
            "deferred_out_of_scope": len(issues["deferred_out_of_scope"]),
        },
        "all_required": all_required,
    }
