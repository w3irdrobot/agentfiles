"""Set up a ticket's workspace on a host (D-013).

A repo listed in `~/.config/capstan/workspaces.yaml` uses its own setup there;
any other repo gets a plain Paseo worktree. Commands on a host go through
`capstan-paseo run`, a Paseo terminal, since Paseo can't run a command on
another host directly.
"""

from dataclasses import dataclass
import posixpath
import re
import shlex

import fleet


MDE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_-]")


@dataclass
class Workspace:
    id: str
    directory: str  # the Paseo workspace's folder
    checkout: str  # the Git worktree the ticket's branch is checked out in
    start: str  # the commit the branch started at
    mde_name: str | None = None  # set when MDE made it, for `destroy`


def server_args(host):
    return [] if host.is_self else ["--server", host.server_id]


def run_on(host, cwd, script):
    """Run a bash script on `host` in `cwd`; its output, or FleetError if it fails."""
    result = fleet.paseo("run", "--cwd", cwd, "--script", script, *server_args(host))
    if result["exitCode"] != 0:
        raise fleet.FleetError(
            f"setup on {host.label} failed with exit {result['exitCode']}:\n{result['output']}")
    return result["output"]


def refuse_existing_branch(checkout, wip):
    """Script lines that stop when `wip` exists locally, as left by an older attempt.

    Paseo would branch from it under another name and MDE would check it out as
    is, so either way the worker could start from the wrong commit.
    """
    q = shlex.quote
    message = f"local branch {wip} already exists in {checkout}; refusing to reuse it"
    return "\n".join([
        f"if git -C {q(checkout)} show-ref --verify --quiet {q('refs/heads/' + wip)}; then",
        f"  printf '%s\\n' {q(message)} >&2; exit 1",
        "fi",
    ])


def fetch_base_command(checkout, base):
    """A command fetching origin's `base` by name and printing its commit.

    Fetching the branch by name works in a single-branch clone too, and the full
    remote ref can't be confused with a local branch or tag.
    """
    q = shlex.quote
    ref = f"refs/remotes/origin/{base}"
    # `&&`, not a new line: `set -e` doesn't apply inside `$(...)`, where MDE's
    # setup reads this, and a failed fetch mustn't fall back to a stale ref.
    return (f"git -C {q(checkout)} fetch --quiet origin {q(f'+refs/heads/{base}:{ref}')} && "
            f"git -C {q(checkout)} rev-parse --verify {q(ref + '^{commit}')}")


def check_worktree(host, checkout, wip, commit=None):
    """Fail unless the worktree at `checkout` is on `wip`, and at `commit` if given.

    Runs from the folder above, so the hidden workspace `run` makes and archives
    is never the worktree itself and can't trigger its teardown.
    """
    q = shlex.quote
    lines = ["set -e", f'test "$(git -C {q(checkout)} symbolic-ref --short HEAD)" = {q(wip)}']
    if commit:
        lines.append(f'test "$(git -C {q(checkout)} rev-parse HEAD)" = {q(commit)}')
    run_on(host, posixpath.dirname(checkout), "\n".join(lines))


def clone_lines(checkout, repo_key):
    q = shlex.quote
    return "\n".join([
        f"if [ ! -d {q(checkout)}/.git ]; then",
        f"  gh repo clone {q('https://' + repo_key)} {q(checkout)}",
        "fi",
    ])


def repo_checkout(host, repo_key):
    """The host's own clone of the repo: the adapter's, or one under `checkout_root`."""
    config = fleet.load_workspace_adapters().get(repo_key)
    if config:
        return config["checkout"]
    checkout_root = (host.tags or {}).get("checkout_root")
    if not checkout_root:
        raise fleet.FleetError(f"{host.label} has no checkout_root tag")
    return f"{checkout_root}/{repo_key}"


def can_push(host, repo_key):
    """Whether the host's Git credentials may push to the repo's origin.

    A host's token can be scoped to some owners only, as the Mac's is, so it's
    asked with a dry-run push of a ref nobody uses; nothing is created.
    """
    checkout = repo_checkout(host, repo_key)
    q = shlex.quote
    output = run_on(host, posixpath.dirname(checkout), "\n".join([
        "set -e",
        "" if repo_key in fleet.load_workspace_adapters() else clone_lines(checkout, repo_key),
        f"if GIT_TERMINAL_PROMPT=0 git -C {q(checkout)} push --dry-run --quiet origin "
        "HEAD:refs/heads/capstan-push-probe 2>/dev/null; then echo yes; else echo no; fi",
    ]))
    return output.splitlines()[-1].strip() == "yes"


