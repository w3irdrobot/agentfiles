"""Land a ticket's wip branch on its feature branch, and guard pushes.

Merges happen in a throwaway detached worktree, so the repo's own checkouts are
never touched and a conflict can't leave anything half-merged.
"""

from contextlib import contextmanager
import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile


class GitError(RuntimeError):
    pass


# Long enough for a big fetch; short enough that a stalled remote can't hold a lock.
GIT_TIMEOUT_SECONDS = 10 * 60
def git(repo, *args, check=True):
    try:
        # Fail instead of waiting on a credential prompt nobody will answer.
        result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                                text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                                timeout=GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {' '.join(args)}: no answer in "
                       f"{GIT_TIMEOUT_SECONDS // 60} minutes") from None
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def output(repo, *args):
    return git(repo, *args).stdout.strip()


def ref_exists(repo, ref):
    return git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def check_name(kind, value):
    """Feature names and ticket IDs go into branch names, paths, and shell scripts."""
    if not NAME.fullmatch(value):
        raise GitError(f"{kind} {value!r} may use only letters, digits, `-`, and `_`")


GITHUB_REMOTE = re.compile(r"^(?:git@|ssh://git@|https://)([^/:]+)[/:](.+?)(?:\.git)?/?$")


def repo_key(remote_url):
    """`host/owner/name` for a remote URL, which keys Capstan's state directory."""
    found = GITHUB_REMOTE.match(remote_url)
    if not found:
        raise GitError(f"can't tell host/owner/name from remote {remote_url}")
    return f"{found.group(1)}/{found.group(2)}"


def origin_tip(repo, branch):
    """The commit origin's `branch` is at now, or None when origin has no such branch."""
    ref = f"refs/heads/{branch}"
    # ls-remote matches ref tails, so keep only the exact ref.
    listed = [line.split("\t") for line in output(repo, "ls-remote", "origin", ref).splitlines()]
    tips = [commit for commit, name in listed if name == ref]
    return tips[0] if tips else None


def default_branch(repo):
    head = git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", check=False)
    if head.returncode != 0:
        raise GitError("origin/HEAD isn't set; run `git remote set-head origin --auto`")
    return head.stdout.strip()


def feature_base(repo, feature):
    """The origin branch a ticket starts from: `feat/<feature>`, or the default branch.

    Asks origin directly, so a single-branch clone or a stale fetch can't hide
    the feature branch.
    """
    feat = f"feat/{feature}"
    lookup = git(repo, "ls-remote", "--exit-code", "origin", f"refs/heads/{feat}", check=False)
    if lookup.returncode == 0:
        return feat
    # 2 means origin answered and has no such branch; anything else is a failed lookup.
    if lookup.returncode != 2:
        raise GitError(f"couldn't ask origin for {feat}: {lookup.stderr.strip()}")
    symref = output(repo, "ls-remote", "--symref", "origin", "HEAD").splitlines()[0]
    if not symref.startswith("ref: refs/heads/"):
        raise GitError(f"can't tell origin's default branch from: {symref}")
    return symref.removeprefix("ref: refs/heads/").split("\t", 1)[0]


DESLOP_SKIP_LIMIT = 35


def check_deslop_skip(repo, feature, tip):
    branch = feature_base(repo, feature)
    base = f"refs/remotes/origin/{branch}"
    git(repo, "fetch", "--quiet", "origin", f"+refs/heads/{branch}:{base}")
    start = output(repo, "merge-base", base, tip)
    # A rename introduces a new path. Count the delete and add separately.
    diff = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv")
    stats = git(repo, *diff, "--numstat", "-z", start, tip).stdout
    lines = 0
    for entry in stats.split("\0")[:-1]:
        added, deleted, _ = entry.split("\t", 2)
        if added == "-":
            lines += DESLOP_SKIP_LIMIT
        else:
            lines += int(added) + int(deleted)
    added_paths = output(repo, *diff, "--name-only", "--diff-filter=A", start, tip)
    if lines >= DESLOP_SKIP_LIMIT or added_paths:
        reason = (f"Deslop skip requires fewer than {DESLOP_SKIP_LIMIT} changed lines "
                  f"and no added files; found {lines} changed lines "
                  f"(each binary counts as {DESLOP_SKIP_LIMIT})")
        if added_paths:
            reason += f"\nAdded paths:\n{added_paths}"
        raise GitError(reason)
    return lines


@contextmanager
def scratch_worktree(repo, start):
    with tempfile.TemporaryDirectory(prefix="capstan-merge-") as parent:
        path = f"{parent}/checkout"
        git(repo, "worktree", "add", "--detach", path, start)
        try:
            yield path
        finally:
            git(repo, "worktree", "remove", "--force", path)


def conflicted_paths(checkout):
    return output(checkout, "diff", "--name-only", "--diff-filter=U").splitlines()


def check_approvals(wip, tip, qa_commit, deslop_commit):
    """Both gates must name the exact commit being merged. After a small fix
    round, Hamster carries Deslop's pass forward with `capstan-gate --carried-from`
    (D-024)."""
    for gate, approved in (("QA", qa_commit), ("Deslop", deslop_commit)):
        if approved != tip:
            raise GitError(f"{gate} passed {approved}, but {wip} is at {tip}; nothing merged")


