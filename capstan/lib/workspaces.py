"""Set up a ticket's workspace on a host (D-031).

A repo gets a plain Paseo worktree in the host's clone under its
`checkout_root` tag, unless this node's `~/.config/capstan/workspaces.yaml`
gives the repo a workspace hook: a set-up and a tear-down command that make
and remove its workspaces here. Capstan passes a hook the job and checks what
comes back; what the commands do is the node's business.

Commands on a host go through `capstan-paseo run`, a Paseo terminal, since
Paseo can't run a command on another host directly. Hooks run only on this
node, so they're started directly.
"""

from dataclasses import dataclass
import json
import os
import posixpath
import re
import shlex
import subprocess

import fleet
import gitops


@dataclass
class Workspace:
    id: str
    directory: str  # the Paseo workspace's folder
    checkout: str  # the Git worktree the ticket's branch is checked out in
    start: str  # the commit the branch started at
    # For a hook's workspace, the local files its set-up left in the checkout.
    hook_files: list | None = None


def server_args(host):
    return [] if host.is_self else ["--server", host.server_id]


def run_on(host, cwd, script, timeout=None):
    """Run a bash script on `host` in `cwd`; its output, or FleetError if it fails.

    `timeout` bounds the Paseo call when given, so a caller's overall deadline
    also bounds an attempt that would otherwise wait for the default.
    """
    options = {} if timeout is None else {"timeout": timeout}
    result = fleet.paseo("run", "--cwd", cwd, "--script", script,
                         *server_args(host), **options)
    if result["exitCode"] != 0:
        raise fleet.FleetError(
            f"setup on {host.label} failed with exit {result['exitCode']}:\n{result['output']}")
    return result["output"]


def refuse_existing_branch(checkout, wip):
    """Script lines that stop when `wip` exists locally, as left by an older attempt.

    Paseo would branch from it under another name, so the worker could start
    from the wrong commit.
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
    # `&&`, not a new line: a failed fetch mustn't fall back to a stale ref,
    # even where a caller reads this inside `$(...)` and `set -e` doesn't apply.
    return (f"git -C {q(checkout)} fetch --quiet origin {q(f'+refs/heads/{base}:{ref}')} && "
            f"git -C {q(checkout)} rev-parse --verify {q(ref + '^{commit}')}")


def check_worktree(host, directory, checkout, wip, commit=None):
    """Fail unless the worktree at `checkout` is on `wip`, and at `commit` if given.

    Runs from the folder above the workspace's `directory`, so the hidden
    workspace `run` makes and archives is never the worker's own and can't
    trigger its teardown.
    """
    q = shlex.quote
    lines = ["set -e", f'test "$(git -C {q(checkout)} symbolic-ref --short HEAD)" = {q(wip)}']
    if commit:
        lines.append(f'test "$(git -C {q(checkout)} rev-parse HEAD)" = {q(commit)}')
    run_on(host, posixpath.dirname(directory), "\n".join(lines))


def clone_lines(checkout, repo_key):
    q = shlex.quote
    return "\n".join([
        f"if [ ! -d {q(checkout)}/.git ]; then",
        f"  gh repo clone {q('https://' + repo_key)} {q(checkout)}",
        "fi",
    ])


def checkout_root(host):
    root = (host.tags or {}).get("checkout_root")
    if not root:
        raise fleet.FleetError(f"{host.label} has no checkout_root tag")
    return root


def repo_checkout(host, repo_key):
    """The host's own clone of the repo, under its `checkout_root` tag."""
    return f"{checkout_root(host)}/{repo_key}"


@dataclass
class Hook:
    clone: str  # this node's clone of the repo that the hook's checkouts push from
    set_up: list  # the command that makes a workspace, as arguments
    tear_down: list  # the command that removes one


