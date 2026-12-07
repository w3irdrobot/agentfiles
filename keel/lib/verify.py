"""keel-verify: check a node per role and report reboot and manual steps."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import NamedTuple

import yaml

import configure
import create
import fleet
import fleet_secrets

ROLES_DIR = configure.ROLES_DIR
VERIFY_PLAYBOOK = configure.ANSIBLE_DIR / "verify.yml"
JSON_CALLBACK = "ansible.posix.json"
SUMMARY_TASK_NAME = "Emit verification summary"

STEP_NAME = re.compile(r"[a-z][a-z0-9-]*\Z")
KEEL_YAML_KEYS = {"manual_steps"}
MANUAL_STEP_KEYS = {"name", "description", "command", "page", "check",
                    "unless_secret"}
GENERIC_COMMAND_ERRORS = {"", "non-zero return code"}


class VerifyError(Exception):
    """A failure safe to show the user."""


class ManualStep(NamedTuple):
    role: str
    name: str
    description: str
    command: str | None
    page: str | None
    check: str | None
    unless_secret: str | None = None


class RoleResult(NamedTuple):
    role: str
    status: str
    failure: str | None
    awaiting: list[str]


class ManualStepResult(NamedTuple):
    step: ManualStep
    done: bool
    detail: str | None = None


class VerifyReport(NamedTuple):
    node: str
    roles: list[RoleResult]
    manual_steps: list[ManualStepResult]
    reboot_pending: bool | None
    reboot_reason: str
    changed_tasks: int


def missing_verify_roles(role_names):
    """Selected roles that do not provide tasks/verify.yml."""
    missing = []
    for name in role_names:
        verify_tasks = ROLES_DIR / name / "tasks" / "verify.yml"
        if not verify_tasks.is_file():
            missing.append(name)
    return missing


def _require_string(mapping, key, location):
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VerifyError(f"{location}: {key}: expected a non-empty string")
    return value.strip()


def _optional_string(mapping, key, location):
    if key not in mapping or mapping[key] is None:
        return None
    return _require_string(mapping, key, location)


def _render_template(text, context, location):
    try:
        return text.format_map(context)
    except (KeyError, ValueError) as error:
        raise VerifyError(f"{location}: invalid placeholder ({error})") from None


def _optional_template(mapping, key, context, location):
    raw = _optional_string(mapping, key, location)
    if raw is None:
        return None
    return _render_template(raw, context, f"{location}.{key}")


def _parse_manual_step(role_name, raw, context, location, seen_names):
    if not isinstance(raw, dict):
        raise VerifyError(f"{location}: expected a mapping")

    unknown_step_keys = sorted(set(raw) - MANUAL_STEP_KEYS)
    if unknown_step_keys:
        raise VerifyError(
            f"{location}: unknown key(s): {', '.join(unknown_step_keys)}")

    name = _require_string(raw, "name", location)
    if not STEP_NAME.fullmatch(name):
        raise VerifyError(
            f"{location}: name: {name!r} must match [a-z][a-z0-9-]*")
    if name in seen_names:
        raise VerifyError(f"{location}: duplicate manual step name {name!r}")
    seen_names.add(name)

    description = _render_template(
        _require_string(raw, "description", location),
        context, f"{location}.description")
    command = _optional_template(raw, "command", context, location)
    page = _optional_template(raw, "page", context, location)
    if command is None and page is None:
        raise VerifyError(
            f"{location}: step {name!r} must specify 'command' or 'page'")
    check = _optional_template(raw, "check", context, location)
    unless_secret = _optional_string(raw, "unless_secret", location)

    return ManualStep(
        role=role_name,
        name=name,
        description=description,
        command=command,
        page=page,
        check=check,
        unless_secret=unless_secret,
    )


def load_role_manual_steps(role_name, *, context, secrets=()):
    """Load and expand manual_steps from roles/<role>/keel.yml if present."""
    path = ROLES_DIR / role_name / "keel.yml"
    if not path.is_file():
        return []

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise VerifyError(f"{path}: invalid YAML: {error}") from None
    except OSError as error:
        raise VerifyError(f"{path}: {error.strerror or error}") from None

    if data is None:
        return []
    if not isinstance(data, dict):
        raise VerifyError(f"{path}: expected a mapping at the top level")

    unknown = sorted(set(data) - KEEL_YAML_KEYS)
    if unknown:
        raise VerifyError(f"{path}: unknown key(s): {', '.join(unknown)}")

    raw_steps = data.get("manual_steps", [])
    if raw_steps is None:
        return []
    if not isinstance(raw_steps, list):
        raise VerifyError(f"{path}: manual_steps: expected a list")

    configured_secrets = set(secrets)
    steps = []
    seen_names = set()
    for index, raw in enumerate(raw_steps):
        location = f"{path}: manual_steps[{index}]"
        step = _parse_manual_step(role_name, raw, context, location, seen_names)
        if step.unless_secret is None or step.unless_secret not in configured_secrets:
            steps.append(step)
    return steps


def _strip_role_prefix(task_name, role_name):
    prefix = f"{role_name} : "
    if task_name.startswith(prefix):
        return task_name[len(prefix):]
    return task_name


def _field_text(mapping, key):
    return str(mapping.get(key) or "").strip()


def _failure_reason(role_name, entry):
    if not isinstance(entry, dict):
        return "check failed"

    task = _strip_role_prefix(_field_text(entry, "task"), role_name)
    msg = _field_text(entry, "msg")
    stderr = _field_text(entry, "stderr")
    stdout = _field_text(entry, "stdout")

    has_specific_message = bool(msg) and msg not in GENERIC_COMMAND_ERRORS
    if has_specific_message:
        detail = msg
    elif stderr:
        detail = stderr
    elif stdout:
        detail = stdout
    else:
        detail = msg or "check failed"

    if task and detail:
        return f"{task}: {detail}"
    return task or detail


def _iter_host_results(plays, node_name):
    """Yield each JSON-callback task and this node's result for it."""
    for play in plays:
        for task in play.get("tasks", []):
            host_result = task.get("hosts", {}).get(node_name)
            if isinstance(host_result, dict):
                yield task, host_result


