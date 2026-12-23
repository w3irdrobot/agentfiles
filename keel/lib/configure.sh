# shellcheck shell=bash
# `keel configure`: build a temporary Ansible inventory from OpenTofu's nodes
# output, run the pinned playbook, join Tailscale interactively and verify
# root SSH over the tailnet, then run the paseo and hindsight roles on newly
# joined nodes.

# keel/bin/keel defines TOFU, JQ, ANSIBLE_PLAYBOOK, PYTHON, fleet, node,
# use_bootstrap, configure_upgrade_maple, die, resolve_fleet_name,
# load_fleet_secrets, fleet_secret_value, clear_fleet_secrets,
# hide_secrets_from_xtrace, resolve_node_address, ssh_key_options,
# fleet_public_keys, ensure_fleet_config, and agentfiles_root.
# shellcheck disable=SC2154

# Filled in by configure_fleet. The inventory holds no secrets, but it is
# still private and short-lived.
configure_inventory_dir=""
configure_target_nodes=()
configure_target_addresses=()
configure_target_modes=()
configure_root_keys=""
configure_agent_keys=""
configure_kache_bucket=""
configure_kache_region=""
configure_root_ssh_options=()
# The fleet's Hindsight primary, and whether it joins the inventory only so
# the client play can read its Tailscale IPv4 and API token (D-116).
configure_primary_node=""
configure_primary_address=""
configure_include_primary=false
# Only ever set in ansible-playbook's environment (D-116).
configure_hindsight_llm_api_key=""
configure_join_timeout_seconds=30
configure_join_interval_seconds=2

remove_configure_inventory() {
	if [[ -n "${configure_inventory_dir:-}" ]]; then
		rm -rf -- "$configure_inventory_dir"
	fi
}