def plain_worktree(host, repo_key, wip, base, title):
    """A Paseo worktree on `wip`, branched from origin's `base`, in the host's checkout.

    Clones the repo under the host's `checkout_root` if it isn't there, and
    fetches first, since Paseo branches from whatever the checkout already has.
    """
    checkout_root = (host.tags or {}).get("checkout_root")
    if not checkout_root:
        raise fleet.FleetError(f"{host.label} has no checkout_root tag")
    checkout = f"{checkout_root}/{repo_key}"
    output = run_on(host, checkout_root, "\n".join([
        "set -e",
        clone_lines(checkout, repo_key),
        refuse_existing_branch(checkout, wip),
        fetch_base_command(checkout, base),
    ]))
    commit = output.splitlines()[-1].strip()
    created = fleet.paseo("worktree", "--repo", checkout, "--branch", wip,
                          "--base", f"origin/{base}", "--title", title, *server_args(host))
    workspace = Workspace(created["workspaceId"], created["directory"], created["directory"],
                          commit)
    try:
        check_worktree(host, workspace.checkout, wip, commit)
    except fleet.FleetError:
        fleet.paseo("archive-workspace", "--workspace", workspace.id, *server_args(host))
        raise
    return workspace


def mde_name(feature, ticket_id, max_length):
    """The feature's first letters and the ticket ID, e.g. `capst003`.

    MDE allows only ASCII letters, digits, `-`, and `_`, and caps the length so
    Postgres socket paths fit macOS's limit. Two features with the same prefix
    collide; MDE's `create` then refuses rather than sharing a workspace.
    """
    prefix = MDE_NAME_CHARACTERS.sub("", feature)[:max(max_length - len(ticket_id), 1)]
    return f"{prefix}{ticket_id}"


def mde_workspace(host, config, wip, base, name, title):
    """A Maple MDE workspace whose repo worktree is on `wip`, branched from origin's `base`.

    MDE can't take a base branch, so the local branch is created before `add`;
    MDE checks out an existing local branch as is. An existing local `wip`
    branch is refused rather than reused, since it may be left from an older
    attempt. The workspace is created first, so a refused name leaves nothing.
    """
    if not host.is_self:
        raise fleet.FleetError("MDE workspaces are only set up on this node so far")
    command = " ".join(shlex.quote(part) for part in [
        config["command"], "--workspace-root", config["workspace_root"],
        "--repos-root", config["repos_root"], "--secrets-dir", config["secrets_dir"]])
    checkout, workspace_dir = config["checkout"], f"{config['workspace_root']}/{name}"
    repo_dir = f"{workspace_dir}/{config['workspace_path']}"
    q = shlex.quote
    output = run_on(host, config["workspace_root"], "\n".join([
        "set -e",
        refuse_existing_branch(checkout, wip),
        f"{command} create {q(name)}",
        f"commit=$({fetch_base_command(checkout, base)})",
        f'git -C {q(checkout)} branch --no-track {q(wip)} "$commit"',
        f"{command} add {q(name)} {q(config['registry_id'])} --branch {q(wip)}",
        'printf \'%s\\n\' "$commit"',
    ]))
    commit = output.splitlines()[-1].strip()
    check_worktree(host, repo_dir, wip, commit)
    created = fleet.paseo("directory", "--path", workspace_dir, "--title", title)
    return Workspace(created["workspaceId"], created["directory"], repo_dir, commit, name)


def needs_this_node(repo_key):
    """A repo with its own setup can only be set up here until other nodes have it."""
    return repo_key in fleet.load_workspace_adapters()


def set_up(host, repo_key, feature, ticket_id, base, title):
    """The workspace for a ticket's first dispatch, by the repo's adapter on this node."""
    wip = f"wip/{feature}/{ticket_id}"
    config = fleet.load_workspace_adapters().get(repo_key)
    if config is None:
        return plain_worktree(host, repo_key, wip, base, title)
    if config.get("adapter") != "mde":
        raise fleet.FleetError(f"unknown workspace adapter for {repo_key}: {config.get('adapter')}")
    name = mde_name(feature, ticket_id, config["name_length"])
    return mde_workspace(host, config, wip, base, name, title)


