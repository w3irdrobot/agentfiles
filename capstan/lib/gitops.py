"""Land a ticket's wip branch on its feature branch, and guard pushes.

Merges happen in a throwaway detached worktree, so the repo's own checkouts are
never touched and a conflict can't leave anything half-merged.
"""

from contextlib import contextmanager
import os
import re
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
    if not NAME.match(value):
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


def missing_base(feature, base):
    return GitError(f"origin has no {base} for {feature} to stack on")


def check_base(repo, feature, base):
    """Refuse a stacked feature's base unless origin has it."""
    if origin_tip(repo, base) is None:
        raise missing_base(feature, base)


def feature_base(repo, feature, stacked_on=None):
    """The origin branch a ticket starts from: `feat/<feature>`, or the feature's base.

    The base is `stacked_on` for a stacked feature and the default branch
    otherwise. Asks origin directly, so a single-branch clone or a stale fetch
    can't hide the feature branch.
    """
    feat = f"feat/{feature}"
    lookup = git(repo, "ls-remote", "--exit-code", "origin", f"refs/heads/{feat}", check=False)
    if lookup.returncode == 0:
        return feat
    # 2 means origin answered and has no such branch; anything else is a failed lookup.
    if lookup.returncode != 2:
        raise GitError(f"couldn't ask origin for {feat}: {lookup.stderr.strip()}")
    if stacked_on is not None:
        check_base(repo, feature, stacked_on)
        return stacked_on
    symref = output(repo, "ls-remote", "--symref", "origin", "HEAD").splitlines()[0]
    if not symref.startswith("ref: refs/heads/"):
        raise GitError(f"can't tell origin's default branch from: {symref}")
    return symref.removeprefix("ref: refs/heads/").split("\t", 1)[0]


DESLOP_SKIP_LIMIT = 35


def check_deslop_skip(repo, feature, tip, stacked_on=None):
    branch = feature_base(repo, feature, stacked_on)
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


def merge_ticket(repo, feature, ticket_id, *, qa_commit, deslop_commit,
                 preserve_commits=False, message=None, stacked_on=None):
    """Land the approved tip of `wip/<feature>/<ticket_id>` on `feat/<feature>`.

    A missing `feat/<feature>` starts from `stacked_on`, or from the default
    branch for an unstacked feature.
    Returns `{"result": "merged", "commit": ..., "tip": ...}` or
    `{"result": "conflict", "paths": [...]}`; nothing is pushed on a conflict.
    """
    feat, wip = f"feat/{feature}", f"wip/{feature}/{ticket_id}"
    git(repo, "fetch", "--prune", "origin")
    # Full ref names, so a local branch or tag called `origin/...` can't stand in.
    remote_wip, remote_feat = f"refs/remotes/origin/{wip}", f"refs/remotes/origin/{feat}"
    if not ref_exists(repo, remote_wip):
        raise GitError(f"origin has no {wip}")
    tip = output(repo, "rev-parse", remote_wip)
    check_approvals(wip, tip, qa_commit, deslop_commit)
    if ref_exists(repo, remote_feat):
        base = remote_feat
    elif stacked_on is None:
        base = default_branch(repo)
    else:
        base = f"refs/remotes/origin/{stacked_on}"
        if not ref_exists(repo, base):
            raise missing_base(feature, stacked_on)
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


def default_branch_name(repo):
    """Origin's default branch short name (e.g. `main` or `master`)."""
    head = git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", check=False)
    if head.returncode == 0:
        return head.stdout.strip().removeprefix("refs/remotes/origin/")
    symref = output(repo, "ls-remote", "--symref", "origin", "HEAD").splitlines()[0]
    if not symref.startswith("ref: refs/heads/"):
        raise GitError(f"can't tell origin's default branch from: {symref}")
    return symref.removeprefix("ref: refs/heads/").split("\t", 1)[0]


def resolve_base_branch(repo, stacked_on=None):
    """The configured feature base branch (stacked branch or origin's default)."""
    if stacked_on:
        return stacked_on
    return default_branch_name(repo)


def tree_sha(repo, commit):
    return output(repo, "rev-parse", f"{commit}^{{tree}}")


def merge_base(repo, ref_a, ref_b):
    return output(repo, "merge-base", ref_a, ref_b)


def is_ancestor(repo, ancestor, descendant):
    return git(repo, "merge-base", "--is-ancestor", ancestor, descendant, check=False).returncode == 0


def changed_files(repo, old_ref, new_ref):
    """Repo-relative files changed between two commits."""
    if old_ref == new_ref:
        return []
    listed = output(repo, "diff", "--name-only", old_ref, new_ref)
    return [line for line in listed.splitlines() if line]