def _first_host_error(plays, node_name, field):
    for _task, host_result in _iter_host_results(plays, node_name):
        if not host_result.get(field):
            continue
        message = host_result.get("msg") or host_result.get("stderr")
        if message:
            return str(message).strip()
    return None


def _extract_summary(plays, node_name):
    for task, host_result in _iter_host_results(plays, node_name):
        name = task.get("task", {}).get("name")
        if name == SUMMARY_TASK_NAME and "keel_verify_summary" in host_result:
            return host_result["keel_verify_summary"]
    return None


def _build_role_and_manual_results(selected_roles, manual_steps, failures,
                                   manual_checks, manual_details):
    step_results = []
    awaiting_by_role = {role: [] for role in selected_roles}
    for step in manual_steps:
        key = f"{step.role}/{step.name}"
        done = bool(manual_checks.get(key)) if step.check is not None else False
        detail = _field_text(manual_details, key) or None
        step_results.append(ManualStepResult(step=step, done=done, detail=detail))
        if not done:
            awaiting_by_role[step.role].append(step.name)

    role_results = []
    for role in selected_roles:
        if role in failures:
            reason = _failure_reason(role, failures[role])
            role_results.append(RoleResult(
                role=role, status="failed", failure=reason, awaiting=[]))
        elif awaiting_by_role[role]:
            role_results.append(RoleResult(
                role=role, status="awaiting", failure=None,
                awaiting=awaiting_by_role[role]))
        else:
            role_results.append(RoleResult(
                role=role, status="verified", failure=None, awaiting=[]))
    return role_results, step_results


def parse_ansible_output(raw_stdout, node_name, selected_roles, manual_steps):
    """Turn ansible.posix.json stdout into a VerifyReport."""
    try:
        payload = json.loads(raw_stdout)
    except ValueError:
        raise VerifyError(
            "ansible-playbook did not emit valid JSON output") from None

    if not isinstance(payload, dict):
        raise VerifyError("unexpected JSON structure from ansible-playbook")

    plays = payload.get("plays") or []
    stats = (payload.get("stats") or {}).get(node_name)
    if not isinstance(stats, dict):
        raise VerifyError(
            f"ansible-playbook returned no stats for node {node_name!r}")

    if stats.get("unreachable", 0) > 0:
        reason = _first_host_error(plays, node_name, "unreachable")
        suffix = f": {reason}" if reason else ""
        raise VerifyError(f"could not reach {node_name}{suffix}")

    if stats.get("failures", 0) > 0:
        reason = _first_host_error(plays, node_name, "failed")
        suffix = f": {reason}" if reason else ""
        raise VerifyError(f"verification playbook failed on {node_name}{suffix}")

    summary = _extract_summary(plays, node_name)
    if not isinstance(summary, dict):
        raise VerifyError(
            f"verification summary missing from playbook output for {node_name!r}")

    failures = summary.get("failures") or {}
    manual_checks = summary.get("manual_checks") or {}
    raw_details = summary.get("manual_details")
    manual_details = raw_details if isinstance(raw_details, dict) else {}
    changed_tasks = int(stats.get("changed", 0))
    role_results, step_results = _build_role_and_manual_results(
        selected_roles, manual_steps, failures, manual_checks, manual_details)

    reboot_pending = summary.get("reboot_pending")
    if reboot_pending is not None:
        reboot_pending = bool(reboot_pending)
    reboot_reason = str(summary.get("reboot_reason") or "").strip()

    return VerifyReport(
        node=node_name,
        roles=role_results,
        manual_steps=step_results,
        reboot_pending=reboot_pending,
        reboot_reason=reboot_reason,
        changed_tasks=changed_tasks,
    )