def worktree_state(host, checkout, wip, tip):
    """`clean` on `wip` at `tip`, or why not: `missing`, `dirty`, `local files`, or `moved`.

    Untracked files and submodules count as changes whatever the repo's own
    status settings say, and a failed `git status` stops the check. Ignored
    files are build output, except those the global gitignore names, such as
    `.env` files and keys, which are local config nobody should lose.
    """
    q = shlex.quote
    status = (f"git -C {q(checkout)} status --porcelain --untracked-files=all "
              "--ignore-submodules=none")
    excludes = " ".join(q(f"--exclude={pattern}") for pattern in fleet.local_file_patterns())
    local_files = f"git -C {q(checkout)} ls-files --others --ignored {excludes}"
    output = run_on(host, posixpath.dirname(checkout), "\n".join([
        "set -e",
        f"if [ ! -e {q(checkout)} ]; then echo missing; exit 0; fi",
        f"changes=$({status})",
        'if [ -n "$changes" ]; then echo dirty; exit 0; fi',
        f"kept=$({local_files})",
        'if [ -n "$kept" ]; then echo local files; exit 0; fi',
        f'branch=$(git -C {q(checkout)} symbolic-ref --quiet --short HEAD || true)',
        f'if [ "$branch" != {q(wip)} ] || '
        f'[ "$(git -C {q(checkout)} rev-parse HEAD)" != {q(tip)} ]; then echo moved; exit 0; fi',
        "echo clean",
    ]))
    return output.splitlines()[-1].strip()


def delete_branch_at(host, checkout, wip, tip):
    """Delete the local `wip` branch if it's at `tip` and no worktree has it out.

    Neither Paseo's archive nor MDE's `destroy` deletes a branch Capstan made.
    `update-ref` with the old commit deletes it only if it hasn't moved since.
    Returns None, or why the branch was kept.
    """
    q = shlex.quote
    ref = f"refs/heads/{wip}"
    output = run_on(host, checkout, "\n".join([
        f"if ! git -C {q(checkout)} show-ref --verify --quiet {q(ref)}; then echo gone",
        f"elif git -C {q(checkout)} worktree list --porcelain | grep -qxF {q('branch ' + ref)}; "
        "then echo checked-out",
        f"elif git -C {q(checkout)} update-ref -d {q(ref)} {q(tip)}; then echo deleted",
        "else echo moved",
        "fi",
    ]))
    result = output.splitlines()[-1].strip()
    if result in ("gone", "deleted"):
        return None
    return f"local branch {wip} in {checkout} on {host.label} is {result.replace('-', ' ')}"


def archive_workspace(host, workspace_id):
    """Archive a Paseo workspace; None, or the error Paseo reported."""
    result = fleet.paseo("archive-workspace", "--workspace", workspace_id, *server_args(host))
    if result.get("error"):
        return f"Paseo didn't archive workspace {workspace_id}: {result['error']}"
    return None


def tear_down(host, repo_key, placement, wip, tip):
    """Remove a merged ticket's workspace and branch; None, or why something was kept."""
    state = worktree_state(host, placement["checkout"], wip, tip)
    if state in ("dirty", "local files", "moved"):
        return f"{placement['checkout']} on {host.label} is {state}"

    if placement.get("mde_name"):
        config = fleet.load_workspace_adapters()[repo_key]
        workspace_dir = f"{config['workspace_root']}/{placement['mde_name']}"
        if workspace_dir != placement["directory"]:
            return (f"MDE config now resolves {placement['mde_name']} to {workspace_dir}, "
                    f"not the recorded {placement['directory']}")
        command = " ".join(shlex.quote(part) for part in [
            config["command"], "--workspace-root", config["workspace_root"],
            "--repos-root", config["repos_root"], "--secrets-dir", config["secrets_dir"]])
        if state == "clean":
            # `destroy` removes every repo in the workspace, and only this one
            # was checked, so a workspace a worker added repos to is kept.
            manifest = shlex.quote(f"{workspace_dir}/workspace.toml")
            repos = run_on(host, config["workspace_root"],
                           f"grep -c '^\\[repos\\.' {manifest} || true").splitlines()[-1]
            if repos.strip() != "1":
                return f"MDE workspace {placement['mde_name']} holds {repos.strip()} repos, not 1"
            run_on(host, config["workspace_root"],
                   f"{command} destroy {shlex.quote(placement['mde_name'])}")
        branch_checkout = config["checkout"]
    else:
        branch_checkout = f"{(host.tags or {})['checkout_root']}/{repo_key}"
    # A clean Paseo worktree is removed with its workspace; a dirty one is kept.
    problems = [archive_workspace(host, placement["workspace_id"]),
                delete_branch_at(host, branch_checkout, wip, tip)]
    return "; ".join(problem for problem in problems if problem) or None