DEPENDENCY_MANIFESTS = frozenset({
    "Cargo.toml",
    "Cargo.lock",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "go.mod",
    "go.sum",
    "pyproject.toml",
    "requirements.txt",
    "poetry.lock",
    "flake.nix",
    "flake.lock",
    "Gemfile",
    "Gemfile.lock",
})

SYMBOL_DEF = re.compile(
    r"^\+\s*(?:export\s+)?(?:async\s+)?(?:pub(?:\([^)]*\))?\s+)?"
    r"(?:def|class|fn|func|struct|enum|trait|interface|type|const|let|var)\s+"
    r"([A-Za-z_][A-Za-z0-9_]{3,})\b"
)
GENERIC_SYMBOLS = frozenset({
    "main", "test", "tests", "init", "setup", "teardown", "config", "error",
    "errors", "result", "value", "values", "data", "item", "items", "index",
    "utils", "helper", "helpers", "common", "base", "default", "build",
    "create", "update", "delete", "read", "write", "load", "save", "check",
    "start", "stop", "close", "open", "run", "parse", "render", "format",
    "handle", "process", "state", "status", "name", "path", "file", "line",
})


def extract_feature_symbols(repo, base_commit, feature_commit, feature_files):
    """Candidate module stems and defined symbols modified by the feature.

    Used to detect newly introduced base-branch consumers that import or call
    code touched by the feature.
    """
    tokens = set()
    for path in feature_files:
        base_name = os.path.basename(path)
        stem, _ = os.path.splitext(base_name)
        if len(stem) >= 4 and stem.lower() not in GENERIC_SYMBOLS:
            tokens.add(stem)
        # Also include module-like relative path without extension (e.g. auth/session, auth.session).
        no_ext, _ = os.path.splitext(path)
        if "/" in no_ext:
            tokens.add(no_ext)
            tokens.add(no_ext.replace("/", "."))

    diff = git(repo, "diff", "--unified=0", base_commit, feature_commit, check=False).stdout
    for line in diff.splitlines():
        if line.startswith("+++"):
            continue
        match = SYMBOL_DEF.match(line)
        if match:
            sym = match.group(1)
            if sym.lower() not in GENERIC_SYMBOLS:
                tokens.add(sym)
    return sorted(tokens)


def check_merge_tree(repo, base_sha, feature_sha):
    """Evaluate integrated mergeability of `feature_sha` against `base_sha` without
    modifying the working tree.

    Returns `(clean: bool, conflicts: list[str], tree_sha: str | None)`.
    """
    result = git(repo, "merge-tree", "--write-tree", "--name-only", base_sha, feature_sha,
                 check=False)
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if result.returncode == 0:
        return True, [], (lines[0] if lines else None)
    # On conflict, git merge-tree --write-tree --name-only prints tree SHA on line 1,
    # then conflicted filenames, then blank line / informational messages.
    conflicts = []
    for line in lines[1:]:
        if line.startswith("CONFLICT ") or " " in line and ":" in line:
            continue
        if line and not line.startswith(("Auto-merging", "CONFLICT")):
            conflicts.append(line)
    return False, conflicts, (lines[0] if lines else None)


def detect_base_consumers(repo, old_base_sha, new_base_sha, feature_files, feature_symbols):
    """Inspect files changed on `origin/<base>` between `old_base_sha` and `new_base_sha`.

    Returns `(overlapping_files, new_consumers)` where `new_consumers` lists
    base-branch files referencing modules or symbols changed by the feature, or
    changing shared dependency manifests.
    """
    base_changed = changed_files(repo, old_base_sha, new_base_sha)
    if not base_changed:
        return [], []

    feature_set = set(feature_files)
    feature_dirs = {os.path.dirname(path) for path in feature_files if os.path.dirname(path)}
    overlapping = []
    consumers = []

    symbol_patterns = [
        (token, re.compile(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])"))
        for token in feature_symbols
    ]

    for path in base_changed:
        if path in feature_set:
            overlapping.append(path)
            continue
        if os.path.basename(path) in DEPENDENCY_MANIFESTS:
            consumers.append({
                "path": path,
                "matched_refs": [os.path.basename(path)],
                "reason": "dependency manifest changed on base",
            })
            continue
        # Read file at new_base_sha (if not deleted) to inspect references.
        shown = git(repo, "show", f"{new_base_sha}:{path}", check=False)
        if shown.returncode != 0:
            # Deleted file in same directory as feature files is an overlapping change.
            if os.path.dirname(path) in feature_dirs:
                overlapping.append(path)
            continue
        content = shown.stdout
        matched = [token for token, pattern in symbol_patterns if pattern.search(content)]
        if matched:
            consumers.append({
                "path": path,
                "matched_refs": matched[:5],
                "reason": "references feature module/symbol",
            })
        elif os.path.dirname(path) in feature_dirs:
            overlapping.append(path)

    return sorted(overlapping), consumers


