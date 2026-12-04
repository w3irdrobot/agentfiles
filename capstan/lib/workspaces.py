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


def plain_worktree(host, repo_key, wip, base, title):
    """A Paseo worktree on `wip`, branched from origin's `base`, in the host's checkout.

    Clones the repo under the host's `checkout_root` if it isn't there, and
    fetches first, since Paseo branches from whatever the checkout already has.
    """
    checkout_root = (host.tags or {}).get("checkout_root")
    if not checkout_root:
        raise fleet.FleetError(f"{host.label} has no checkout_root tag")
    checkout = f"{checkout_root}/{repo_key}"
    q = shlex.quote
    output = run_on(host, checkout_root, "\n".join([
        "set -e",
        f"if [ ! -d {q(checkout)}/.git ]; then",
        f"  gh repo clone {q('https://' + repo_key)} {q(checkout)}",
        "fi",
        refuse_existing_branch(checkout, wip),
        fetch_base_command(checkout, base),
    ]))
    commit = output.splitlines()[-1].strip()
    created = fleet.paseo("worktree", "--repo", checkout, "--branch", wip,
                          "--base", f"origin/{base}", "--title", title, *server_args(host))
    workspace = Workspace(created["workspaceId"], created["directory"], created["directory"])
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
    check_worktree(host, repo_dir, wip, output.splitlines()[-1].strip())
    created = fleet.paseo("directory", "--path", workspace_dir, "--title", title)
    return Workspace(created["workspaceId"], created["directory"], repo_dir)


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
