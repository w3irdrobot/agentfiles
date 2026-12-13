# shellcheck shell=bash
# Workstation Tailscale peer lookup and node address resolution for keel,
# sourced by keel/bin/keel and shared between keel ssh and keel configure.

# keel/bin/keel defines JQ, die, and fleet.
# shellcheck disable=SC2154

# Filled in by resolve_node_address: the IP to dial and whether it came from
# "tailscale" or "bootstrap" (public_ip from OpenTofu output).
# shellcheck disable=SC2034
resolved_node_address=""
# shellcheck disable=SC2034
resolved_node_mode=""

# Prints the Tailscale IP of the single online peer matching <node>
# (case-insensitive HostName, IPv4 preferred over IPv6).
# Returns:
#   0  unique online peer found (IP written to stdout)
#   1  tailscale unavailable, not Running, or no online peer matched
#   2  multiple online peers matched <node> (error written to stderr)
tailscale_peer_ip() {
	local target_node="$1"
	local status_json result status payload

	if ! command -v tailscale >/dev/null 2>&1; then
		return 1
	fi
	if ! status_json="$(tailscale status --json 2>/dev/null)"; then
		return 1
	fi

	# One matching peer prints "ok<TAB>IP"; several print
	# "multiple<TAB>count"; no usable peer prints nothing.
	# $node is a jq variable, bound with --arg.
	# shellcheck disable=SC2016
	if ! result="$(
		printf '%s\n' "$status_json" | "$JQ" -r --arg node "$target_node" '
			def is_ipv4:
				type == "string" and test("^[0-9]{1,3}(\\.[0-9]{1,3}){3}$");
			def select_ip:
				([.TailscaleIPs[]? | select(is_ipv4)][0])
				// ([.TailscaleIPs[]? | select(type == "string")][0])
				// "";
			def matches_node:
				type == "object"
				and .Online == true
				and (.HostName | type == "string")
				and ((.HostName | ascii_downcase) == ($node | ascii_downcase));

			if (type != "object") or (.BackendState != "Running") then
				empty
			else
				[
					(.Peer // {})
					| if type == "object" then to_entries[] | .value else empty end
					| select(matches_node)
					| select_ip
				]
				| if length == 0 then empty
				  elif length > 1 then "multiple\t\(length)"
				  elif .[0] == "" then empty
				  else "ok\t\(.[0])"
				  end
			end' 2>/dev/null
	)"; then
		return 1
	fi

	IFS=$'\t' read -r status payload <<<"$result"
	case "$status" in
	ok)
		printf '%s\n' "$payload"
		return 0
		;;
	multiple)
		printf 'keel: %s online Tailscale peers match %s; resolve the duplicate HostName before connecting\n' \
			"$payload" "$target_node" >&2
		return 2
		;;
	*)
		return 1
		;;
	esac
}

# Reads <node>'s public_ip from OpenTofu's nodes JSON output.
node_public_ip() {
	local nodes_json="$1" target_node="$2"
	# $node is a jq variable, bound with --arg.
	# shellcheck disable=SC2016
	"$JQ" -r --arg node "$target_node" '.[$node].public_ip // empty' <<<"$nodes_json"
}

# Resolves how to reach <node> and stores the result in resolved_node_address
# and resolved_node_mode ("tailscale" or "bootstrap").
# When <force_bootstrap> is true, skips Tailscale lookup and requires public_ip.
# Otherwise prefers an online Tailscale peer and falls back to public_ip with a
# short stderr note.
resolve_node_address() {
	local nodes_json="$1" target_node="$2" force_bootstrap="${3:-false}"
	local tailscale_ip="" lookup_status=0 public_ip="" location=""
	local address="" mode=""

	if [[ -n "${fleet:-}" ]]; then
		location=" in $fleet"
	fi

	if [[ "$force_bootstrap" != true ]]; then
		tailscale_ip="$(tailscale_peer_ip "$target_node")" || lookup_status=$?
		if ((lookup_status == 0)); then
			address="$tailscale_ip"
			mode="tailscale"
		elif ((lookup_status != 1)); then
			exit 1
		fi
	fi

	if [[ -z "$address" ]]; then
		public_ip="$(node_public_ip "$nodes_json" "$target_node")"
		if [[ -z "$public_ip" ]]; then
			if [[ "$force_bootstrap" == true ]]; then
				die "node ${target_node}${location} has no public_ip"
			fi
			die "node ${target_node}${location} has no public_ip and no online Tailscale peer"
		fi
		if [[ "$force_bootstrap" != true ]]; then
			printf 'keel: %s is not online on Tailscale; falling back to public_ip (%s)\n' \
				"$target_node" "$public_ip" >&2
		fi
		address="$public_ip"
		mode="bootstrap"
	fi

	# Read by callers (keel ssh, keel configure) after resolve_node_address returns.
	# shellcheck disable=SC2034
	resolved_node_address="$address"
	# shellcheck disable=SC2034
	resolved_node_mode="$mode"
}