def hook_from_config(hooks, repo_key):
    """The hook `hooks` gives a repo, or None when it lists none.

    A command is written as a command line and split the way a shell would,
    but run without one.
    """
    entry = hooks.get(repo_key)
    if entry is None:
        return None

    def setting(name):
        value = entry.get(name) if isinstance(entry, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise fleet.FleetError(f"{fleet.WORKSPACE_HOOKS_PATH} needs {name} for {repo_key}")
        return value

    def command(name):
        program, *arguments = shlex.split(setting(name))
        return [os.path.expanduser(program), *arguments]

    return Hook(os.path.expanduser(setting("clone")), command("set_up"), command("tear_down"))


def node_hook(repo_key):
    """The hook this node's config gives the repo, or None."""
    return hook_from_config(fleet.load_workspace_hooks(), repo_key)


def hook_on(host, repo_key):
    """The repo's hook when `host` is this node, the only place hooks run so far."""
    return node_hook(repo_key) if host.is_self else None


def can_push(host, repo_key):
    """Whether the host's Git credentials may push to the repo's origin.

    A host's token can be scoped to some owners only, as the Mac's is, so it's
    asked with a dry-run push of a ref nobody uses; nothing is created. It's
    asked in the clone a worker's checkout will come from: the hook's, or the
    one under `checkout_root`, cloned first if it isn't there.
    """
    q = shlex.quote
    hook = hook_on(host, repo_key)
    if hook:
        checkout, cwd = hook.clone, posixpath.dirname(hook.clone)
        # A wrong path in the config should say so, not read as "can't push".
        prepare = f"git -C {q(checkout)} rev-parse --git-dir >/dev/null"
    else:
        checkout, cwd = repo_checkout(host, repo_key), checkout_root(host)
        prepare = clone_lines(checkout, repo_key)
    output = run_on(host, cwd, "\n".join([
        "set -e",
        prepare,
        f"if GIT_TERMINAL_PROMPT=0 git -C {q(checkout)} push --dry-run --quiet origin "
        "HEAD:refs/heads/capstan-push-probe 2>/dev/null; then echo yes; else echo no; fi",
    ]))
    return output.splitlines()[-1].strip() == "yes"


def plain_worktree(host, repo_key, wip, base, title):
    """A Paseo worktree on `wip`, branched from origin's `base`, in the host's checkout.

    Clones the repo under the host's `checkout_root` if it isn't there, and
    fetches first, since Paseo branches from whatever the checkout already has.
    """
    checkout = repo_checkout(host, repo_key)
    output = run_on(host, checkout_root(host), "\n".join([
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
        check_worktree(host, workspace.directory, workspace.checkout, wip, commit)
    except fleet.FleetError:
        fleet.paseo("archive-workspace", "--workspace", workspace.id, *server_args(host))
        raise
    return workspace


# Long enough for a hook that builds an environment; short enough that a stuck
# one can't hold the dispatch lock for good.
HOOK_TIMEOUT_SECONDS = 15 * 60


def run_hook(command, job):
    """Run a hook command on this node with `job` as `--name value` flags; its stdout."""
    flags = [part for name, value in job.items() for part in (f"--{name}", value)]
    try:
        result = subprocess.run([*command, *flags], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=HOOK_TIMEOUT_SECONDS)
    except OSError as error:
        raise fleet.FleetError(f"couldn't run {command[0]}: {error}") from None
    except subprocess.TimeoutExpired:
        raise fleet.FleetError(f"{command[0]} gave no answer in "
                               f"{HOOK_TIMEOUT_SECONDS // 60} minutes") from None
    if result.returncode != 0:
        said = result.stderr.strip() or result.stdout.strip()
        raise fleet.FleetError(f"{command[0]} failed with exit {result.returncode}:\n{said}")
    return result.stdout


def hook_reply(command, stdout):
    """The workspace `directory` and Git `checkout` a set-up command reported.

    Both must be absolute, with the checkout in the directory, since the worker
    starts in one and works in the other.
    """
    try:
        reply = json.loads(stdout)
    except ValueError:
        reply = None
    paths = (reply.get("directory"), reply.get("checkout")) if isinstance(reply, dict) else ()
    are_absolute = all(isinstance(path, str) and posixpath.isabs(path) for path in paths)
    if not paths or not are_absolute:
        raise fleet.FleetError(
            f"{command[0]} must print one JSON object with absolute `directory` and "
            f"`checkout` paths, not:\n{stdout.strip()}")
    directory, checkout = (posixpath.normpath(path) for path in paths)
    if posixpath.commonpath([directory, checkout]) != directory:
        raise fleet.FleetError(f"{command[0]} reported the checkout {checkout} outside "
                               f"its workspace {directory}")
    return directory, checkout


def list_local_files():
    """Git arguments listing a checkout's ignored files that the global gitignore
    names: `.env` files, keys, and other local config."""
    excludes = [f"--exclude={pattern}" for pattern in fleet.local_file_patterns()]
    return ["ls-files", "--others", "--ignored", *excludes]


# A file under one of these directories is regenerated build output, not local
# config nobody should lose: builds copy public certificates into `target/`
# and `node_modules/`, and a bundled runtime carries its own trust roots
# (D-002, amending D-026). Another name joins this list when a real run shows
# it's needed.
BUILD_DIRECTORIES = ("target", "node_modules")


def build_file_pattern():
    """An extended regex matching a path with a directory component in
    BUILD_DIRECTORIES: the one rule the set-up snapshot here and the teardown
    check's shell script both filter with."""
    names = "|".join(BUILD_DIRECTORIES)
    return f"(^|/)({names})/"


def local_files_in(checkout):
    """The local files in `checkout`: what the global gitignore names, minus
    the ones under a build directory (D-002), which are regenerated output."""
    build_file = re.compile(build_file_pattern())
    listed = gitops.output(checkout, *list_local_files()).splitlines()
    return [path for path in listed if not build_file.search(path)]


def hook_workspace(host, hook, job):
    """The workspace a repo's set-up command made on this node for `job`.

    Capstan picks the commit and checks the result; a workspace that fails the
    check is kept for a person to look at, since nothing here knows what's in it.
    """
    command = hook.set_up
    directory, checkout = hook_reply(command, run_hook(command, job))
    try:
        check_worktree(host, directory, checkout, job["branch"], job["commit"])
    except fleet.FleetError:
        raise fleet.FleetError(
            f"couldn't confirm {command[0]} left {checkout} on {job['branch']} at "
            f"{job['commit']}; {directory} was kept") from None
    # Whatever local files are here now are the hook's own, so cleanup can tell
    # them from ones a worker adds later.
    hook_files = local_files_in(checkout)
    created = fleet.paseo("directory", "--path", directory, "--title", job["title"])
    # The hook's own spelling of the folder, since tear-down hands it back.
    return Workspace(created["workspaceId"], directory, checkout, job["commit"],
                     hook_files)


def set_up(host, repo, repo_key, feature, ticket_id, base, title):
    """The workspace for a ticket's first dispatch: the repo's hook's, or a plain worktree.

    `repo` is this node's checkout, used to ask origin where `base` is.
    """
    wip = f"wip/{feature}/{ticket_id}"
    hook = hook_on(host, repo_key)
    if hook is None:
        return plain_worktree(host, repo_key, wip, base, title)
    commit = gitops.origin_tip(repo, base)
    if commit is None:
        raise fleet.FleetError(f"origin has no {base} to start {wip} from")
    job = {"repo": repo_key, "feature": feature, "ticket": ticket_id, "branch": wip,
           "base": base, "commit": commit, "title": title}
    return hook_workspace(host, hook, job)


def drop_matching_paths(grep_options):
    """A shell assignment dropping the paths in `$kept` that match `grep_options`.

    grep exits 1 when it drops every line, which is the clean case.
    """
    return f'kept=$(printf \'%s\\n\' "$kept" | grep -v {grep_options} || true)'


def worktree_state(host, directory, checkout, wip, tip, hook_files=()):
    """`clean` on `wip` at `tip`, or why not: `missing`, `dirty`, `local files`, or `moved`.

    Untracked files and submodules count as changes whatever the repo's own
    status settings say, and a failed `git status` stops the check. Ignored
    files are build output, except those the global gitignore names, such as
    `.env` files and keys, which are local config nobody should lose. Ones
    under a build directory are regenerated output all the same (D-002), and
    the `hook_files` a workspace hook put there itself don't count.
    """
    q = shlex.quote
    status = (f"git -C {q(checkout)} status --porcelain --untracked-files=all "
              "--ignore-submodules=none")
    list_local_files_command = shlex.join(["git", "-C", checkout, *list_local_files()])
    # Files under a build directory are regenerated output, not local files.
    drop_build_output = drop_matching_paths(f"-E {q(build_file_pattern())}")
    drop_hook_files = []
    if hook_files:
        own = " ".join(f"-e {q(path)}" for path in hook_files)
        drop_hook_files = [drop_matching_paths(f"-xF {own}")]
    output = run_on(host, posixpath.dirname(directory), "\n".join([
        "set -e",
        f"if [ ! -e {q(checkout)} ]; then echo missing; exit 0; fi",
        f"changes=$({status})",
        'if [ -n "$changes" ]; then echo dirty; exit 0; fi',
        f"kept=$({list_local_files_command})",
        drop_build_output,
        *drop_hook_files,
        'if [ -n "$kept" ]; then echo local files; exit 0; fi',
        f'branch=$(git -C {q(checkout)} symbolic-ref --quiet --short HEAD || true)',
        f'if [ "$branch" != {q(wip)} ] || '
        f'[ "$(git -C {q(checkout)} rev-parse HEAD)" != {q(tip)} ]; then echo moved; exit 0; fi',
        "echo clean",
    ]))
    return output.splitlines()[-1].strip()


def delete_branch_at(host, checkout, wip, tip):
    """Delete the local `wip` branch if it's at `tip` and no worktree has it out.

    Paseo's archive doesn't delete a branch Capstan made.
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


def hook_tear_down(host, repo_key, job, workspace_id):
    """Hand a clean workspace back to the hook that made it; None, or why it was kept.

    The tear-down command removes the folder, the checkout, and the local
    branch; only the folder is checked here, since it's all Capstan knows of.
    """
    hook = hook_on(host, repo_key)
    if hook is None:
        return (f"a workspace hook made {job['directory']}, and "
                f"{fleet.WORKSPACE_HOOKS_PATH} has none for {repo_key} now")
    try:
        run_hook(hook.tear_down, job)
    except fleet.FleetError as error:
        return str(error)
    if os.path.lexists(job["directory"]):
        return f"{job['directory']} is still there after {hook.tear_down[0]}"
    return archive_workspace(host, workspace_id)


def tear_down(host, repo_key, feature, ticket_id, placement, tip):
    """Remove a merged ticket's workspace and branch; None, or why something was kept."""
    wip = f"wip/{feature}/{ticket_id}"
    directory, checkout = placement["directory"], placement["checkout"]
    hook_files = placement.get("hook_files")
    state = worktree_state(host, directory, checkout, wip, tip, hook_files or ())
    if state in ("dirty", "local files", "moved"):
        return f"{checkout} on {host.label} is {state}"
    if hook_files is not None:
        job = {"repo": repo_key, "feature": feature, "ticket": ticket_id, "branch": wip,
               "commit": tip, "directory": directory, "checkout": checkout}
        return hook_tear_down(host, repo_key, job, placement["workspace_id"])
    # A clean Paseo worktree is removed with its workspace; a dirty one is kept.
    problems = [archive_workspace(host, placement["workspace_id"]),
                delete_branch_at(host, repo_checkout(host, repo_key), wip, tip)]
    return "; ".join(problem for problem in problems if problem) or None