# POSIX single-quote a value for ansible_ssh_common_args, which Ansible splits
# with shell rules. Single quotes protect spaces and every other character;
# an embedded quote becomes '\''.
posix_shell_quote() {
	local value="$1"
	value=${value//\'/\'\\\'\'}
	printf "'%s'" "$value"
}

configure_node_field() {
	local nodes_json="$1" node_name="$2" field="$3"
	# $node and $field are jq variables, bound with --arg.
	# shellcheck disable=SC2016
	"$JQ" -r --arg node "$node_name" --arg field "$field" \
		'.[$node][$field] // empty' <<<"$nodes_json"
}

# Prints the value for ansible_ssh_common_args: accept a new host key on first
# contact, then use only the fleet's root keys. keel ssh already picks the
# sorted keys/root/*.pub files, so reuse it and quote each path for Ansible's
# shell-style argument splitting.
configure_ansible_ssh_common_args() {
	local common="-o StrictHostKeyChecking=accept-new"
	local argument quote_next=false
	while IFS= read -r -d '' argument; do
		if [[ "$quote_next" == true ]]; then
			common+=" $(posix_shell_quote "$argument")"
			quote_next=false
		elif [[ "$argument" == "-i" ]]; then
			common+=" -i"
			quote_next=true
		else
			common+=" $argument"
		fi
	done < <(ssh_key_options root)
	printf '%s' "$common"
}

# The nodes JSON is non-secret and the caller has already unset TF_ENCRYPTION
# and BWS_ACCESS_TOKEN, so the helper cannot pass them to Python or Ansible.
configure_fleet_hostvars() {
	local nodes_json="$1" fleet_name="$2"
	"$PYTHON" "$(agentfiles_root)/keel/lib/fleet_config.py" \
		--fleet "$fleet" --fleet-name "$fleet_name" <<<"$nodes_json"
}

# The fleet's login keys, read and validated once per run: the inventory
# ships them to the base role, and a fleet without a valid key in both
# folders never reaches ansible-playbook (D-066). fleet_public_keys has
# already printed the error, so only the exit status is left to handle.
configure_load_login_keys() {
	if ! configure_root_keys="$(fleet_public_keys root)"; then
		exit 1
	fi
	if ! configure_agent_keys="$(fleet_public_keys agent)"; then
		exit 1
	fi
}

# A newline-joined key list as a JSON array of key lines.
configure_keys_json() {
	local keys="$1"
	printf '%s\n' "$keys" | "$JQ" -Rsc 'split("\n") | map(select(length > 0))'
}

configure_inventory_host() {
	local nodes_json="$1" node_name="$2" address="$3" fleet_name="$4" common_args="$5"
	local hostvars_json="$6" agentfiles_checkout="$7" root_keys="$8" agent_keys="$9"
	local kache_bucket="${10}" kache_region="${11}"

	# $nodes, $node, $address, $fleet, $common, $hostvars, $agentfiles_checkout,
	# $root_keys, $agent_keys, $kache_bucket, and $kache_region are jq variables.
	# shellcheck disable=SC2016
	"$JQ" -nc \
		--argjson nodes "$nodes_json" \
		--arg node "$node_name" \
		--arg address "$address" \
		--arg fleet "$fleet_name" \
		--arg common "$common_args" \
		--argjson hostvars "$hostvars_json" \
		--arg agentfiles_checkout "$agentfiles_checkout" \
		--argjson root_keys "$root_keys" \
		--argjson agent_keys "$agent_keys" \
		--arg kache_bucket "$kache_bucket" \
		--arg kache_region "$kache_region" '
		$nodes[$node] as $target
		| ($hostvars[$node] // {}) as $fleet_hostvars
		| {
			($node): ({
				ansible_host: $address,
				ansible_user: $target.admin_user,
				ansible_ssh_common_args: $common,
				keel_node_name: $node,
				keel_fleet_name: $fleet,
				keel_exec_user: ($target.exec_user // ""),
				keel_data_device_name: ($target.data_device_name // ""),
				keel_data_volume_id: ($target.data_volume_id // ""),
				keel_agentfiles_root: $agentfiles_checkout,
				keel_root_ssh_public_keys: $root_keys,
				keel_agent_ssh_public_keys: $agent_keys,
				keel_kache_bucket: $kache_bucket,
				keel_kache_region: $kache_region
			} + $fleet_hostvars)
		}'
}

configure_extract_nodes() {
	local outputs_json="$1" nodes_json
	if ! nodes_json="$("$JQ" -ce '
		if type == "object" and (.nodes | type) == "object" and (.nodes.value | type) == "object" then
			.nodes.value
		else
			error("missing nodes")
		end
	' <<<"$outputs_json" 2>/dev/null)"; then
		die "couldn't read the nodes output from $fleet"
	fi
	printf '%s' "$nodes_json"
}

configure_read_kache_bucket() {
	local outputs_json="$1" bucket_json
	configure_kache_bucket=""
	configure_kache_region=""

	if ! bucket_json="$("$JQ" -c '
		if has("kache_bucket") then
			if (.kache_bucket | type) == "object" and (.kache_bucket | has("value")) then
				.kache_bucket.value
			else
				error("malformed kache_bucket")
			end
		else
			null
		end
	' <<<"$outputs_json" 2>/dev/null)"; then
		die "kache_bucket output from $fleet must be null or an object with non-empty string name and region"
	fi

	if [[ "$bucket_json" == "null" ]]; then
		return
	fi

	if ! "$JQ" -e '
		type == "object"
		and (.name | type == "string" and length > 0)
		and (.region | type == "string" and length > 0)
	' <<<"$bucket_json" >/dev/null 2>&1; then
		die "kache_bucket output from $fleet must be null or an object with non-empty string name and region"
	fi

	configure_kache_bucket="$("$JQ" -r '.name' <<<"$bucket_json")"
	configure_kache_region="$("$JQ" -r '.region' <<<"$bucket_json")"
}

configure_validate_nodes() {
	local nodes_json="$1" node_count
	if ! node_count="$("$JQ" -r \
		'if type == "object" then length else -1 end' \
		<<<"$nodes_json" 2>/dev/null)"; then
		die "couldn't read the nodes output from $fleet"
	fi
	if ((node_count <= 0)); then
		die "no nodes in the tofu output from $fleet"
	fi
}

# The optional [node] argument narrows the target list; without one, every
# node is configured in jq's sorted key order.
configure_select_targets() {
	local nodes_json="$1" has_node target
	configure_target_nodes=()

	if [[ -n "$node" ]]; then
		# $node is a jq variable, bound with --arg.
		# shellcheck disable=SC2016
		has_node="$("$JQ" -r --arg node "$node" 'has($node)' <<<"$nodes_json")"
		if [[ "$has_node" != true ]]; then
			die "no node named $node in $fleet"
		fi
		configure_target_nodes=("$node")
		return
	fi

	while IFS= read -r target; do
		if [[ -n "$target" ]]; then
			configure_target_nodes+=("$target")
		fi
	done < <("$JQ" -r 'keys[]' <<<"$nodes_json")
}

configure_validate_targets() {
	local nodes_json="$1" target admin_user
	for target in "${configure_target_nodes[@]}"; do
		admin_user="$(configure_node_field "$nodes_json" "$target" admin_user)"
		if [[ -z "$admin_user" ]]; then
			die "node $target in $fleet has no admin_user"
		fi
	done
}

configure_resolve_targets() {
	local nodes_json="$1" target
	configure_target_addresses=()
	configure_target_modes=()
	for target in "${configure_target_nodes[@]}"; do
		resolve_node_address "$nodes_json" "$target" "$use_bootstrap"
		configure_target_addresses+=("$resolved_node_address")
		configure_target_modes+=("$resolved_node_mode")
	done
}

configure_build_inventory() {
	local nodes_json="$1" fleet_name="$2" kache_bucket="$3" kache_region="$4"
	local fleet_hostvars="$5"
	local common_args host_json hosts_json targets_json checkout
	local root_keys_json agent_keys_json
	local -a host_nodes=("${configure_target_nodes[@]}")
	local -a host_addresses=("${configure_target_addresses[@]}")
	local -a host_entries=()
	local index

	if [[ "$configure_include_primary" == true ]]; then
		host_nodes+=("$configure_primary_node")
		host_addresses+=("$configure_primary_address")
	fi
	checkout="$(agentfiles_root)"
	common_args="$(configure_ansible_ssh_common_args)"
	root_keys_json="$(configure_keys_json "$configure_root_keys")"
	agent_keys_json="$(configure_keys_json "$configure_agent_keys")"
	for ((index = 0; index < ${#host_nodes[@]}; index++)); do
		host_json="$(configure_inventory_host \
			"$nodes_json" \
			"${host_nodes[$index]}" \
			"${host_addresses[$index]}" \
			"$fleet_name" \
			"$common_args" \
			"$fleet_hostvars" \
			"$checkout" \
			"$root_keys_json" \
			"$agent_keys_json" \
			"$kache_bucket" \
			"$kache_region")"
		host_entries+=("$host_json")
	done

	hosts_json="$(printf '%s\n' "${host_entries[@]}" | "$JQ" -s 'add')"
	# The plays run on keel_targets, so a primary added for lookups is never
	# configured itself.
	targets_json="$(printf '%s\n' "${configure_target_nodes[@]}" |
		"$JQ" -Rn '[inputs | {(.): {}}] | add')"
	# $hosts and $targets are jq variables, bound with --argjson.
	# shellcheck disable=SC2016
	"$JQ" -n --argjson hosts "$hosts_json" --argjson targets "$targets_json" \
		'{all: {hosts: $hosts, children: {keel_targets: {hosts: $targets}}}}'
}

configure_hostvar_is_true() {
	local hostvars_json="$1" node_name="$2" key="$3" enabled
	# $node and $key are jq variables, bound with --arg.
	# shellcheck disable=SC2016
	enabled="$("$JQ" -r --arg node "$node_name" --arg key "$key" \
		'.[$node][$key] == true' <<<"$hostvars_json")"
	[[ "$enabled" == true ]]
}

configure_is_target() {
	local node_name="$1" target
	for target in "${configure_target_nodes[@]}"; do
		if [[ "$target" == "$node_name" ]]; then
			return 0
		fi
	done
	return 1
}

# Works out whether the Hindsight primary joins the inventory for lookups and
# whether this run needs hindsight_llm_api_key: only when it configures a
# Hindsight primary for real. Parse- and list-only runs skip it.
configure_plan_hindsight() {
	local nodes_json="$1" hostvars_json="$2"
	shift 2
	local target any_hindsight=false
	configure_include_primary=false

	# $node is a jq variable, bound with --arg.
	# shellcheck disable=SC2016
	configure_primary_node="$("$JQ" -r --arg node "${configure_target_nodes[0]}" \
		'.[$node].keel_primary_node // empty' <<<"$hostvars_json")"
	for target in "${configure_target_nodes[@]}"; do
		if configure_hostvar_is_true "$hostvars_json" "$target" keel_enable_hindsight; then
			any_hindsight=true
		fi
	done
	if [[ "$any_hindsight" != true || -z "$configure_primary_node" ]]; then
		return
	fi

	if ! configure_is_target "$configure_primary_node"; then
		resolve_node_address "$nodes_json" "$configure_primary_node" "$use_bootstrap"
		configure_primary_address="$resolved_node_address"
		configure_include_primary=true
		return
	fi
	if ! configure_is_parse_only "$@"; then
		configure_hindsight_llm_api_key="$(fleet_secret_value hindsight_llm_api_key)"
	fi
}

configure_run_playbook() {
	local inventory_file="$1"
	shift
	local checkout
	checkout="$(agentfiles_root)"
	local -a args=(-i "$inventory_file" "$checkout/keel/ansible/site.yaml")
	# The upgrade extra var is not a secret (D-081); it only tells the maple
	# role to pass --upgrade to the install helper.
	if [[ "$configure_upgrade_maple" == true ]]; then
		args+=(-e keel_maple_upgrade=true)
	fi
	# The LLM key goes only into ansible-playbook's environment, never its
	# arguments or the inventory; xtrace has been off since the Bitwarden read.
	if [[ -n "$configure_hindsight_llm_api_key" ]]; then
		KEEL_HINDSIGHT_LLM_API_KEY="$configure_hindsight_llm_api_key" \
			ANSIBLE_CONFIG="$checkout/keel/ansible/ansible.cfg" \
			"$ANSIBLE_PLAYBOOK" "${args[@]}" "$@"
	else
		ANSIBLE_CONFIG="$checkout/keel/ansible/ansible.cfg" \
			"$ANSIBLE_PLAYBOOK" "${args[@]}" "$@"
	fi
}

# True when the ansible-playbook arguments ask for a run that changes nothing:
# check mode, or a mode that only parses or lists the playbook.
# Ansible accepts short flags bundled behind one dash, so -CD means check
# plus diff. Stop a bundle at the first flag that takes a value: in -eCOLOR=1
# the C belongs to the value, not to check mode.
configure_is_dry_run() {
	local argument bundle index flag
	for argument in "$@"; do
		case "$argument" in
		--) break ;;
		--check | --syntax-check | --list-hosts | --list-tasks | --list-tags) return 0 ;;
		--*) ;;
		-*)
			bundle="${argument#-}"
			for ((index = 0; index < ${#bundle}; index++)); do
				flag="${bundle:index:1}"
				case "$flag" in
				C) return 0 ;;
				e | i | l | t | u | f | c | M | T) break ;;
				esac
			done
			;;
		esac
	done
	return 1
}

# True when ansible-playbook only parses or lists the playbook, so no role
# reads a secret. None of these flags has a short form.
configure_is_parse_only() {
	local argument
	for argument in "$@"; do
		case "$argument" in
		--) break ;;
		--syntax-check | --list-hosts | --list-tasks | --list-tags) return 0 ;;
		esac
	done
	return 1
}

# Root SSH for the post-playbook checks: non-interactive, accepting a new host
# key on first contact, and offering only the fleet's root keys.
configure_load_root_ssh_options() {
	configure_root_ssh_options=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new)
	local option
	while IFS= read -r -d '' option; do
		configure_root_ssh_options+=("$option")
	done < <(ssh_key_options root)
}

configure_remote_backend_state() {
	local node_name="$1" address="$2" status_json state
	if ! status_json="$(ssh "${configure_root_ssh_options[@]}" \
		"root@$address" tailscale status --json)"; then
		die "couldn't read Tailscale status from $node_name"
	fi
	if ! state="$("$JQ" -r '.BackendState // empty' \
		<<<"$status_json" 2>/dev/null)"; then
		die "couldn't parse Tailscale status from $node_name"
	fi
	printf '%s' "$state"
}

configure_join_tailscale() {
	local node_name="$1" address="$2"
	if [[ ! -t 0 ]]; then
		die "$node_name needs Tailscale login; run keel configure from a terminal"
	fi
	if ! ssh -t "${configure_root_ssh_options[@]}" \
		"root@$address" tailscale up --hostname "$node_name"; then
		die "tailscale up failed for $node_name"
	fi
}

# Polls the workstation's tailscale status until <node> is an online peer,
# printing its Tailscale IP. Local BackendState and HostName matching are
# tailscale_peer_ip's job, shared with keel ssh.
configure_wait_for_tailscale() {
	local node_name="$1" timeout="$2" interval="$3"
	local started="$SECONDS" address
	while true; do
		if address="$(tailscale_peer_ip "$node_name")"; then
			printf '%s' "$address"
			return 0
		fi
		if ((SECONDS - started >= timeout)); then
			return 1
		fi
		sleep "$interval"
	done
}

configure_verify_tailscale_ssh() {
	local node_name="$1" address="$2"
	local -a verify_options=(
		-o BatchMode=yes
		-o ConnectTimeout=10
		-o StrictHostKeyChecking=accept-new
	)
	local option
	while IFS= read -r -d '' option; do
		verify_options+=("$option")
	done < <(ssh_key_options root)

	if ! ssh "${verify_options[@]}" "root@$address" true; then
		die "couldn't verify SSH to $node_name over Tailscale ($address)"
	fi
	printf 'keel: verified SSH to %s over Tailscale (%s)\n' "$node_name" "$address"
}

configure_print_close_port_reminder() {
	printf 'keel: close bootstrap port 22 when ready:\n'
	printf '  keel plan && keel apply\n'
}

configure_read_poll_settings() {
	configure_join_timeout_seconds="${KEEL_TAILSCALE_JOIN_TIMEOUT:-30}"
	configure_join_interval_seconds="${KEEL_TAILSCALE_JOIN_INTERVAL:-2}"
	case "$configure_join_timeout_seconds" in
	'' | *[!0-9]*) die "KEEL_TAILSCALE_JOIN_TIMEOUT must be a non-negative integer" ;;
	esac
	case "$configure_join_interval_seconds" in
	'' | *[!0-9]*) die "KEEL_TAILSCALE_JOIN_INTERVAL must be a non-negative integer" ;;
	esac
}