def report_passed(report):
    """True when every role's automated checks passed with zero changes."""
    has_failure = any(result.status == "failed" for result in report.roles)
    return not has_failure and report.changed_tasks == 0


def _format_reboot(reboot_pending, reboot_reason):
    if reboot_pending is None:
        return []
    if not reboot_pending:
        return ["Reboot: none"]

    reason_lines = [line.strip() for line in reboot_reason.splitlines()
                    if line.strip()]
    if not reason_lines:
        return ["Reboot: pending"]
    if len(reason_lines) == 1:
        return [f"Reboot: pending ({reason_lines[0]})"]
    return ["Reboot: pending", *(f"  {detail}" for detail in reason_lines)]


def _format_manual_step(item):
    step = item.step
    if item.done:
        return [f"  [x] {step.role} / {step.name}: {step.description} (done)"]

    lines = [f"  [ ] {step.role} / {step.name}: {step.description}"]
    if step.command is not None:
        lines.append(f"      command: {step.command}")
    if step.page is not None:
        lines.append(f"      page: {step.page}")
    if item.detail is not None:
        for detail_line in item.detail.splitlines():
            stripped = detail_line.strip()
            if stripped:
                lines.append(f"      {stripped}")
    return lines


def format_report(report):
    """Format a VerifyReport for terminal display."""
    lines = [f"Node: {report.node}"]
    for result in report.roles:
        if result.status == "failed":
            lines.append(f"  {result.role}: failed — {result.failure}")
        elif result.status == "awaiting":
            waiting = ", ".join(result.awaiting)
            lines.append(f"  {result.role}: awaiting {waiting}")
        else:
            lines.append(f"  {result.role}: verified")

    lines.extend(_format_reboot(report.reboot_pending, report.reboot_reason))

    if report.manual_steps:
        lines.append("")
        lines.append(f"Manual steps for {report.node}:")
        for item in report.manual_steps:
            lines.extend(_format_manual_step(item))

    return "\n".join(lines)


def _run_verify_playbook(ansible_playbook, node_inventory, extra_vars):
    """Run verify.yml with JSON stdout and return (returncode, stdout, stderr)."""
    with tempfile.TemporaryDirectory(prefix="keel-verify-") as staging:
        inventory_path = Path(staging) / "inventory.json"
        vars_path = Path(staging) / "vars.json"
        inventory_path.write_text(json.dumps(node_inventory), encoding="utf-8")
        vars_path.write_text(json.dumps(extra_vars), encoding="utf-8")
        os.chmod(inventory_path, 0o600)
        os.chmod(vars_path, 0o600)

        env = configure.ansible_playbook_env()
        env["ANSIBLE_STDOUT_CALLBACK"] = JSON_CALLBACK
        command = [
            ansible_playbook, str(VERIFY_PLAYBOOK),
            "-i", str(inventory_path),
            "-e", f"@{vars_path}",
        ]
        try:
            result = subprocess.run(
                command, cwd=VERIFY_PLAYBOOK.parent, env=env,
                capture_output=True, text=True, check=False)
        except OSError as error:
            raise VerifyError(
                "could not run ansible-playbook: "
                f"{error.strerror or error}") from None
        return result.returncode, result.stdout, result.stderr