def merge_ticket(repo, feature, ticket_id, *, qa_commit, deslop_commit, guard,
                 preserve_commits=False, message=None):
    """Land the approved tip of `wip/<feature>/<ticket_id>` on `feat/<feature>`.

    Returns `{"result": "merged", "commit": ..., "tip": ...}` or
    `{"result": "conflict", "paths": [...]}`; nothing is pushed on a conflict.
    `guard(checkout, rev_range)` runs before the push and raises to stop it.
    """
    feat, wip = f"feat/{feature}", f"wip/{feature}/{ticket_id}"
    git(repo, "fetch", "--prune", "origin")
    # Full ref names, so a local branch or tag called `origin/...` can't stand in.
    remote_wip, remote_feat = f"refs/remotes/origin/{wip}", f"refs/remotes/origin/{feat}"
    if not ref_exists(repo, remote_wip):
        raise GitError(f"origin has no {wip}")
    tip = output(repo, "rev-parse", remote_wip)
    check_approvals(wip, tip, qa_commit, deslop_commit)
    base = remote_feat if ref_exists(repo, remote_feat) else default_branch(repo)
    start = output(repo, "rev-parse", base)

    with scratch_worktree(repo, start) as checkout:
        if preserve_commits:
            merged = git(checkout, "merge", "--no-edit", "-m", f"Merge {wip}", tip, check=False)
        else:
            merged = git(checkout, "merge", "--squash", tip, check=False)
        if merged.returncode != 0:
            # The scratch worktree is thrown away, so nothing needs aborting.
            paths = conflicted_paths(checkout)
            if not paths:
                raise GitError(f"merging {wip}: {merged.stderr.strip() or merged.stdout.strip()}")
            return {"result": "conflict", "ticket": ticket_id, "paths": paths}

        if not preserve_commits:
            staged = git(checkout, "diff", "--cached", "--quiet", check=False)
            if staged.returncode == 0:
                raise GitError(f"{wip} has nothing that isn't already on {feat}")
            commit_squash(checkout, start, tip, message)

        guard(checkout, f"{start}..HEAD")
        commit = output(checkout, "rev-parse", "HEAD")
        git(checkout, "push", "origin", f"HEAD:refs/heads/{feat}")
    # The lease keeps a worker's newer push to the wip branch from being deleted unmerged.
    git(repo, "push", f"--force-with-lease=refs/heads/{wip}:{tip}", "origin", f":refs/heads/{wip}")
    return {"result": "merged", "ticket": ticket_id, "commit": commit, "tip": tip}


def commit_squash(checkout, start, tip, message):
    """Commit the staged squash; one wip commit keeps its own message and author."""
    wip_commits = output(checkout, "rev-list", f"{start}..{tip}").splitlines()
    if message:
        git(checkout, "commit", "--quiet", "-m", message)
    elif len(wip_commits) == 1:
        git(checkout, "commit", "--quiet", "--reuse-message", wip_commits[0])
    else:
        raise GitError(f"{len(wip_commits)} wip commits; pass --message for the squash")


SCAN_LOG_OPTIONS = "-m --text --no-textconv --no-ext-diff"


def gitleaks_findings(gitleaks, config, checkout, rev_range):
    """Return finding metadata and value hashes for `rev_range`.

    Ignores the repo's own `.gitleaks.toml`, `.gitleaksignore`, and
    `gitleaks:allow` comments: they're under a worker's control, so honoring
    them would let a worker allow its own secret. `-m` diffs merge commits
    against each parent, so a secret added while resolving a conflict is seen,
    and the text options stop `.gitattributes` from hiding a file's contents.
    """
    # gitleaks exits 0 and finds nothing when git can't read the range.
    git(checkout, "rev-list", "--quiet", *shlex.split(rev_range))
    command = [
        str(gitleaks), "git", "--no-banner", "--log-level", "error",
        "--config", str(config), "--gitleaks-ignore-path", str(config.parent),
        "--ignore-gitleaks-allow", "--report-format", "json", "--report-path", "-",
        "--exit-code", "0", "--log-opts", f"{SCAN_LOG_OPTIONS} {rev_range}", str(checkout),
    ]
    result = subprocess.run(command, capture_output=True)
    if result.returncode != 0 or result.stderr.strip():
        # The unredacted scanner's diagnostics may contain a flagged value.
        raise GitError("gitleaks failed to scan the range")
    try:
        return summarize_findings(json.loads(result.stdout or b"[]"))
    except (AttributeError, KeyError, TypeError, ValueError):
        raise GitError("gitleaks returned an invalid report") from None


def summarize_findings(report):
    """Reduce a report to finding metadata and value hashes, dropping the raw fields."""
    if not isinstance(report, list):
        raise ValueError("expected a list of findings")
    findings = []
    for finding in report:
        # Hash the value here and drop both raw fields, so nothing downstream can
        # print or keep them.
        digest = hashlib.sha256(finding.pop("Secret").encode("utf-8")).hexdigest()
        finding.pop("Match", None)
        summary = {
            "rule": finding["RuleID"],
            "file": finding["File"],
            "line": finding["StartLine"],
            "commit": finding["Commit"],
            "hash": f"sha256:{digest}",
        }
        if summary not in findings:  # `-m` reports a merge's finding once per parent
            findings.append(summary)
    return findings
