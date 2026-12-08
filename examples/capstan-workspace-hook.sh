#!/usr/bin/env bash
# Example Capstan workspace hook. Copy it onto the node, replace the example
# paths and the project's own set-up step, and list it for the repo in
# ~/.config/capstan/workspaces.yaml:
#
#   example.com/example-org/example-repo:
#     clone: /srv/work/repos/example.com/example-org/example-repo
#     set_up: ~/.config/capstan/hooks/example-repo set-up
#     tear_down: ~/.config/capstan/hooks/example-repo tear-down
#
# A workspace here is a folder holding the repo's worktree beside the logs the
# project keeps outside its source. capstan/README.md has the contract both
# commands follow.
set -euo pipefail

if [[ "${DEBUG:-0}" == "1" ]]; then
	set -x
fi

# The node's clone that the worktrees belong to, and the folder workspaces go in.
CLONE="${EXAMPLE_CLONE:-/srv/work/repos/example.com/example-org/example-repo}"
WORKSPACES="${EXAMPLE_WORKSPACES:-/srv/work/workspaces}"

declare -A JOB=()

fail() {
	printf 'workspace hook: %s\n' "$*" >&2
	exit 1
}

# Capstan passes the job as `--name value` pairs and may add pairs later, so
# all of them are read and the ones this hook has no use for are ignored.
read_job() {
	while (($# >= 2)); do
		[[ "$1" == --* ]] || fail "expected a --name, got $1"
		JOB["${1#--}"]="$2"
		shift 2
	done
	(($# == 0)) || fail "$1 has no value"
}

require() {
	local name
	for name in "$@"; do
		[[ -n "${JOB[$name]:-}" ]] || fail "missing --$name"
	done
}

set_up() {
	require feature ticket branch base commit
	local branch="${JOB[branch]}" base="${JOB[base]}"
	local workspace="$WORKSPACES/${JOB[feature]}-${JOB[ticket]}"
	local checkout="$workspace/repo"

	[[ ! -e "$workspace" ]] || fail "$workspace already exists"
	if git -C "$CLONE" show-ref --verify --quiet "refs/heads/$branch"; then
		fail "local branch $branch already exists in $CLONE; refusing to reuse it"
	fi

	# Capstan reads stdout as the reply, so everything else goes to stderr.
	{
		git -C "$CLONE" fetch --quiet origin "+refs/heads/$base:refs/remotes/origin/$base"
		mkdir -p "$workspace/logs"
		git -C "$CLONE" worktree add --quiet --no-track -b "$branch" "$checkout" "${JOB[commit]}"
		# The project's own set-up goes here. This one writes the settings the
		# project reads from its checkout; `.env` is ignored, so it stays clean.
		printf 'LOG_DIR=%s\n' "$workspace/logs" >"$checkout/.env"
	} >&2

	# Feature names and ticket IDs are letters, digits, `-`, and `_`, so these
	# paths need no JSON escaping as long as WORKSPACES doesn't.
	printf '{"directory": "%s", "checkout": "%s"}\n' "$workspace" "$checkout"
}

tear_down() {
	require branch commit directory checkout
	local workspace="${JOB[directory]}" checkout="${JOB[checkout]}"
	local ref="refs/heads/${JOB[branch]}"

	[[ "$(dirname "$workspace")" == "$WORKSPACES" ]] || fail "$workspace isn't in $WORKSPACES"

	# Each step is skipped when an earlier run already did it.
	if [[ -e "$checkout" ]]; then
		# Without --force, Git refuses a worktree with changes in it.
		git -C "$CLONE" worktree remove "$checkout" >&2
	fi
	if git -C "$CLONE" show-ref --verify --quiet "$ref"; then
		# Deletes the branch only while it's still at the commit Capstan checked.
		git -C "$CLONE" update-ref -d "$ref" "${JOB[commit]}" >&2
	fi
	if [[ -d "$workspace" ]]; then
		rm -r -- "$workspace/logs"
		# Fails, and so keeps the folder, when something set-up didn't make is in it.
		rmdir -- "$workspace"
	fi
}

main() {
	local action="${1:-}"
	if (($# > 0)); then
		shift
	fi
	read_job "$@"

	case "$action" in
	set-up) set_up ;;
	tear-down) tear_down ;;
	*) fail "usage: $0 set-up|tear-down --name value ..." ;;
	esac
}

main "$@"