def verify(argv):
    parser = argparse.ArgumentParser(
        prog="keel-verify",
        description="Verify a node's roles, reboot status, and manual steps.")
    parser.add_argument("fleet_dir", type=Path,
                        help="the fleet directory (fleet.yaml and nodes/)")
    parser.add_argument("node", help="the node's name, matching its file")
    parser.add_argument("--role", metavar="NAME",
                        help="verify only this role instead of the selection")
    parser.add_argument("--data-device", metavar="PATH",
                        help="block device for the Btrfs data volume "
                             "(for example /dev/sdb); defaults to the "
                             "OpenTofu data volume for created nodes")
    args = parser.parse_args(argv)

    if args.role is not None and not configure.ROLE_NAME.fullmatch(args.role):
        print(f"keel-verify: invalid role name {args.role!r}",
              file=sys.stderr)
        return 2
    if args.data_device is not None and not args.data_device.startswith("/"):
        print("keel-verify: --data-device must be an absolute path",
              file=sys.stderr)
        return 2

    report = fleet.validate_fleet_dir(args.fleet_dir)
    if report.problems:
        for problem in report.problems:
            print(problem, file=sys.stderr)
        print(f"keel-verify: {len(report.problems)} problem(s) in "
              f"{args.fleet_dir}", file=sys.stderr)
        return 1
    try:
        fleet_file, nodes = fleet.load_fleet(args.fleet_dir)
    except ValueError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        return 1

    node = nodes.get(args.node)
    if node is None:
        known = ", ".join(sorted(nodes)) or "none"
        print(f"keel-verify: no node named {args.node!r} in "
              f"{args.fleet_dir} (nodes: {known})", file=sys.stderr)
        return 1

    selected = configure.select_roles(node.get("tools"))
    if args.role is not None:
        if args.role in selected:
            selected = [args.role]
        else:
            print(f"keel-verify: node {args.node!r} does not select "
                  f"role {args.role!r} (selected: {', '.join(selected)})",
                  file=sys.stderr)
            return 2

    missing = missing_verify_roles(selected)
    if missing:
        for role in missing:
            print(f"keel-verify: role {role!r} has no verify tasks at "
                  f"{ROLES_DIR / role / 'tasks' / 'verify.yml'}",
                  file=sys.stderr)
        print("keel-verify: refusing to run; a selected role has no "
              "verification checks", file=sys.stderr)
        return 1

    try:
        host, user = configure.node_connection(node, command="keel-verify")
    except configure.ConfigureError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        return 1

    provider = node.get("provider")
    data_device = args.data_device or ""
    data_volume_id = ""
    # Only the base role reads the data volume, and a created node's is in
    # the OpenTofu state unless the operator named a device.
    data_volume_from_state = (
        provider in fleet.CREATED_PROVIDERS
        and "base" in selected
        and not data_device
    )
    if data_volume_from_state:
        try:
            secrets = fleet_secrets.unlock(args.fleet_dir, names=(create.STATE_SECRET,))
            host, user, data_device, data_volume_id = configure.created_node_connection(
                args.fleet_dir, args.node, provider, secrets, tailnet_host=host)
        except (fleet_secrets.SecretsError, configure.ConfigureError,
                create.CreateError) as error:
            print(f"keel-verify: {error}", file=sys.stderr)
            return 1

    try:
        execution_user = configure.execution_user_default()
    except configure.ConfigureError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        return 1

    context = {
        "node": args.node,
        "host": host,
        "user": user,
        "execution_user": execution_user,
    }
    fleet_secret_names = fleet_file.get("secrets") or []
    manual_steps = []
    try:
        for role in selected:
            manual_steps.extend(
                load_role_manual_steps(role, context=context,
                                       secrets=fleet_secret_names))
    except VerifyError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        return 1

    manual_checks = [
        {"role": step.role, "step": step.name, "command": step.check}
        for step in manual_steps
        if step.check is not None
    ]
    node_git = node.get("git") or {}
    node_agentfiles = node.get("agentfiles") or {}
    extra_vars = {
        "keel_node_name": args.node,
        "keel_provider": provider,
        "keel_root_public_key": fleet_file["ssh_keys"]["root"],
        "keel_execution_public_key": fleet_file["ssh_keys"]["execution"],
        "keel_data_device": data_device,
        "keel_data_volume_id": data_volume_id,
        "keel_git_name": node_git.get("name", ""),
        "keel_git_email": node_git.get("email", ""),
        "keel_git_token_configured": fleet.GITHUB_TOKEN_SECRET in fleet_secret_names,
        "keel_roles": selected,
        "keel_tools": list(node.get("tools") or []),
        "keel_manual_checks": manual_checks,
        "keel_execution_user": execution_user,
        "keel_kache": node.get("kache") or {},
        "keel_agentfiles_revision": node_agentfiles.get("revision", "main"),
        "keel_agentfiles_pull_timer": node_agentfiles.get("pull_timer", False),
    }
    node_inventory = configure.inventory(args.node, host, user)

    try:
        ansible_playbook = fleet_secrets.find_tool("ansible-playbook")
    except fleet_secrets.SecretsError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        return 1

    stdout = ""
    stderr = ""
    try:
        returncode, stdout, stderr = _run_verify_playbook(
            ansible_playbook, node_inventory, extra_vars)
        verify_report = parse_ansible_output(
            stdout, args.node, selected, manual_steps)
    except VerifyError as error:
        print(f"keel-verify: {error}", file=sys.stderr)
        if stderr and not stdout.strip():
            print(stderr.strip(), file=sys.stderr)
        return 1

    print(format_report(verify_report))

    if verify_report.changed_tasks > 0:
        print(
            f"keel-verify: verify run changed {verify_report.changed_tasks} "
            f"task(s) on {args.node}; checks must be read-only",
            file=sys.stderr)
        return 1

    if returncode != 0 and report_passed(verify_report):
        print(
            f"keel-verify: ansible-playbook exited {returncode}",
            file=sys.stderr)
        return 1

    return 0 if report_passed(verify_report) else 1