def inspect_branch_state(repo, feature, state, *, stacked_on=None, fetch=True):
    """Collect live Git facts for `review.evaluate_freshness`."""
    base_branch = resolve_base_branch(repo, stacked_on or (state or {}).get("base"))
    feat_branch = f"feat/{feature}"
    remote_base = f"refs/remotes/origin/{base_branch}"
    remote_feat = f"refs/remotes/origin/{feat_branch}"

    if fetch:
        git(repo, "fetch", "--quiet", "origin",
            f"+refs/heads/{base_branch}:{remote_base}")
        if origin_tip(repo, feat_branch) is not None:
            git(repo, "fetch", "--quiet", "origin",
                f"+refs/heads/{feat_branch}:{remote_feat}")

    if not ref_exists(repo, remote_base):
        raise GitError(f"origin has no {base_branch}")
    if not ref_exists(repo, remote_feat):
        raise GitError(f"origin has no {feat_branch}")

    current_base_sha = output(repo, "rev-parse", remote_base)
    current_feat_sha = output(repo, "rev-parse", remote_feat)
    current_feat_tree = tree_sha(repo, current_feat_sha)
    current_mb_sha = merge_base(repo, current_base_sha, current_feat_sha)
    base_anc = is_ancestor(repo, current_base_sha, current_feat_sha)
    merge_clean, merge_conflicts, _ = check_merge_tree(repo, current_base_sha, current_feat_sha)

    feature_files = changed_files(repo, current_mb_sha, current_feat_sha)
    feature_symbols = extract_feature_symbols(repo, current_mb_sha, current_feat_sha, feature_files)

    # Collect per-evidence facts for the latest record of each base check.
    latest = {}
    for entry in (state or {}).get("evidence", ()):
        base_check = entry.get("base_check") or entry["check_id"]
        latest[base_check] = entry

    per_evidence = {}
    for base_check, ev in latest.items():
        if base_check == "design-review":
            continue
        ev_feat = ev["feature_sha"]
        ev_base = ev.get("base_sha")
        feat_anc = ref_exists(repo, ev_feat) and is_ancestor(repo, ev_feat, current_feat_sha)
        if ev_feat == current_feat_sha:
            feat_changed = []
        elif ref_exists(repo, ev_feat):
            feat_changed = changed_files(repo, ev_feat, current_feat_sha)
        else:
            feat_changed = list(feature_files)

        if not ev_base or ev_base == current_base_sha:
            base_changed = []
            overlapping = []
            new_consumers = []
        elif ref_exists(repo, ev_base):
            base_changed = changed_files(repo, ev_base, current_base_sha)
            overlapping, new_consumers = detect_base_consumers(
                repo, ev_base, current_base_sha, feature_files, feature_symbols)
        else:
            base_changed = []
            overlapping = list(feature_files)
            new_consumers = []

        per_evidence[base_check] = {
            "feature_is_ancestor": feat_anc,
            "feature_changed_files": feat_changed,
            "base_changed_files": base_changed,
            "base_overlapping_files": overlapping,
            "new_base_consumers": new_consumers,
        }

    # Check verified fixed findings against commits since verified_at_commit.
    per_finding = {}
    for finding in (state or {}).get("findings", ()):
        if finding.get("phase") == "design-review":
            continue
        if finding.get("disposition") != "fixed" or finding.get("verification_status") != "verified":
            continue
        verified_commit = finding.get("verified_at_commit")
        if not verified_commit:
            continue
        if verified_commit == current_feat_sha:
            per_finding[finding["id"]] = {
                "verified_is_ancestor": True,
                "changed_files_since_verified": [],
            }
        elif ref_exists(repo, verified_commit):
            anc = is_ancestor(repo, verified_commit, current_feat_sha)
            changed = changed_files(repo, verified_commit, current_feat_sha) if anc else list(feature_files)
            per_finding[finding["id"]] = {
                "verified_is_ancestor": anc,
                "changed_files_since_verified": changed,
            }
        else:
            per_finding[finding["id"]] = {
                "verified_is_ancestor": False,
                "changed_files_since_verified": list(feature_files),
            }

    return {
        "current_feature_sha": current_feat_sha,
        "current_feature_tree": current_feat_tree,
        "current_base_branch": base_branch,
        "current_base_sha": current_base_sha,
        "current_merge_base_sha": current_mb_sha,
        "base_is_ancestor": base_anc,
        "merge_clean": merge_clean,
        "merge_conflicts": merge_conflicts,
        "feature_files": feature_files,
        "per_evidence": per_evidence,
        "per_finding_verification": per_finding,
    }