# The paseo and hindsight roles skip a node without a Tailscale IPv4 (and the
# Hindsight client skips every node while the primary has none), so once nodes
# join, one more run covers them without forwarding the caller's --tags or
# --limit (D-086). When the Hindsight primary just joined, every Hindsight
# target reruns, since their clients had no server address in the first pass.
configure_run_post_join_pass() {
	local inventory_file="$1" hostvars_json="$2" primary_joined="$3"
	shift 3
	local target joined paseo hindsight status=0
	local want_paseo=false want_hindsight=false
	local -a limit_nodes=() tags=()

	for target in "${configure_target_nodes[@]}"; do
		joined=false paseo=false hindsight=false
		# Node names never hold spaces (fleet_config.py validates them).
		if [[ " $* " == *" $target "* ]]; then
			joined=true
		fi
		if [[ "$joined" == true ]] &&
			configure_hostvar_is_true "$hostvars_json" "$target" keel_enable_paseo; then
			paseo=true
			want_paseo=true
		fi
		if [[ "$joined" == true || "$primary_joined" == true ]] &&
			configure_hostvar_is_true "$hostvars_json" "$target" keel_enable_hindsight; then
			hindsight=true
			want_hindsight=true
		fi
		if [[ "$paseo" == true || "$hindsight" == true ]]; then
			limit_nodes+=("$target")
		fi
	done
	if ((${#limit_nodes[@]} == 0)); then
		return
	fi
	if [[ "$want_paseo" == true ]]; then
		tags+=(paseo)
	fi
	if [[ "$want_hindsight" == true ]]; then
		tags+=(hindsight)
	fi

	local limit tag_list
	local IFS=,
	limit="${limit_nodes[*]}"
	tag_list="${tags[*]}"
	configure_run_playbook "$inventory_file" --limit "$limit" --tags "$tag_list" ||
		status=$?
	if ((status != 0)); then
		exit "$status"
	fi
}

configure_fleet() {
	parse_args configure "$@"
	shift "$parsed_count"

	local fleet_name outputs nodes fleet_hostvars
	fleet_name="$(resolve_fleet_name "$fleet")"
	# One YubiKey touch and one Bitwarden read cover the state passphrase and,
	# later, hindsight_llm_api_key (D-116).
	load_fleet_secrets "$fleet" "$fleet_name"

	if ! outputs="$("$TOFU" "-chdir=$fleet" output -json)"; then
		die "couldn't read the tofu outputs from $fleet"
	fi
	# Nothing after the state read needs the encryption config, and the
	# playbook, SSH, inventory, and Git prompts must never see it.
	unset TF_ENCRYPTION BWS_ACCESS_TOKEN

	nodes="$(configure_extract_nodes "$outputs")"
	configure_validate_nodes "$nodes"
	configure_read_kache_bucket "$outputs"

	# Ask for the Git identity before the inventory is built. The fleet is
	# resolved, onboarded, and its state read by here, so a fleet that can't
	# be configured dies before any prompt. A dry run changes nothing, so it
	# skips the questions too and runs on built-in defaults, the same as a
	# run without a terminal.
	if ! configure_is_dry_run "$@"; then
		ensure_fleet_config
	fi

	configure_select_targets "$nodes"
	configure_validate_targets "$nodes"
	configure_resolve_targets "$nodes"

	if ! fleet_hostvars="$(configure_fleet_hostvars "$nodes" "$fleet_name")"; then
		die "couldn't build the fleet configuration from $fleet/keel.yaml"
	fi
	configure_plan_hindsight "$nodes" "$fleet_hostvars" "$@"
	clear_fleet_secrets

	# Both key lists are validated before the inventory or the playbook run,
	# so a bad fleet never reaches a node's authorized_keys.
	configure_load_login_keys
	# Ansible's yaml/json inventory plugin only accepts YAML- and JSON-named
	# files; an extensionless mktemp file falls through to the ini plugin.
	# mktemp -d is portable (no GNU-only --suffix) and makes it mode 0700.
	if ! configure_inventory_dir="$(mktemp -d)"; then
		die "couldn't create a temporary Ansible inventory"
	fi
	trap remove_configure_inventory EXIT

	local inventory_file="$configure_inventory_dir/inventory.json"
	# Create the file private before writing it; the redirect below keeps its mode.
	if ! (umask 077 && : >"$inventory_file"); then
		die "couldn't create the temporary Ansible inventory"
	fi
	configure_build_inventory \
		"$nodes" \
		"$fleet_name" \
		"$configure_kache_bucket" \
		"$configure_kache_region" \
		"$fleet_hostvars" >"$inventory_file"

	# Validate these before a full Ansible run, not after it.
	configure_read_poll_settings

	local playbook_status=0
	configure_run_playbook "$inventory_file" "$@" || playbook_status=$?
	if ((playbook_status != 0)); then
		exit "$playbook_status"
	fi

	# A dry run must not join Tailscale or open SSH connections.
	if configure_is_dry_run "$@"; then
		return
	fi

	configure_load_root_ssh_options

	local index target mode backend_state verify_address joined remind=false
	local primary_joined=false
	local -a joined_nodes=()
	for ((index = 0; index < ${#configure_target_nodes[@]}; index++)); do
		target="${configure_target_nodes[$index]}"
		mode="${configure_target_modes[$index]}"
		joined=false
		verify_address=""

		backend_state="$(configure_remote_backend_state \
			"$target" "${configure_target_addresses[$index]}")"
		if [[ "$backend_state" != "Running" ]]; then
			configure_join_tailscale "$target" "${configure_target_addresses[$index]}"
			if ! verify_address="$(configure_wait_for_tailscale \
				"$target" \
				"$configure_join_timeout_seconds" \
				"$configure_join_interval_seconds")"; then
				die "timed out waiting for $target to come online on Tailscale"
			fi
			joined=true
		fi

		# A node reached over its bootstrap public IP is only trustworthy once
		# root SSH over Tailscale has been proven; a node that just joined is
		# verified the same way. Pure-Tailscale reruns need no extra check.
		if [[ "$joined" == true || "$mode" == "bootstrap" ]]; then
			if [[ -z "$verify_address" ]]; then
				if ! verify_address="$(tailscale_peer_ip "$target")"; then
					die "can't verify $target over Tailscale: no online Tailscale peer"
				fi
			fi
			configure_verify_tailscale_ssh "$target" "$verify_address"
			remind=true
		fi

		if [[ "$joined" == true ]]; then
			joined_nodes+=("$target")
			if [[ "$target" == "$configure_primary_node" ]]; then
				primary_joined=true
			fi
		fi
	done

	configure_run_post_join_pass "$inventory_file" "$fleet_hostvars" \
		"$primary_joined" "${joined_nodes[@]}"

	if [[ "$remind" == true ]]; then
		configure_print_close_port_reminder
	fi
}
