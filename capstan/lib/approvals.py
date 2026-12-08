"""Decisions and host scripts for `capstan-approve` (D-035, D-036).

Pure, so they test without Paseo or a host; cli.py does the I/O.
"""

import base64
import binascii
import json
import re
import shlex

import fleet


# Short enough to type from the guard's output, long enough that a typo can't
# land on another finding by chance.
MIN_PREFIX_DIGITS = 12
HASH_PREFIX = re.compile(rf"(?:sha256:)?(?P<digits>[0-9a-f]{{{MIN_PREFIX_DIGITS},64}})")
# The line a host's scan prints before its findings.
SCAN_MARKER = "capstan-approve-scan:"
HEREDOC_END = "CAPSTAN_APPROVALS_END"


class ApprovalError(ValueError):
    pass


def ticket_range(feature, ticket_id, base):
    """The ticket's commits that origin's feature base doesn't have, as a guard range."""
    return f"refs/heads/wip/{feature}/{ticket_id} --not refs/remotes/origin/{base}"


def scan_script(checkout, feature, ticket_id, base):
    """A host script that fetches the feature base and prints the ticket's findings.

    A Paseo terminal wraps long lines, so the guard's one JSON line is printed
    as base64 after a marker, which `read_scan` joins back up. The host's own
    `PATH` comes first, and `~/.local/bin`, where `capstan-sync` links the
    guard, is the fallback for a non-login shell.
    """
    q = shlex.quote
    base_ref = f"refs/remotes/origin/{base}"
    rev_range = ticket_range(feature, ticket_id, base)
    return "\n".join([
        "set -e",
        'PATH="$PATH:$HOME/.local/bin"',
        f"git -C {q(checkout)} fetch --quiet origin {q(f'+refs/heads/{base}:{base_ref}')}",
        f"findings=$(capstan-guard --hashes --repo {q(checkout)} {q(rev_range)})",
        f"printf '%s\\n' {q(SCAN_MARKER)}",
        'printf \'%s\' "$findings" | base64 | tr -d \'\\n\'',
    ])


def read_scan(output):
    """The findings a `scan_script` printed, each with a full value hash."""
    _, marker, encoded = output.rpartition(SCAN_MARKER)
    if not marker:
        raise ApprovalError("the scan printed no findings")
    # Undo the terminal's wrapping; base64 has no whitespace of its own.
    joined = "".join(encoded.split())
    try:
        findings = json.loads(base64.b64decode(joined, validate=True))
    except (binascii.Error, ValueError):
        raise ApprovalError("the scan's findings couldn't be decoded") from None
    is_list = isinstance(findings, list)
    if not is_list or not all(has_hash(finding) for finding in findings):
        raise ApprovalError("the scan returned findings without full value hashes")
    return findings


def has_hash(finding):
    value = finding.get("hash") if isinstance(finding, dict) else None
    return isinstance(value, str) and fleet.APPROVAL_HASH.fullmatch(value) is not None


def listing(findings, approved):
    """Findings as `capstan-approve` prints them, each marked approved or not."""
    return [{"hash": finding["hash"], "rule": finding["rule"], "file": finding["file"],
             "line": finding["line"], "commit": finding["commit"],
             "approved": finding["hash"] in approved}
            for finding in findings]


def match_prefixes(prefixes, findings):
    """The finding each prefix names, one per scanned hash.

    Every prefix must be MIN_PREFIX_DIGITS to 64 hex digits and match exactly
    one hash the scan returned; otherwise nothing is matched, and the error
    names each prefix that failed.
    """
    by_hash = {}
    for finding in findings:
        by_hash.setdefault(finding["hash"], finding)

    matched, problems = {}, []
    for prefix in prefixes:
        found = HASH_PREFIX.fullmatch(prefix)
        if not found:
            problems.append(f"{prefix} isn't {MIN_PREFIX_DIGITS}-64 lowercase hex digits")
            continue
        wanted = "sha256:" + found["digits"]
        hits = [value for value in by_hash if value.startswith(wanted)]
        if not hits:
            problems.append(f"{prefix} matches no finding in the scan")
        elif len(hits) > 1:
            problems.append(f"{prefix} matches {len(hits)} findings; give more digits")
        else:
            matched[hits[0]] = by_hash[hits[0]]
    if problems:
        raise ApprovalError("nothing recorded: " + "; ".join(problems))
    return list(matched.values())


def add_approvals(entries, findings, ticket_id, note, recorded):
    """`entries` plus a record for each finding not approved yet, and the hashes added."""
    approved = {entry["hash"] for entry in entries}
    added = [{"hash": finding["hash"], "rule": finding["rule"], "file": finding["file"],
              "ticket": ticket_id, "note": note, "recorded": recorded}
             for finding in findings if finding["hash"] not in approved]
    return [*entries, *added], [entry["hash"] for entry in added]


def sync_targets(states):
    """One placement per remote host, in the order the states list them.

    The states are a feature's ticket and check states; a placement on this node
    needs no copy.
    """
    targets = {}
    for state in states.values():
        placement = state.get("placement")
        is_remote = placement is not None and placement.get("server_id") is not None
        if is_remote:
            targets.setdefault(placement["host"], placement)
    return list(targets.values())


def copy_script(repo_key, feature, text):
    """A host script that replaces its copy of the feature's approvals with `text`.

    It writes a temporary file beside the target and moves it into place, so a
    guard there never reads half a file. The heredoc can't end early: every
    line YAML writes at the top level of the file starts with `approvals:` or
    `- `, and everything else is indented.
    """
    state_dir = shlex.quote(f"{repo_key}/{feature}")
    body = text if text.endswith("\n") else text + "\n"
    return "\n".join([
        "set -e",
        f"state=$HOME/.local/state/capstan/{state_dir}",
        'mkdir -p "$state"',
        'staged=$(mktemp "$state/.approvals.yaml.XXXXXX")',
        f"cat >\"$staged\" <<'{HEREDOC_END}'",
        body + HEREDOC_END,
        'mv "$staged" "$state/approvals.yaml"',
    ])


def delete_targets(states):
    """One placement per remote host to delete from, cleaned or not.

    The states are a feature's ticket and check states. A placement on this
    node needs no host; a placement whose worktree was torn down is kept in
    `cleaned_placement`, and its host may still hold a copy.
    """
    targets = {}
    for state in states.values():
        for key in ("placement", "cleaned_placement"):
            placement = state.get(key)
            is_remote = placement is not None and placement.get("server_id") is not None
            if is_remote:
                targets.setdefault(placement["host"], placement)
    return list(targets.values())


def delete_script(repo_key, feature):
    """A host script that removes the feature's approvals file, if it has one."""
    state_dir = shlex.quote(f"{repo_key}/{feature}")
    return "\n".join([
        "set -e",
        f"state=$HOME/.local/state/capstan/{state_dir}",
        'rm -f "$state/approvals.yaml"',
    ])
