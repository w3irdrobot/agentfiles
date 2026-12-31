# shellcheck shell=bash
# `keel verify`: run read-only SSH checks for every provisioned component
# enabled on each target node, then print the manual login checklist without
# failing on pending logins.

# keel/bin/keel defines TOFU, JQ, PYTHON, fleet, node, use_bootstrap,
# parsed_count, parse_args, die, usage_error, resolve_fleet_name,
# load_tf_encryption, resolve_node_address, ssh_key_options,
# fleet_public_keys, and agentfiles_root.
# shellcheck disable=SC2154

verify_target_nodes=()
verify_target_addresses=()
verify_ssh_options=()
verify_checklist_lines=()
verify_checklist_count=0
verify_node_failed=false
verify_probe_had_result=false
verify_root_keys=""
verify_agent_keys=""
verify_kache_bucket=""
verify_kache_region=""
# The playwright role's package list, read once per run in verify_fleet.
verify_playwright_packages=""
# The pinned hindsight-coding-agents version, read once per run from the
# hindsight_client role's package.json so verify and configure can't drift.
verify_hindsight_version=""
# The Maple feed URL matches roles/maple/defaults/main.yaml. The probe's
# check is informational, so it is a plain fetch without a signature check.
verify_maple_feed_url="https://updates.maple.ai/agent/stable/linux/latest.json"

# POSIX single-quote a value for SSH's remote command string, which the remote
# login shell splits on whitespace.
verify_shell_quote() {
	local value="$1"
	value=${value//\'/\'\\\'\'}
	printf "'%s'" "$value"
}

verify_node_field() {
	local nodes_json="$1" node_name="$2" field="$3"
	# $node and $field are jq variables, bound with --arg.
	# shellcheck disable=SC2016
	"$JQ" -r --arg node "$node_name" --arg field "$field" \
		'.[$node][$field] // empty' <<<"$nodes_json"
}

# Avoid `// empty` here: jq treats false as falsy and would turn boolean false
# into an empty string.
verify_hostvar() {
	local hostvars_json="$1" node_name="$2" key="$3"
	# $node and $key are jq variables, bound with --arg.
	# shellcheck disable=SC2016
	"$JQ" -r --arg node "$node_name" --arg key "$key" \
		'if .[$node][$key] == null then "" else (.[$node][$key] | tostring) end' \
		<<<"$hostvars_json"
}

verify_extract_nodes() {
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

verify_read_kache_bucket() {
	local outputs_json="$1" bucket_json
	verify_kache_bucket=""
	verify_kache_region=""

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

	verify_kache_bucket="$("$JQ" -r '.name' <<<"$bucket_json")"
	verify_kache_region="$("$JQ" -r '.region' <<<"$bucket_json")"
}

verify_validate_nodes() {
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

verify_select_targets() {
	local nodes_json="$1" has_node target
	verify_target_nodes=()

	if [[ -n "$node" ]]; then
		# $node is a jq variable, bound with --arg.
		# shellcheck disable=SC2016
		has_node="$("$JQ" -r --arg node "$node" 'has($node)' <<<"$nodes_json")"
		if [[ "$has_node" != true ]]; then
			die "no node named $node in $fleet"
		fi
		verify_target_nodes=("$node")
		return
	fi

	while IFS= read -r target; do
		if [[ -n "$target" ]]; then
			verify_target_nodes+=("$target")
		fi
	done < <("$JQ" -r 'keys[]' <<<"$nodes_json")
}

verify_validate_targets() {
	local nodes_json="$1" target exec_user
	for target in "${verify_target_nodes[@]}"; do
		exec_user="$(verify_node_field "$nodes_json" "$target" exec_user)"
		if [[ -z "$exec_user" ]]; then
			die "node $target in $fleet has no exec_user"
		fi
	done
}

verify_resolve_targets() {
	local nodes_json="$1" target
	verify_target_addresses=()
	for target in "${verify_target_nodes[@]}"; do
		resolve_node_address "$nodes_json" "$target" "$use_bootstrap"
		verify_target_addresses+=("$resolved_node_address")
	done
}

verify_load_ssh_options() {
	local user="$1" option
	verify_ssh_options=(
		-o BatchMode=yes
		-o ConnectTimeout=10
		-o StrictHostKeyChecking=accept-new
	)
	while IFS= read -r -d '' option; do
		verify_ssh_options+=("$option")
	done < <(ssh_key_options "$user")
}

# The package list the playwright role installs, read from its vars so verify
# and configure can't drift apart. One package name per word; dnf package
# names never contain whitespace.
verify_playwright_package_list() {
	# $PYTHON is keel-tools' python3, which carries PyYAML.
	"$PYTHON" -c '
import sys, yaml

packages = yaml.safe_load(open(sys.argv[1]))["keel_playwright_packages"]
print(" ".join(packages))
' "$(agentfiles_root)/keel/ansible/roles/playwright/vars/main.yaml"
}

verify_parse_probe_output() {
	local output="$1" kind detail
	verify_probe_had_result=false

	while IFS=$'\t' read -r kind detail; do
		case "$kind" in
		OK)
			printf '  [ok] %s\n' "$detail"
			verify_probe_had_result=true
			;;
		FAIL)
			printf '  [fail] %s\n' "$detail"
			verify_node_failed=true
			verify_probe_had_result=true
			;;
		NOTE)
			printf '  [note] %s\n' "$detail"
			;;
		DONE)
			verify_checklist_lines+=("  [done] $detail")
			verify_checklist_count=$((verify_checklist_count + 1))
			;;
		TODO)
			verify_checklist_lines+=("  [todo] $detail")
			verify_checklist_count=$((verify_checklist_count + 1))
			;;
		PUBKEY)
			verify_checklist_lines+=(
				"  [todo] GitHub signing key: add this public key under Settings -> SSH and GPG keys (Signing Key):"
				"         $detail"
			)
			verify_checklist_count=$((verify_checklist_count + 2))
			;;
		esac
	done <<<"$output"
}

# One check per node: root's and the execution user's authorized_keys hold
# exactly the fleet's keys, comparing key type and base64 so comments and
# order don't matter (D-066). Runs as root because only root reads both
# files.
verify_run_keys_probe() {
	local address="$1" exec_user="$2" root_keys="$3" agent_keys="$4"
	local remote_cmd output=""
	verify_load_ssh_options root
	remote_cmd="bash -s --"
	remote_cmd+=" $(verify_shell_quote /root/.ssh/authorized_keys)"
	remote_cmd+=" $(verify_shell_quote "/home/$exec_user/.ssh/authorized_keys")"
	remote_cmd+=" $(verify_shell_quote "$root_keys")"
	remote_cmd+=" $(verify_shell_quote "$agent_keys")"

	# $remote_cmd is built client-side with every argument single-quoted.
	# shellcheck disable=SC2029
	if ! output="$(
		ssh "${verify_ssh_options[@]}" "root@$address" "$remote_cmd" <<'EOF'
set -u

root_file="$1"
exec_file="$2"
root_expected="$3"
exec_expected="$4"

emit() {
	printf '%s\t%s\n' "$1" "$2"
}

# Key type and base64, one per line, sorted: comments and order are ignored.
key_ids() {
	awk 'NF && $1 !~ /^#/ {print $1, $2}' "$1" 2>/dev/null | sort
}

expected_ids() {
	printf '%s\n' "$1" | awk 'NF && $1 !~ /^#/ {print $1, $2}' | sort
}

keys_errors=()
check_login_keys() {
	local file="$1" expected="$2" actual wanted
	if [[ ! -r "$file" ]]; then
		keys_errors+=("$file is missing or unreadable")
		return
	fi
	actual="$(key_ids "$file")"
	wanted="$(expected_ids "$expected")"
	if [[ "$actual" != "$wanted" ]]; then
		keys_errors+=("$file does not hold exactly the fleet's keys")
	fi
}
check_login_keys "$root_file" "$root_expected"
check_login_keys "$exec_file" "$exec_expected"

if ((${#keys_errors[@]} == 0)); then
	emit OK "authorized_keys hold exactly the fleet's keys (root and agent)"
else
	keys_message=""
	for keys_error in "${keys_errors[@]}"; do
		keys_message+="${keys_message:+; }$keys_error"
	done
	emit FAIL "authorized_keys: $keys_message"
fi
EOF
	)"; then
		printf '  [fail] ssh root@%s failed\n' "$address"
		verify_node_failed=true
		return
	fi

	verify_parse_probe_output "$output"
}

verify_run_root_probe() {
	local address="$1" exec_user="$2" remote_cmd output=""
	verify_load_ssh_options root
	remote_cmd="bash -s -- $(verify_shell_quote "$exec_user")"

	# $remote_cmd is built client-side with every argument single-quoted.
	# shellcheck disable=SC2029
	if ! output="$(
		ssh "${verify_ssh_options[@]}" "root@$address" "$remote_cmd" <<'EOF'
set -u

exec_user="$1"
exec_home="/home/$exec_user"

emit() {
	printf '%s\t%s\n' "$1" "$2"
}

join_by() {
	local sep="$1" out="$2" item
	shift 2
	for item in "$@"; do
		out+="$sep$item"
	done
	printf '%s' "$out"
}

# 1. Btrfs mounts and ownership
btrfs_errors=()
for entry in \
	"/srv/agent-data:root" \
	"/nix:root" \
	"$exec_home/projects:$exec_user" \
	"$exec_home/.cache:$exec_user" \
	"$exec_home/.cargo:$exec_user" \
	"$exec_home/.local/share/containers:$exec_user"; do
	path="${entry%%:*}"
	expected_owner="${entry#*:}"
	fstype="$(findmnt -M "$path" -no FSTYPE 2>/dev/null || true)"
	owner="$(stat -c %U "$path" 2>/dev/null || true)"
	if [[ "$fstype" != "btrfs" ]]; then
		btrfs_errors+=("$path (not btrfs)")
	elif [[ "$owner" != "$expected_owner" ]]; then
		btrfs_errors+=("$path (owner ${owner:-missing}, expected $expected_owner)")
	fi
done
if ((${#btrfs_errors[@]} == 0)); then
	emit OK "btrfs mounts (/srv/agent-data, /nix, projects, .cache, .cargo, .local/share/containers)"
else
	emit FAIL "btrfs mounts: $(join_by ', ' "${btrfs_errors[@]}")"
fi

# 2. dnf5-automatic.timer and reboot = never
dnf_errors=()
if ! systemctl is-active --quiet dnf5-automatic.timer 2>/dev/null; then
	dnf_errors+=("timer not active")
fi
if [[ ! -r /etc/dnf/automatic.conf ]] ||
	! grep -Eq '^[[:space:]]*reboot[[:space:]]*=[[:space:]]*never[[:space:]]*$' /etc/dnf/automatic.conf; then
	dnf_errors+=("reboot = never missing in /etc/dnf/automatic.conf")
fi
if ((${#dnf_errors[@]} == 0)); then
	emit OK "dnf5-automatic.timer active (reboot = never)"
else
	emit FAIL "dnf5-automatic.timer: $(join_by '; ' "${dnf_errors[@]}")"
fi

# 3. nix-daemon, nix --version, flakes enabled, exec_user untrusted
nix_errors=()
if ! systemctl is-active --quiet nix-daemon.service 2>/dev/null; then
	nix_errors+=("nix-daemon.service not active")
fi
nix_version="$(nix --version 2>/dev/null | head -n 1 || true)"
if [[ -z "$nix_version" ]]; then
	nix_errors+=("nix --version failed")
fi
flakes_ok=false
user_trusted=false
if [[ -r /etc/nix/nix.conf ]]; then
	while IFS= read -r line; do
		line="${line%%#*}"
		[[ "$line" == *=* ]] || continue
		key="${line%%=*}"
		val="${line#*=}"
		key="${key//[[:space:]]/}"
		case "$key" in
		experimental-features | extra-experimental-features)
			set -f
			for tok in $val; do
				if [[ "$tok" == "flakes" ]]; then
					flakes_ok=true
				fi
			done
			set +f
			;;
		trusted-users | extra-trusted-users)
			set -f
			for tok in $val; do
				if [[ "$tok" == "$exec_user" || "$tok" == "*" ]]; then
					user_trusted=true
				fi
			done
			set +f
			;;
		esac
	done </etc/nix/nix.conf
else
	nix_errors+=("/etc/nix/nix.conf missing")
fi
if [[ "$flakes_ok" != true ]]; then
	nix_errors+=("flakes not enabled in /etc/nix/nix.conf")
fi
if [[ "$user_trusted" == true ]]; then
	nix_errors+=("$exec_user is in trusted-users")
fi
if ((${#nix_errors[@]} == 0)); then
	emit OK "nix-daemon active, flakes enabled, $exec_user is untrusted client ($nix_version)"
else
	emit FAIL "nix: $(join_by '; ' "${nix_errors[@]}")"
fi

# 4. Pending reboot note (D-011: never fails verify)
reboot_status="unknown"
if command -v dnf >/dev/null 2>&1; then
	dnf needs-restarting -r >/dev/null 2>&1
	rc=$?
	if ((rc == 0)); then
		reboot_status="no"
	elif ((rc == 1)); then
		reboot_status="yes"
	fi
fi
if [[ "$reboot_status" == "unknown" ]] && command -v needs-restarting >/dev/null 2>&1; then
	needs-restarting -r >/dev/null 2>&1
	rc=$?
	if ((rc == 0)); then
		reboot_status="no"
	elif ((rc == 1)); then
		reboot_status="yes"
	fi
fi
emit NOTE "reboot required: $reboot_status"

# 5. Tailscale status (manual checklist only; never fails verify)
ts_state=""
ts_ip=""
if command -v tailscale >/dev/null 2>&1; then
	ts_json="$(tailscale status --json 2>/dev/null || true)"
	if [[ -n "$ts_json" ]] && command -v python3 >/dev/null 2>&1; then
		ts_parsed="$(python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
state = data.get("BackendState") or ""
ips = (data.get("Self") or {}).get("TailscaleIPs") or []
ipv4 = next((ip for ip in ips if isinstance(ip, str) and "." in ip), "")
ip = ipv4 or (ips[0] if ips and isinstance(ips[0], str) else "")
print(f"{state}\t{ip}")
' <<<"$ts_json" 2>/dev/null || true)"
		IFS=$'\t' read -r ts_state ts_ip <<<"$ts_parsed"
	fi
fi
if [[ "$ts_state" == "Running" ]]; then
	if [[ -n "$ts_ip" ]]; then
		emit DONE "Tailscale: Running ($ts_ip)"
	else
		emit DONE "Tailscale: Running"
	fi
else
	emit TODO "Tailscale: ${ts_state:-not running} — run \`keel configure\` from a terminal to log in"
fi
EOF
	)"; then
		printf '  [fail] ssh root@%s failed\n' "$address"
		verify_node_failed=true
		return
	fi

	verify_parse_probe_output "$output"
	if [[ "$verify_probe_had_result" != true ]]; then
		printf '  [fail] root probe on %s returned no check results\n' "$address"
		verify_node_failed=true
	fi
}

verify_run_exec_probe() {
	local address="$1" exec_user="$2"
	local enable_podman="$3" enable_kache="$4" git_name="$5" git_email="$6"
	local enable_git_signing="$7" enable_claude="$8" enable_codex="$9"
	local enable_agy="${10}" enable_pull_timer="${11}" enable_maple="${12}"
	local enable_paseo="${13}" enable_anytype="${14}"
	local capstan_backends="${15}" node_name="${16}" enable_gui="${17}"
	local enable_playwright="${18}" playwright_packages="${19}"
	local enable_kache_remote="${20}" kache_remote_prefix="${21}"
	local kache_bucket="${22}" kache_region="${23}"
	local node_role="${24}" enable_capstan="${25}"
	local remote_cmd output=""

	verify_load_ssh_options "$exec_user"
	remote_cmd="bash -s --"
	remote_cmd+=" $(verify_shell_quote "$enable_podman")"
	remote_cmd+=" $(verify_shell_quote "$enable_kache")"
	remote_cmd+=" $(verify_shell_quote "$git_name")"
	remote_cmd+=" $(verify_shell_quote "$git_email")"
	remote_cmd+=" $(verify_shell_quote "$enable_git_signing")"
	remote_cmd+=" $(verify_shell_quote "$enable_claude")"
	remote_cmd+=" $(verify_shell_quote "$enable_codex")"
	remote_cmd+=" $(verify_shell_quote "$enable_agy")"
	remote_cmd+=" $(verify_shell_quote "$enable_pull_timer")"
	remote_cmd+=" $(verify_shell_quote "$enable_maple")"
	remote_cmd+=" $(verify_shell_quote "$enable_paseo")"
	remote_cmd+=" $(verify_shell_quote "$enable_anytype")"
	remote_cmd+=" $(verify_shell_quote "$capstan_backends")"
	remote_cmd+=" $(verify_shell_quote "$verify_maple_feed_url")"
	remote_cmd+=" $(verify_shell_quote "$node_name")"
	remote_cmd+=" $(verify_shell_quote "$enable_gui")"
	remote_cmd+=" $(verify_shell_quote "$enable_playwright")"
	remote_cmd+=" $(verify_shell_quote "$playwright_packages")"
	remote_cmd+=" $(verify_shell_quote "$enable_kache_remote")"
	remote_cmd+=" $(verify_shell_quote "$kache_remote_prefix")"
	remote_cmd+=" $(verify_shell_quote "$kache_bucket")"
	remote_cmd+=" $(verify_shell_quote "$kache_region")"
	remote_cmd+=" $(verify_shell_quote "$node_role")"
	remote_cmd+=" $(verify_shell_quote "$enable_capstan")"

	# $remote_cmd is built client-side with every argument single-quoted.
	# shellcheck disable=SC2029
	if ! output="$(
		ssh "${verify_ssh_options[@]}" "$exec_user@$address" "$remote_cmd" <<'EOF'
set -u

enable_podman="$1"
enable_kache="$2"
git_name="$3"
git_email="$4"
enable_git_signing="$5"
enable_claude="$6"
enable_codex="$7"
enable_agy="$8"
enable_pull_timer="$9"
enable_maple="${10}"
enable_paseo="${11}"
enable_anytype="${12}"
capstan_backends="${13}"
maple_feed_url="${14}"
node_name="${15}"
enable_gui="${16}"
enable_playwright="${17}"
playwright_packages="${18}"
enable_kache_remote="${19}"
kache_remote_prefix="${20}"
kache_bucket="${21}"
kache_region="${22}"
node_role="${23}"
enable_capstan="${24}"

if [[ -r /etc/profile.d/keel-env.sh ]]; then
	# shellcheck disable=SC1091
	source /etc/profile.d/keel-env.sh
fi
case ":${PATH:-}:" in
*":$HOME/.local/bin:"*) ;;
*)
	PATH="$HOME/.local/bin${PATH:+:$PATH}"
	export PATH
	;;
esac

emit() {
	printf '%s\t%s\n' "$1" "$2"
}

join_by() {
	local sep="$1" out="$2" item
	shift 2
	for item in "$@"; do
		out+="$sep$item"
	done
	printf '%s' "$out"
}

trim() {
	local text="$1"
	local leading="${text%%[![:space:]]*}"
	text="${text#"$leading"}"
	local trailing="${text##*[![:space:]]}"
	printf '%s' "${text%"$trailing"}"
}

# Succeeds when an uncommented `key = "value"` line in a TOML file sets value
# exactly (a longer value that merely contains it does not count).
toml_setting_has() {
	local file="$1" key="$2" value="$3" line
	[[ -r "$file" ]] || return 1
	while IFS= read -r line || [[ -n "$line" ]]; do
		line="${line%%#*}"
		if [[ "$line" =~ ^[[:space:]]*"$key"[[:space:]]*=[[:space:]]*\"([^\"]*)\"[[:space:]]*$ ]]; then
			if [[ "${BASH_REMATCH[1]}" == "$value" ]]; then
				return 0
			fi
		fi
	done <"$file"
	return 1
}

git_name="$(trim "$git_name")"
git_email="$(trim "$git_email")"

# 1. keel-node-tools
missing_tools=()
for tool in rg just shellcheck shfmt jq; do
	if ! command -v "$tool" >/dev/null 2>&1 || ! "$tool" --version </dev/null >/dev/null 2>&1; then
		missing_tools+=("$tool")
	fi
done
if ((${#missing_tools[@]} == 0)); then
	emit OK "node-tools: rg, just, shellcheck, shfmt, jq"
else
	emit FAIL "node-tools: missing or broken: $(join_by ', ' "${missing_tools[@]}")"
fi

# 2. Rootless Podman (when enabled)
if [[ "$enable_podman" == "true" ]]; then
	podman_errors=()
	graph_root="$(podman info --format '{{.Store.GraphRoot}}' </dev/null 2>/dev/null || true)"
	if [[ -z "$graph_root" ]]; then
		podman_errors+=("podman info failed")
	elif [[ "$graph_root" != "$HOME/.local/share/containers"* ]]; then
		podman_errors+=("graphRoot is $graph_root, expected under ~/.local/share/containers")
	fi
	if ! command -v podman-compose >/dev/null 2>&1; then
		podman_errors+=("podman-compose missing")
	fi
	if ((${#podman_errors[@]} == 0)); then
		emit OK "podman rootless healthy (graphRoot under ~/.local/share/containers)"
	else
		emit FAIL "podman: $(join_by '; ' "${podman_errors[@]}")"
	fi
fi

# 3. Kache and Cargo config (when enabled)
if [[ "$enable_kache" == "true" ]]; then
	kache_errors=()
	append_kache_errors() {
		local lines="$1" fallback="$2" line
		if [[ -n "$lines" ]]; then
			while IFS= read -r line; do
				[[ -n "$line" ]] && kache_errors+=("$line")
			done <<<"$lines"
		else
			kache_errors+=("$fallback")
		fi
	}

	kache_remote_active=false
	kache_remote_url=""
	if [[ "$enable_kache_remote" == "true" && -n "$kache_bucket" && -n "$kache_region" ]]; then
		kache_remote_active=true
		kache_remote_url="s3://$kache_bucket/$kache_remote_prefix"
	fi

	kache_ver="$(kache --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -z "$kache_ver" ]]; then
		kache_errors+=("kache --version failed")
	fi

	kache_cfg="$HOME/.config/kache/config.toml"
	kache_cfg_rc=0
	kache_cfg_errors="$(python3 -c '
import sys, tomllib

cfg_path, expected_store, remote_flag, bucket, region, prefix = sys.argv[1:7]
remote_active = remote_flag == "true"

try:
    with open(cfg_path, "rb") as handle:
        data = tomllib.load(handle)
except OSError:
    print("~/.config/kache/config.toml missing or unreadable")
    sys.exit(1)
except tomllib.TOMLDecodeError:
    print("~/.config/kache/config.toml is not valid TOML")
    sys.exit(1)

cache = data.get("cache")
if not isinstance(cache, dict):
    print("~/.config/kache/config.toml missing [cache] table")
    sys.exit(1)

errors = []
if cache.get("local_store") != expected_store:
    errors.append("~/.config/kache/config.toml missing local_store")

if remote_active:
    if cache.get("local_only") is not False:
        errors.append("~/.config/kache/config.toml local_only must be false")
    remote = cache.get("remote")
    if not isinstance(remote, dict):
        errors.append("~/.config/kache/config.toml missing [cache.remote]")
    else:
        if remote.get("type") != "s3":
            errors.append("~/.config/kache/config.toml [cache.remote].type must be s3")
        if remote.get("bucket") != bucket:
            errors.append(f"~/.config/kache/config.toml [cache.remote].bucket mismatch (expected {bucket})")
        if remote.get("region") != region:
            errors.append(f"~/.config/kache/config.toml [cache.remote].region mismatch (expected {region})")
        if remote.get("prefix") != prefix:
            errors.append(f"~/.config/kache/config.toml [cache.remote].prefix mismatch (expected {prefix})")
else:
    if cache.get("local_only") is not True:
        errors.append("~/.config/kache/config.toml local_only must be true")
    if "remote" in cache:
        errors.append("~/.config/kache/config.toml must not define [cache.remote] in local-only mode")

if errors:
    for err in errors:
        print(err)
    sys.exit(1)
' "$kache_cfg" "$HOME/.cache/kache" "$kache_remote_active" \
		"$kache_bucket" "$kache_region" "$kache_remote_prefix" </dev/null 2>/dev/null)" || kache_cfg_rc=$?
	if ((kache_cfg_rc != 0)); then
		append_kache_errors "$kache_cfg_errors" "~/.config/kache/config.toml check failed"
	fi

	if [[ "$kache_remote_active" == "true" ]]; then
		kache_doctor_rc=0
		kache_doctor_json="$(timeout 15 kache doctor --json </dev/null 2>/dev/null)" || kache_doctor_rc=$?
		# timeout(1) exits 124 when the command hits its deadline.
		if ((kache_doctor_rc == 124)); then
			kache_errors+=("kache doctor --json timed out")
		elif ((kache_doctor_rc != 0)); then
			kache_errors+=("kache doctor --json failed (exit $kache_doctor_rc)")
		else
			kache_doctor_parse_rc=0
			kache_doctor_errors="$(python3 -c '
import json, sys

expected_remote = sys.argv[1]
try:
    data = json.load(sys.stdin)
except Exception:
    print("kache doctor --json returned invalid JSON")
    sys.exit(1)

checks = data.get("checks") if isinstance(data, dict) else None
if not isinstance(checks, list):
    print("kache doctor --json missing checks list")
    sys.exit(1)

def find_check(label):
    for entry in checks:
        if isinstance(entry, dict) and entry.get("label") == label:
            return entry
    return None

def clean(value):
    if value is None:
        return ""
    return " ".join(str(value).split())

def format_failure(prefix, detail):
    cleaned = clean(detail)
    if cleaned:
        return f"{prefix}: {cleaned}"
    return prefix

errors = []
remote = find_check("Remote")
if remote is None:
    errors.append("kache doctor missing Remote check")
elif remote.get("pass") is not True:
    errors.append(format_failure("kache doctor Remote failed", remote.get("detail")))
elif remote.get("detail") != expected_remote:
    actual = clean(remote.get("detail"))
    errors.append(f"kache doctor Remote is {actual}, expected {expected_remote}")

access = find_check("Remote access")
if access is None:
    errors.append("kache doctor missing Remote access check")
elif access.get("pass") is not True:
    errors.append(format_failure("kache doctor Remote access failed", access.get("detail")))

if errors:
    for err in errors:
        print(err)
    sys.exit(1)
' "$kache_remote_url" <<<"$kache_doctor_json" 2>/dev/null)" || kache_doctor_parse_rc=$?
			if ((kache_doctor_parse_rc != 0)); then
				append_kache_errors "$kache_doctor_errors" "kache doctor --json check failed"
			fi
		fi
	fi

	cargo_cfg="$HOME/.cargo/config.toml"
	if ! toml_setting_has "$cargo_cfg" rustc-wrapper "$HOME/.local/bin/kache"; then
		kache_errors+=("~/.cargo/config.toml missing or missing rustc-wrapper")
	fi
	if ((${#kache_errors[@]} == 0)); then
		if [[ "$kache_remote_active" == "true" ]]; then
			emit OK "kache configured ($kache_ver, ~/.cache/kache, $kache_remote_url, ~/.cargo/config.toml)"
		else
			emit OK "kache configured ($kache_ver, ~/.cache/kache, ~/.cargo/config.toml)"
		fi
	else
		emit FAIL "kache: $(join_by '; ' "${kache_errors[@]}")"
	fi
fi

# 4. Git, gh, identity, credential helper, and optional SSH signing
git_errors=()
if ! git --version </dev/null >/dev/null 2>&1; then
	git_errors+=("git --version failed")
fi
if ! gh --version </dev/null >/dev/null 2>&1; then
	git_errors+=("gh --version failed")
fi
if [[ -n "$git_name" ]]; then
	actual_name="$(git config --global --get user.name 2>/dev/null || true)"
	if [[ "$actual_name" != "$git_name" ]]; then
		git_errors+=("user.name is '${actual_name:-unset}', expected '$git_name'")
	fi
fi
if [[ -n "$git_email" ]]; then
	actual_email="$(git config --global --get user.email 2>/dev/null || true)"
	if [[ "$actual_email" != "$git_email" ]]; then
		git_errors+=("user.email is '${actual_email:-unset}', expected '$git_email'")
	fi
fi
if ! git config --global --includes --get-all credential.https://github.com.helper 2>/dev/null |
	grep -Fqx '!/usr/bin/gh auth git-credential'; then
	git_errors+=("gh credential helper not configured")
fi
if [[ "$enable_git_signing" == "true" ]]; then
	signing_key="$HOME/.ssh/id_ed25519_signing"
	if [[ ! -f "$signing_key" ]]; then
		git_errors+=("~/.ssh/id_ed25519_signing missing")
	else
		key_mode="$(stat -c %a "$signing_key" 2>/dev/null || true)"
		if [[ "$key_mode" != "600" ]]; then
			git_errors+=("~/.ssh/id_ed25519_signing mode is ${key_mode:-unknown}, expected 600")
		fi
	fi
	if [[ ! -f "$signing_key.pub" ]]; then
		git_errors+=("~/.ssh/id_ed25519_signing.pub missing")
	fi
	if [[ "$(git config --global --get gpg.format 2>/dev/null || true)" != "ssh" ]]; then
		git_errors+=("gpg.format != ssh")
	fi
	if [[ "$(git config --global --get commit.gpgsign 2>/dev/null || true)" != "true" ]]; then
		git_errors+=("commit.gpgsign != true")
	fi
	if [[ "$(git config --global --get user.signingkey 2>/dev/null || true)" != "$signing_key.pub" ]]; then
		git_errors+=("user.signingkey != ~/.ssh/id_ed25519_signing.pub")
	fi
fi
if ((${#git_errors[@]} == 0)); then
	git_summary="gh helper"
	if [[ -n "$git_name" && -n "$git_email" ]]; then
		git_summary="$git_name <$git_email>, $git_summary"
	elif [[ -n "$git_name" ]]; then
		git_summary="$git_name, $git_summary"
	elif [[ -n "$git_email" ]]; then
		git_summary="$git_email, $git_summary"
	fi
	if [[ "$enable_git_signing" == "true" ]]; then
		git_summary="$git_summary, ssh signing enabled"
	fi
	emit OK "git/gh configured ($git_summary)"
else
	emit FAIL "git/gh: $(join_by '; ' "${git_errors[@]}")"
fi

# GitHub CLI auth and signing key checklist (never fails verify; never reads private keys)
if gh auth status </dev/null >/dev/null 2>&1; then
	emit DONE "GitHub CLI: authenticated"
else
	emit TODO "GitHub CLI: run \`gh auth login --with-token\` with a node-specific fine-grained PAT"
fi
if [[ "$enable_git_signing" == "true" ]]; then
	pub_file="$HOME/.ssh/id_ed25519_signing.pub"
	pub_key=""
	if [[ -f "$pub_file" ]] && ! grep -q -- 'BEGIN.*PRIVATE KEY' "$pub_file"; then
		pub_key="$(awk 'NF {print; exit}' "$pub_file" 2>/dev/null || true)"
	fi
	if [[ "$pub_key" == ssh-* ]]; then
		emit PUBKEY "$pub_key"
	else
		emit TODO "GitHub signing key: ~/.ssh/id_ed25519_signing.pub missing; run \`keel configure\`"
	fi
fi

# 5. Enabled agent CLIs and login checklists
if [[ "$enable_claude" == "true" ]]; then
	claude_ver="$(claude --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -n "$claude_ver" ]]; then
		emit OK "claude: $claude_ver"
	else
		emit FAIL "claude: claude --version failed"
	fi
	if claude auth status </dev/null >/dev/null 2>&1; then
		emit DONE "Claude Code: authenticated"
	else
		emit TODO "Claude Code: ssh to node and run \`claude auth login\`"
	fi
fi

if [[ "$enable_codex" == "true" ]]; then
	codex_ver="$(codex --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -n "$codex_ver" ]]; then
		emit OK "codex: $codex_ver"
	else
		emit FAIL "codex: codex --version failed"
	fi
	if codex login status </dev/null >/dev/null 2>&1; then
		emit DONE "Codex: authenticated"
	else
		emit TODO "Codex: ssh to node and run \`codex login --device-auth\`"
	fi
fi

if [[ "$enable_agy" == "true" ]]; then
	agy_errors=()
	agy_ver="$(agy --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -z "$agy_ver" ]]; then
		agy_errors+=("agy --version failed")
	fi
	agy_wrapper="$HOME/.local/bin/agy"
	if [[ ! -x "$agy_wrapper" ]] || ! grep -Fq 'AGY_CLI_DISABLE_AUTO_UPDATE=true' "$agy_wrapper"; then
		agy_errors+=("AGY_CLI_DISABLE_AUTO_UPDATE=true missing in ~/.local/bin/agy")
	fi
	if ((${#agy_errors[@]} == 0)); then
		emit OK "agy: $agy_ver (auto-update disabled)"
	else
		emit FAIL "agy: $(join_by '; ' "${agy_errors[@]}")"
	fi
	agy_login=(agy login)
	if [[ "$enable_paseo" == "true" ]]; then
		# Match paseo.service so agy checks GNOME Keyring instead of the SSH token file.
		agy_login=(env -u SSH_CONNECTION -u SSH_CLIENT -u SSH_TTY agy login)
	fi
	if timeout 15 "${agy_login[@]}" --status </dev/null >/dev/null 2>&1; then
		emit DONE "Antigravity: authenticated"
	else
		emit TODO "Antigravity: ssh to node and run \`${agy_login[*]}\` to complete interactive sign-in"
	fi
fi

# 6. Maple Agent
# True when <candidate> is a strictly newer release than <installed>; the
# same compare lives in keel-install-maple-agent and its activation script.
maple_version_newer() {
	local candidate="$1" installed="$2"
	local c_major c_minor c_patch i_major i_minor i_patch
	[[ "$candidate" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
	c_major="${BASH_REMATCH[1]}" c_minor="${BASH_REMATCH[2]}" c_patch="${BASH_REMATCH[3]}"
	[[ "$installed" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+) ]] || return 1
	i_major="${BASH_REMATCH[1]}" i_minor="${BASH_REMATCH[2]}" i_patch="${BASH_REMATCH[3]}"
	if ((c_major != i_major)); then
		((c_major > i_major)) && return 0
		return 1
	fi
	if ((c_minor != i_minor)); then
		((c_minor > i_minor)) && return 0
		return 1
	fi
	((c_patch > i_patch)) && return 0
	return 1
}

# Fetch `maple-agent remote status` once per probe run and remember the
# outcome, so the service check and the remote check agree and the CLI runs
# at most once. Keep the raw status on the node: error text and peer details
# may identify the account or its paired machines.
maple_remote_status_checked=false
maple_remote_status=""
maple_remote_status_available=false
maple_service_login_todo=false

check_maple_remote_status() {
	if [[ "$maple_remote_status_checked" != true ]]; then
		if maple_remote_status="$(maple-agent remote status </dev/null 2>/dev/null)"; then
			maple_remote_status_available=true
		fi
		maple_remote_status_checked=true
	fi
}

verify_maple_remote() {
	local summary
	local next_steps='ssh to node, run `maple-agent login`, then `maple-agent remote enable` and pair'

	check_maple_remote_status
	if [[ "$maple_remote_status_available" != true ]]; then
		# The service check already emitted the login step when both are
		# down; don't repeat it.
		if [[ "$maple_service_login_todo" != true ]]; then
			emit TODO "Maple Agent: remote status unavailable; $next_steps"
		fi
		return
	fi

	# One line: the paired-peer count when remote access is ready, or what
	# is missing. `peers` is a map keyed by peer endpoint ID in current
	# maple-agent releases (and accept an array for older layouts).
	summary="$(jq -ers '
		select(length == 1) | .[0] | objects |
		if .enabled != true then "remote access not enabled"
		elif .ready != true then "remote access not ready"
		elif ((.peers | type) != "object" and (.peers | type) != "array") then "paired peer status unavailable"
		elif (.peers | length) == 0 then "no paired peers"
		else (.peers | length | tostring) end
	' <<<"$maple_remote_status" 2>/dev/null)" || summary="remote status unavailable"

	if [[ "$summary" =~ ^[0-9]+$ ]]; then
		emit DONE "Maple Agent: remote access ready, $summary paired"
	else
		emit TODO "Maple Agent: $summary; $next_steps"
	fi
}

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"

if [[ "$enable_maple" == "true" ]]; then
	maple_arch="$(uname -m)"
	if [[ "$maple_arch" != "x86_64" ]]; then
		emit NOTE "Maple Agent: no Linux build for $maple_arch"
	else
		maple_cli_available=false
		maple_version=""
		if command -v maple-agent >/dev/null 2>&1; then
			maple_cli_available=true
			if ! maple_version="$(maple-agent --version </dev/null 2>/dev/null)" ||
				[[ -z "$maple_version" ]]; then
				maple_receipt="$HOME/.local/share/maple-agent-installer/prod.json"
				maple_bundle="$HOME/.local/maple-agent.app/bundle.json"
				# Current receipts identify the install but carry no version;
				# the app's bundle.json beside it does.
				maple_version="$(jq -er '.version | strings | select(length > 0)' "$maple_receipt" 2>/dev/null ||
					jq -er '.version | strings | select(length > 0)' "$maple_bundle" 2>/dev/null || true)"
			fi
		fi
		if [[ -n "$maple_version" ]]; then
			maple_version="${maple_version%%$'\n'*}"
			emit OK "maple-agent: ${maple_version#maple-agent }"
		else
			emit FAIL "maple-agent: installed version unavailable"
		fi

		if systemctl --user is-active --quiet maple-agent.service 2>/dev/null; then
			emit OK "maple-agent.service active"
		elif [[ "$maple_cli_available" != true ]]; then
			emit FAIL "maple-agent.service not active"
		else
			# On a fresh node nobody has logged in yet, so the service is
			# expected to be down. `remote status` doubles as the login
			# probe: when it fails, point at the login step instead of
			# reporting a failure.
			check_maple_remote_status
			if [[ "$maple_remote_status_available" == true ]]; then
				emit FAIL "maple-agent.service not active"
			else
				maple_service_login_todo=true
				emit TODO "maple-agent.service: waits for login; ssh to node, run \`maple-agent login\`, then \`maple-agent remote enable\` and pair"
			fi
		fi

		# An upgrade staged by `keel configure --upgrade maple` waits for the
		# next start of the service.
		maple_stage="$HOME/.local/share/keel/maple-staged"
		if [[ -f "$maple_stage/staged-version" && -d "$maple_stage/maple-agent.app" ]]; then
			maple_staged_version="$(<"$maple_stage/staged-version")"
			emit NOTE "maple-agent: ${maple_staged_version} staged; restart maple-agent.service to apply"
		fi

		# A newer feed version is informational only: a plain fetch, no
		# signature check, and a network failure is a note, never a failure.
		# The fetch is bounded so a feed that never answers can't hang the
		# probe.
		if [[ -n "$maple_version" ]]; then
			if maple_feed_json="$(curl --disable --fail --silent --show-error --max-time 10 -- "$maple_feed_url" 2>/dev/null)"; then
				maple_feed_version="$(jq -ers '
					select(length == 1) | .[0].manifest | strings |
					fromjson? | .version? |
					select(type == "string" and test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))
				' <<<"$maple_feed_json" 2>/dev/null || true)"
				if [[ -n "$maple_feed_version" ]] &&
					maple_version_newer "$maple_feed_version" "${maple_version#maple-agent }"; then
					emit NOTE "maple-agent: $maple_feed_version available; run \`keel configure --upgrade maple $node_name\`"
				fi
			else
				emit NOTE "maple-agent: update feed unavailable"
			fi
		fi

		if [[ "$maple_cli_available" == true ]]; then
			verify_maple_remote
		fi
	fi
fi

# 7. Paseo
verify_paseo_providers() {
	local config="$1"
	local provider_name provider_cmd
	local enabled_providers=() missing_providers=()

	if ! jq -e '.agents.providers | type == "object"' "$config" >/dev/null 2>&1; then
		emit FAIL "paseo providers: agents.providers missing in ~/.paseo/config.json; run \`keel configure\`"
		return
	fi

	while IFS=$'\t' read -r provider_name provider_cmd; do
		[[ -n "$provider_name" ]] || continue
		enabled_providers+=("$provider_name")
		if [[ -z "$provider_cmd" ]]; then
			missing_providers+=("$provider_name (no command)")
		elif [[ "$provider_cmd" == */* ]]; then
			if [[ ! -f "$provider_cmd" || ! -x "$provider_cmd" ]]; then
				missing_providers+=("$provider_name ($provider_cmd)")
			fi
		elif ! type -P "$provider_cmd" >/dev/null 2>&1; then
			missing_providers+=("$provider_name ($provider_cmd)")
		fi
	done < <(
		jq -r '
			.agents.providers | to_entries[]
			| select(((.value | type) != "object") or (.value.enabled != false))
			| .key as $name
			| (
				if (.value | type) == "object"
					and (.value.command | type) == "array"
					and (.value.command | length) > 0
					and (.value.command[0] | type) == "string" then
					.value.command[0]
				elif (.value | type) == "object" and $name == "antigravity" then
					"agy"
				else
					""
				end
			) as $cmd
			| "\($name)\t\($cmd)"
		' "$config" 2>/dev/null
	)

	if ((${#missing_providers[@]} > 0)); then
		emit FAIL "paseo providers: missing or not executable: $(join_by ', ' "${missing_providers[@]}")"
	elif ((${#enabled_providers[@]} == 0)); then
		emit OK "paseo providers: none"
	else
		emit OK "paseo providers: $(join_by ', ' "${enabled_providers[@]}")"
	fi
}

if [[ "$enable_paseo" == "true" ]]; then
	paseo_ver="$(paseo --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -n "$paseo_ver" ]]; then
		emit OK "paseo: $paseo_ver"
	else
		emit FAIL "paseo: paseo --version failed"
	fi

	if systemctl --user is-active --quiet paseo.service 2>/dev/null; then
		emit OK "paseo.service active"
	else
		emit FAIL "paseo.service not active"
	fi

	# The paseo role sets daemon.listen to the node's Tailscale IPv4 and this port.
	paseo_port=6767
	paseo_config="$HOME/.paseo/config.json"
	paseo_ip="$(tailscale ip -4 </dev/null 2>/dev/null | head -n 1 || true)"
	paseo_listen="$(jq -er '.daemon.listen | strings' "$paseo_config" 2>/dev/null || true)"
	if [[ -z "$paseo_ip" ]]; then
		emit FAIL "paseo: Tailscale IPv4 unavailable; cannot check daemon.listen"
	elif [[ "$paseo_listen" == "$paseo_ip:$paseo_port" ]]; then
		emit OK "paseo: listening on $paseo_listen"
	else
		emit FAIL "paseo: daemon.listen is not $paseo_ip:$paseo_port; run \`keel configure\`"
	fi

	verify_paseo_providers "$paseo_config"

	paseo_relay="$(jq -r '
		(try .daemon.relay.enabled catch null) as $enabled
		| if $enabled == true then "on"
		elif $enabled == false then "off"
		else "unknown"
		end
	' "$paseo_config" 2>/dev/null || echo unknown)"
	emit NOTE "paseo relay: $paseo_relay"

	# jq -e reports presence through its exit status; the hash never leaves
	# the node.
	if jq -e '.daemon.auth.password | strings | length > 0' "$paseo_config" >/dev/null 2>&1; then
		emit DONE "Paseo: password set"
	else
		emit TODO "Paseo: ssh to node and run \`paseo daemon set-password\`"
	fi
fi

# 8. Anytype (opt-in)
if [[ "$enable_anytype" == "true" ]]; then
	anytype_ver="$(anytype --version </dev/null 2>/dev/null | head -n 1 || true)"
	if [[ -n "$anytype_ver" ]]; then
		emit OK "anytype: $anytype_ver"
	else
		emit FAIL "anytype: anytype --version failed"
	fi

	if systemctl --user is-active --quiet anytype.service 2>/dev/null; then
		emit OK "anytype.service active"
	else
		emit FAIL "anytype.service not active"
	fi

	anytype_port=31012
	if python3 -c 'import socket, sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2).close()' "$anytype_port" </dev/null >/dev/null 2>&1; then
		emit OK "anytype: listening on 127.0.0.1:$anytype_port"
	elif ! command -v anytype >/dev/null 2>&1; then
		emit FAIL "anytype: not listening on 127.0.0.1:$anytype_port"
	else
		# `anytype --json auth status` can exit 2 when no account is logged in.
		# Keep the account details on the node and check for explicit confirmation.
		anytype_status_rc=0
		anytype_status="$(timeout 10 anytype --json auth status </dev/null 2>/dev/null)" || anytype_status_rc=$?
		if [[ "$anytype_status_rc" == 0 || "$anytype_status_rc" == 2 ]] &&
			jq -es 'length == 1 and .[0].result.account.authenticated == false' <<<"$anytype_status" >/dev/null 2>&1; then
			emit TODO "Anytype: no account logged in; see \"Anytype bot setup\" in keel/README.md"
		else
			emit FAIL "anytype: not listening on 127.0.0.1:$anytype_port"
		fi
	fi

	# Check file existence only; never read or print API keys from anytype.yaml.
	if [[ -f "$HOME/.config/capstan/anytype.yaml" ]]; then
		emit DONE "Anytype: ~/.config/capstan/anytype.yaml present"
	else
		emit TODO "Anytype: log in with the node's bot account, join the Space, and write ~/.config/capstan/anytype.yaml (see \"Anytype bot setup\" in keel/README.md)"
	fi
fi

# 9. Capstan's backends.yaml (when keel.yaml sets capstan_backends)
if [[ -n "$capstan_backends" ]]; then
	backends_file="$HOME/.config/capstan/backends.yaml"
	# The expected mapping arrives as JSON; the file is read the way
	# capstan-ticket reads it, with python3 and PyYAML.
	backends="$(python3 -c '
import json, sys

try:
    import yaml
except ImportError:
    print("no-yaml")
    sys.exit()
try:
    with open(sys.argv[1]) as handle:
        config = yaml.safe_load(handle) or {}
except OSError:
    print("missing")
    sys.exit()
except yaml.YAMLError:
    print("invalid")
    sys.exit()
repos = config.get("repos") if isinstance(config, dict) else None
if not isinstance(repos, dict):
    print("invalid")
    sys.exit()
if sorted(repos) != sorted(json.loads(sys.argv[2])):
    print("differ")
    sys.exit()
print("match", len(repos))
' "$backends_file" "$capstan_backends" </dev/null 2>/dev/null || true)"
	if [[ "$backends" == "match "* ]]; then
		backends_count="${backends#match }"
		backends_noun="repositories"
		[[ "$backends_count" == 1 ]] && backends_noun="repository"
		emit OK "capstan backends.yaml: $backends_count $backends_noun"
	else
		case "$backends" in
		missing)
			backends_detail="~/.config/capstan/backends.yaml missing; run \`keel configure\`" ;;
		differ)
			backends_detail="repositories do not match keel.yaml; run \`keel configure\`" ;;
		invalid)
			backends_detail="not valid YAML or has no repos: mapping" ;;
		no-yaml)
			backends_detail="python3 has no PyYAML module" ;;
		*)
			backends_detail="unreadable" ;;
		esac
		emit FAIL "capstan backends.yaml: $backends_detail"
	fi
fi

# 9b. Capstan's self.yaml on the primary host (when Capstan and Paseo are enabled)
if [[ "$node_role" == "primary" && "$enable_capstan" == "true" && "$enable_paseo" == "true" ]]; then
	self_tags_file="$HOME/.config/capstan/self.yaml"
	self_python="python3"
	if [[ -x "$HOME/.local/state/capstan/tools/bin/python3" ]]; then
		self_python="$HOME/.local/state/capstan/tools/bin/python3"
	fi
	self_tags_result="$("$self_python" -c '
import sys

def parse_simple_yaml(text):
    data = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            return None
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if not key:
            return None
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("\"", "\x27"):
            val = val[1:-1]
        data[key] = val
    return data

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        raw = handle.read()
except OSError:
    print("FAIL\t~/.config/capstan/self.yaml missing; run `keel configure`")
    sys.exit()

try:
    import yaml
except ImportError:
    data = parse_simple_yaml(raw)
    if data is None:
        print("FAIL\tnot valid YAML")
        sys.exit()
else:
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        print("FAIL\tnot valid YAML")
        sys.exit()

if not isinstance(data, dict):
    print("FAIL\tnot a YAML mapping")
    sys.exit()

tags = {str(k): str(v) for k, v in data.items() if v is not None}
known_oses = ("linux", "macos")
problems = []
if tags.get("os") not in known_oses:
    problems.append("os must be one of " + ", ".join(known_oses))
reserve_for = tags.get("reserve_for")
if reserve_for and reserve_for not in known_oses:
    problems.append("reserve_for must be empty or one of " + ", ".join(known_oses))
max_heavy = tags.get("max_heavy", "")
if not max_heavy.isdigit():
    problems.append("max_heavy must be a whole number")
if problems:
    print("FAIL\t" + "; ".join(problems))
    sys.exit()

parts = ["os=" + tags["os"]]
if tags.get("arch"):
    parts.append("arch=" + tags["arch"])
parts.append("max_heavy=" + max_heavy)
print("OK\t" + ", ".join(parts))
' "$self_tags_file" </dev/null 2>/dev/null || true)"
	if [[ "$self_tags_result" == OK$'\t'* ]]; then
		emit OK "capstan self.yaml: ${self_tags_result#OK$'\t'}"
	elif [[ "$self_tags_result" == FAIL$'\t'* ]]; then
		emit FAIL "capstan self.yaml: ${self_tags_result#FAIL$'\t'}"
	else
		emit FAIL "capstan self.yaml: unreadable"
	fi
fi

# 10. agentfiles checkout, instruction links, node.md, and optional pull timer
af_errors=()
checkout="$HOME/projects/github.com/w3irdrobot/agentfiles"
if [[ ! -d "$checkout/.git" ]]; then
	af_errors+=("checkout missing at ~/projects/github.com/w3irdrobot/agentfiles")
fi
expected_inst="$(readlink -f "$checkout/instructions/AGENTS.md" 2>/dev/null || true)"
check_links=("$HOME/.agents/AGENTS.md")
if [[ "$enable_claude" == "true" ]]; then
	check_links+=("$HOME/.claude/CLAUDE.md")
fi
if [[ "$enable_codex" == "true" ]]; then
	check_links+=("$HOME/.codex/AGENTS.md")
fi
if [[ "$enable_agy" == "true" ]]; then
	check_links+=("$HOME/.gemini/config/AGENTS.md")
fi
for link_path in "${check_links[@]}"; do
	link_target="$(readlink -f "$link_path" 2>/dev/null || true)"
	# readlink -f still resolves a link whose final target is missing, so
	# -e checks that the target exists.
	if [[ ! -L "$link_path" || ! -e "$link_path" ]] || [[ -z "$expected_inst" ]] ||
		[[ "$link_target" != "$expected_inst" ]]; then
		af_errors+=("link invalid: ${link_path/#$HOME/\~}")
	fi
done
if [[ ! -f "$HOME/.config/agent-config/node.md" ]]; then
	af_errors+=("~/.config/agent-config/node.md missing")
fi
if [[ "$enable_pull_timer" == "true" ]]; then
	if ! systemctl --user is-enabled --quiet keel-agentfiles-sync.timer 2>/dev/null ||
		! systemctl --user is-active --quiet keel-agentfiles-sync.timer 2>/dev/null; then
		af_errors+=("keel-agentfiles-sync.timer not enabled and active")
	fi
fi
if ((${#af_errors[@]} == 0)); then
	if [[ "$enable_pull_timer" == "true" ]]; then
		emit OK "agentfiles checkout, links, node.md, keel-agentfiles-sync.timer active"
	else
		emit OK "agentfiles checkout, links, node.md"
	fi
else
	emit FAIL "agentfiles: $(join_by '; ' "${af_errors[@]}")"
fi

# 11. GUI desktop (opt-in)
if [[ "$enable_gui" == "true" ]]; then
	for gui_unit in keel-gui-display.service keel-gui-session.service keel-gui-cua.service; do
		if systemctl --user is-active --quiet "$gui_unit" 2>/dev/null; then
			emit OK "$gui_unit active"
		else
			emit FAIL "$gui_unit not active"
		fi
	done

	if ! gui_env="$(keel-gui-env 2>/dev/null)"; then
		emit FAIL "gui: keel-gui-env missing or failed; run \`keel configure\`"
	else
		# A subshell keeps the desktop's environment to these checks, which
		# then see the display and bus an agent would.
		(
			eval "$gui_env"

			gui_size="$(xdpyinfo -display "$DISPLAY" 2>/dev/null |
				awk '$1 == "dimensions:" { print $2; exit }' || true)"
			if [[ "$gui_size" == 1920x1080 ]]; then
				emit OK "gui: display $DISPLAY is $gui_size"
			elif [[ -z "$gui_size" ]]; then
				emit FAIL "gui: display $DISPLAY not answering"
			else
				emit FAIL "gui: display $DISPLAY is $gui_size, not 1920x1080"
			fi

			# deviceType precedes deviceName in each device's summary.
			gui_vulkan_device="$(timeout 30 vulkaninfo --summary 2>/dev/null |
				awk '$1 == "deviceType" { cpu = ($3 == "PHYSICAL_DEVICE_TYPE_CPU") }
					$1 == "deviceName" && cpu { sub(/^[^=]*= /, ""); print; exit }' || true)"
			if [[ -n "$gui_vulkan_device" ]]; then
				emit OK "gui: Vulkan CPU device $gui_vulkan_device"
			else
				emit FAIL "gui: vulkaninfo lists no CPU (lavapipe) device"
			fi

			# The registry lives on the accessibility bus, whose address the
			# session bus hands out.
			a11y_reply="$(busctl --user --timeout=10 call org.a11y.Bus /org/a11y/bus \
				org.a11y.Bus GetAddress 2>/dev/null || true)"
			a11y_address="${a11y_reply#s \"}"
			a11y_address="${a11y_address%\"}"
			if [[ -n "$a11y_reply" ]] &&
				busctl --address="$a11y_address" --timeout=10 call org.a11y.atspi.Registry \
					/org/a11y/atspi/accessible/root org.freedesktop.DBus.Peer Ping >/dev/null 2>&1; then
				emit OK "gui: AT-SPI registry answering on the session bus"
			else
				emit FAIL "gui: AT-SPI registry not answering on the session bus"
			fi

			# CUA Driver: the pinned CLI agents drive the desktop with, and a
			# real screenshot through its daemon (D-089).
			if ! gui_cua_version="$(cua-driver --version 2>/dev/null)"; then
				emit FAIL "gui: cua-driver missing; run \`keel configure\`"
			else
				emit OK "gui: $gui_cua_version"

				gui_shot="$(mktemp "${TMPDIR:-/tmp}/keel-gui-verify.XXXXXX.png")"
				if cua-driver call get_desktop_state --screenshot-out-file "$gui_shot" '{}' \
					>/dev/null 2>&1 && [[ -s "$gui_shot" ]]; then
					# PNG IHDR: bytes 16-23 are the big-endian width and height.
					gui_shot_pixels="$(od -An -tu4 -j16 -N8 --endian=big "$gui_shot" |
						awk '{ print $1 "x" $2 }')"
					if [[ "$gui_shot_pixels" == "1920x1080" ]]; then
						emit OK "gui: cua-driver screenshot is $gui_shot_pixels"
					else
						emit FAIL "gui: cua-driver screenshot is $gui_shot_pixels, not 1920x1080"
					fi
				else
					emit FAIL "gui: cua-driver screenshot failed; run \`cua-driver doctor\`"
				fi
				rm -f -- "$gui_shot"
			fi

			# RPM Fusion's ffmpeg: cua-driver 0.76.7 hard-codes libx264 for
			# `recording start --video`, and Fedora's ffmpeg-free leaves that
			# encoder out (D-093).
			gui_ffmpeg_encoders="$(ffmpeg -hide_banner -encoders 2>/dev/null || true)"
			if grep -q libx264 <<<"$gui_ffmpeg_encoders"; then
				emit OK "gui: ffmpeg has the libx264 encoder"
			else
				emit FAIL "gui: ffmpeg lacks libx264; cua-driver recording needs RPM Fusion's ffmpeg; run \`keel configure\`"
			fi
		)
	fi
fi

# 12. Playwright system libraries (opt-in)
if [[ "$enable_playwright" == "true" ]]; then
	# The role's package list, passed in from verify_one_node; rpm -q names
	# must match the packages dnf installs.
	read -ra playwright_pkgs <<<"$playwright_packages"
	missing_playwright=()
	for playwright_pkg in "${playwright_pkgs[@]}"; do
		if ! rpm -q "$playwright_pkg" >/dev/null 2>&1; then
			missing_playwright+=("$playwright_pkg")
		fi
	done
	if ((${#missing_playwright[@]} == 0)); then
		emit OK "playwright: all ${#playwright_pkgs[@]} browser runtime packages installed"
	else
		emit FAIL "playwright: missing $(join_by ', ' "${missing_playwright[@]}"); run \`keel configure\`"
	fi
fi

# 13. GNOME Keyring
keyring_errors=()
keyring_service_active=false
if ! command -v gnome-keyring-daemon >/dev/null 2>&1; then
	keyring_errors+=("gnome-keyring-daemon missing")
fi
if ! command -v secret-tool >/dev/null 2>&1; then
	keyring_errors+=("secret-tool missing")
fi
if [[ ! -x "$HOME/.local/bin/keel-keyring-unlock" ]]; then
	keyring_errors+=("~/.local/bin/keel-keyring-unlock missing")
fi
keyring_dbus_override="$HOME/.local/share/dbus-1/services/org.freedesktop.secrets.service"
if [[ ! -r "$keyring_dbus_override" ]] ||
	! grep -Eq '^[[:space:]]*SystemdService=gnome-keyring-daemon\.service[[:space:]]*$' "$keyring_dbus_override"; then
	keyring_errors+=("org.freedesktop.secrets D-Bus systemd override missing")
fi
if [[ ! -L "$HOME/.config/systemd/user/default.target.wants/gnome-keyring-daemon.service" ]]; then
	keyring_errors+=("default.target.wants/gnome-keyring-daemon.service link missing")
fi
if ! systemctl --user is-active --quiet gnome-keyring-daemon.socket 2>/dev/null; then
	keyring_errors+=("gnome-keyring-daemon.socket not active")
fi
if systemctl --user is-active --quiet gnome-keyring-daemon.service 2>/dev/null; then
	keyring_service_active=true
else
	keyring_errors+=("gnome-keyring-daemon.service not active")
fi
if ((${#keyring_errors[@]} == 0)); then
	emit OK "keyring: gnome-keyring-daemon active, secret-tool and keel-keyring-unlock installed"
else
	emit FAIL "keyring: $(join_by '; ' "${keyring_errors[@]}"); run \`keel configure\`"
fi
if [[ "$keyring_service_active" == true ]]; then
	keyring_locked="$(busctl --user --timeout=10 get-property org.freedesktop.secrets \
		/org/freedesktop/secrets/aliases/default org.freedesktop.Secret.Collection Locked 2>/dev/null || true)"
	if [[ "$keyring_locked" == "b false" ]]; then
		emit DONE "Keyring: unlocked"
	elif [[ "$keyring_locked" == "b true" ]]; then
		emit TODO "Keyring: locked; ssh to node and run \`keel-keyring-unlock\`"
	else
		emit TODO "Keyring: locked or not initialized; ssh to node and run \`keel-keyring-unlock\`"
	fi
fi

# 14. vim
if ! command -v vim >/dev/null 2>&1; then
	emit FAIL "vim: vim missing; run \`keel configure\`"
else
	vim_version=""
	if vim_output="$(vim --version </dev/null 2>/dev/null)"; then
		vim_version="${vim_output%%$'\n'*}"
	fi
	if [[ -n "$vim_version" ]]; then
		emit OK "vim: $vim_version"
	else
		emit FAIL "vim: vim --version failed; run \`keel configure\`"
	fi
fi
EOF
	)"; then
		printf '  [fail] ssh %s@%s failed\n' "$exec_user" "$address"
		verify_node_failed=true
		return
	fi

	verify_parse_probe_output "$output"
	if [[ "$verify_probe_had_result" != true ]]; then
		printf '  [fail] user probe on %s returned no check results\n' "$address"
		verify_node_failed=true
	fi
}

# Hindsight checks for a node with hindsight: true. On the primary they cover
# the Hindsight services (Quadlets plus host maple-agent proxy when enabled),
# the private state files, and /health; on every Hindsight node they cover the
# pinned client, coding-agent.json, harness wiring, and an authenticated
# request. The API token is read from coding-agent.json inside Python and never
# printed or put in argv.
verify_run_hindsight_probe() {
	local address="$1" exec_user="$2" node_role="$3" primary_ip="$4"
	local enable_maple_proxy="$5" enable_claude="$6" enable_codex="$7"
	local enable_agy="$8" pinned_version="$9"
	local remote_cmd output="" argument

	verify_load_ssh_options "$exec_user"
	remote_cmd="bash -s --"
	for argument in "$node_role" "$primary_ip" "$enable_maple_proxy" \
		"$enable_claude" "$enable_codex" "$enable_agy" "$pinned_version"; do
		remote_cmd+=" $(verify_shell_quote "$argument")"
	done

	# $remote_cmd is built client-side with every argument single-quoted.
	# shellcheck disable=SC2029
	if ! output="$(
		ssh "${verify_ssh_options[@]}" "$exec_user@$address" "$remote_cmd" <<'EOF'
set -u

node_role="$1"
primary_ip="$2"
enable_maple_proxy="$3"
enable_claude="$4"
enable_codex="$5"
enable_agy="$6"
pinned_version="$7"
port=8888
proxy_port=8889

case ":${PATH:-}:" in
*":$HOME/.local/bin:"*) ;;
*)
	PATH="$HOME/.local/bin${PATH:+:$PATH}"
	export PATH
	;;
esac

emit() {
	printf '%s\t%s\n' "$1" "$2"
}

join_by() {
	local sep="$1" out="$2" item
	shift 2
	for item in "$@"; do
		out+="$sep$item"
	done
	printf '%s' "$out"
}

# `health <url>` or `client <coding-agent.json> <apiUrl>`; prints probe lines.
read -r -d '' hindsight_py <<'PY'
import json, os, stat, sys, urllib.error, urllib.request

def emit(kind, detail):
    print(f"{kind}\t{detail}")

def get(url, token=None):
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return str(response.status)
    except urllib.error.HTTPError as error:
        return str(error.code)
    except (urllib.error.URLError, OSError):
        return "no response"

if sys.argv[1] == "health":
    print(get(sys.argv[2] + "/health"))
    sys.exit()

path, api_url = sys.argv[2], sys.argv[3]
try:
    mode = stat.S_IMODE(os.stat(path).st_mode)
    with open(path) as handle:
        config = json.load(handle)
except (OSError, ValueError):
    emit("FAIL", "hindsight client: ~/.hindsight/coding-agent.json is missing or not JSON; run `keel configure`")
    sys.exit()
if not isinstance(config, dict):
    config = {}
token = config.get("apiToken")
problems = []
if mode != 0o600:
    problems.append(f"mode is {mode:04o}, not 0600")
if config.get("serverMode") != "self-hosted":
    problems.append('serverMode is not "self-hosted"')
if config.get("apiUrl") != api_url:
    problems.append(f"apiUrl is not {api_url}")
if config.get("autoUpdate") is not False:
    problems.append("autoUpdate is not false")
if not isinstance(token, str) or not token:
    problems.append("apiToken is missing")
if problems:
    emit("FAIL", "hindsight client: coding-agent.json: " + "; ".join(problems) + "; run `keel configure`")
    sys.exit()
emit("OK", f"hindsight client: coding-agent.json -> {api_url}")
status = get(api_url + "/v1/default/banks", token)
if status == "200":
    emit("OK", "hindsight client: authenticated GET /v1/default/banks returned 200")
else:
    emit("FAIL", f"hindsight client: authenticated GET /v1/default/banks returned {status}")
PY

if [[ -z "$primary_ip" && "$node_role" == "primary" ]]; then
	primary_ip="$(tailscale ip -4 </dev/null 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$primary_ip" ]]; then
	emit FAIL "hindsight: the primary's Tailscale IPv4 is unavailable"
	exit 0
fi
api_url="http://$primary_ip:$port"

if [[ "$node_role" == "primary" ]]; then
	server_units=(keel-hindsight-db)
	if [[ "$enable_maple_proxy" == "true" ]]; then
		server_units+=(keel-hindsight-maple-proxy)
	fi
	server_units+=(keel-hindsight)
	inactive_units=()
	for unit in "${server_units[@]}"; do
		if ! systemctl --user is-active --quiet "$unit.service" 2>/dev/null; then
			inactive_units+=("$unit.service")
		fi
	done
	if ((${#inactive_units[@]} == 0)); then
		emit OK "hindsight server: $(join_by ', ' "${server_units[@]}") active"
	else
		emit FAIL "hindsight server: not active: $(join_by ', ' "${inactive_units[@]}")"
	fi

	# Only names and modes are read; the values stay on the node.
	state_dir="$HOME/.local/state/keel/hindsight"
	bad_files=()
	for file in db-password api-token db.env server.env; do
		if [[ ! -f "$state_dir/$file" || "$(stat -c %a "$state_dir/$file" 2>/dev/null)" != "600" ]]; then
			bad_files+=("$file")
		fi
	done
	if ((${#bad_files[@]} == 0)); then
		emit OK "hindsight server: state files are 0600"
	else
		emit FAIL "hindsight server: missing or not 0600 in ~/.local/state/keel/hindsight: $(join_by ', ' "${bad_files[@]}")"
	fi

	health="$(python3 -I -c "$hindsight_py" health "$api_url" </dev/null 2>/dev/null || true)"
	if [[ "$health" == "200" ]]; then
		emit OK "hindsight server: $api_url/health returned 200"
	else
		emit FAIL "hindsight server: $api_url/health returned ${health:-nothing}"
	fi

	if [[ "$enable_maple_proxy" == "true" ]]; then
		proxy_url="http://127.0.0.1:$proxy_port"
		proxy_health="$(python3 -I -c "$hindsight_py" health "$proxy_url" </dev/null 2>/dev/null || true)"
		if [[ "$proxy_health" == "200" ]]; then
			emit OK "hindsight server: $proxy_url/health returned 200"
		else
			emit FAIL "hindsight server: $proxy_url/health returned ${proxy_health:-nothing}"
		fi
	fi
fi

if [[ -x "$HOME/.local/bin/node" ]] && node -e "require('node:sqlite')" </dev/null >/dev/null 2>&1; then
	emit OK "hindsight client: node has node:sqlite"
else
	emit FAIL "hindsight client: ~/.local/bin/node is missing or lacks node:sqlite; run \`keel configure\`"
fi

installed_package="$HOME/.local/share/hindsight/versions/$pinned_version/node_modules/@vectorize-io/hindsight-coding-agents/package.json"
installed_version="$(jq -r '.version // empty' "$installed_package" 2>/dev/null || true)"
launcher="$HOME/.local/bin/hindsight-coding-agents"
if [[ "$installed_version" == "$pinned_version" && -x "$launcher" ]] &&
	grep -qF "/versions/$pinned_version/" "$launcher"; then
	emit OK "hindsight client: hindsight-coding-agents $pinned_version"
else
	emit FAIL "hindsight client: hindsight-coding-agents $pinned_version is not installed and linked; run \`keel configure\`"
fi

python3 -I -c "$hindsight_py" client "$HOME/.hindsight/coding-agent.json" "$api_url" </dev/null 2>/dev/null ||
	emit FAIL "hindsight client: couldn't check coding-agent.json"

file_mentions_hindsight() {
	grep -qs hindsight "$1"
}
mcp_name="$(jq -r '.mcpServerName | strings | select(test("^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"))' \
	"$HOME/.hindsight/coding-agent.json" 2>/dev/null || true)"
mcp_name="${mcp_name:-hindsight}"
wired=() unwired=()
if [[ "$enable_claude" == "true" ]]; then
	if file_mentions_hindsight "$HOME/.claude/settings.json" &&
		[[ -d "$HOME/.claude/skills/hindsight-coding-agent" ]] &&
		jq -e --arg name "$mcp_name" '
			.mcpServers[$name].args[0] | strings |
			test("(^|/)(coding-agents|hindsight-coding-agents)/dist/mcp-server\\.js$")
		' "$HOME/.claude.json" >/dev/null 2>&1; then
		wired+=(claude-code)
	else
		unwired+=(claude-code)
	fi
fi
if [[ "$enable_codex" == "true" ]]; then
	if file_mentions_hindsight "$HOME/.codex/hooks.json" &&
		python3 -I -c '
import sys, tomllib
with open(sys.argv[1], "rb") as handle:
    servers = tomllib.load(handle).get("mcp_servers")
registered = isinstance(servers, dict) and isinstance(servers.get(sys.argv[2]), dict)
sys.exit(0 if registered else 1)
' "$HOME/.codex/config.toml" "$mcp_name" </dev/null 2>/dev/null; then
		wired+=(codex)
	else
		unwired+=(codex)
	fi
fi
if [[ "$enable_agy" == "true" ]]; then
	if file_mentions_hindsight "$HOME/.gemini/config/hooks.json" &&
		file_mentions_hindsight "$HOME/.gemini/config/mcp_config.json"; then
		wired+=(antigravity-cli)
	else
		unwired+=(antigravity-cli)
	fi
fi
if ((${#unwired[@]} > 0)); then
	emit FAIL "hindsight client: harnesses not wired: $(join_by ', ' "${unwired[@]}"); run \`keel configure\`"
elif ((${#wired[@]} > 0)); then
	emit OK "hindsight client: harnesses wired: $(join_by ', ' "${wired[@]}")"
fi
EOF
	)"; then
		printf '  [fail] ssh %s@%s failed for the Hindsight checks\n' "$exec_user" "$address"
		verify_node_failed=true
		return
	fi

	verify_parse_probe_output "$output"
	if [[ "$verify_probe_had_result" != true ]]; then
		printf '  [fail] Hindsight probe on %s returned no check results\n' "$address"
		verify_node_failed=true
	fi
}

verify_print_checklist() {
	local target="$1" line
	if ((verify_checklist_count == 0)); then
		return
	fi
	printf '\nManual checklist for %s:\n' "$target"
	for line in "${verify_checklist_lines[@]}"; do
		printf '%s\n' "$line"
	done
}

verify_one_node() {
	local target="$1" address="$2" nodes_json="$3" hostvars_json="$4"
	local exec_user node_role
	local enable_podman enable_kache enable_kache_remote kache_remote_prefix
	local git_name git_email
	local enable_git_signing enable_claude enable_codex enable_agy enable_pull_timer enable_maple
	local enable_paseo enable_anytype enable_capstan capstan_backends enable_gui enable_playwright
	local enable_hindsight enable_hindsight_maple_proxy primary_node primary_ip=""

	exec_user="$(verify_node_field "$nodes_json" "$target" exec_user)"
	node_role="$(verify_hostvar "$hostvars_json" "$target" keel_node_role)"
	enable_podman="$(verify_hostvar "$hostvars_json" "$target" keel_enable_podman)"
	enable_kache="$(verify_hostvar "$hostvars_json" "$target" keel_enable_kache)"
	enable_kache_remote="$(verify_hostvar "$hostvars_json" "$target" keel_enable_kache_remote)"
	kache_remote_prefix="$(verify_hostvar "$hostvars_json" "$target" keel_kache_remote_prefix)"
	git_name="$(verify_hostvar "$hostvars_json" "$target" keel_git_name)"
	git_email="$(verify_hostvar "$hostvars_json" "$target" keel_git_email)"
	enable_git_signing="$(verify_hostvar "$hostvars_json" "$target" keel_enable_git_signing)"
	enable_claude="$(verify_hostvar "$hostvars_json" "$target" keel_enable_claude)"
	enable_codex="$(verify_hostvar "$hostvars_json" "$target" keel_enable_codex)"
	enable_agy="$(verify_hostvar "$hostvars_json" "$target" keel_enable_agy)"
	enable_pull_timer="$(verify_hostvar "$hostvars_json" "$target" keel_enable_agentfiles_pull_timer)"
	enable_maple="$(verify_hostvar "$hostvars_json" "$target" keel_enable_maple)"
	enable_paseo="$(verify_hostvar "$hostvars_json" "$target" keel_enable_paseo)"
	enable_anytype="$(verify_hostvar "$hostvars_json" "$target" keel_enable_anytype)"
	enable_capstan="$(verify_hostvar "$hostvars_json" "$target" keel_enable_capstan)"
	capstan_backends="$(verify_hostvar "$hostvars_json" "$target" keel_capstan_backends)"
	enable_gui="$(verify_hostvar "$hostvars_json" "$target" keel_enable_gui)"
	enable_playwright="$(verify_hostvar "$hostvars_json" "$target" keel_enable_playwright)"
	enable_hindsight="$(verify_hostvar "$hostvars_json" "$target" keel_enable_hindsight)"
	enable_hindsight_maple_proxy="$(verify_hostvar "$hostvars_json" "$target" keel_enable_hindsight_maple_proxy)"
	primary_node="$(verify_hostvar "$hostvars_json" "$target" keel_primary_node)"

	verify_node_failed=false
	verify_checklist_lines=()
	verify_checklist_count=0

	printf 'keel verify: %s [%s] (%s)\n' "$target" "$node_role" "$address"
	verify_run_root_probe "$address" "$exec_user"
	verify_run_keys_probe "$address" "$exec_user" \
		"$verify_root_keys" "$verify_agent_keys"
	verify_run_exec_probe "$address" "$exec_user" \
		"$enable_podman" "$enable_kache" "$git_name" "$git_email" \
		"$enable_git_signing" "$enable_claude" "$enable_codex" \
		"$enable_agy" "$enable_pull_timer" "$enable_maple" "$enable_paseo" \
		"$enable_anytype" "$capstan_backends" "$target" "$enable_gui" \
		"$enable_playwright" "$verify_playwright_packages" \
		"$enable_kache_remote" "$kache_remote_prefix" \
		"$verify_kache_bucket" "$verify_kache_region" \
		"$node_role" "$enable_capstan"
	if [[ "$enable_hindsight" == "true" ]]; then
		# The primary reads its own Tailscale IPv4; other nodes compare
		# against the address this workstation sees for the primary.
		if [[ "$node_role" != "primary" ]]; then
			primary_ip="$(tailscale_peer_ip "$primary_node" || true)"
		fi
		verify_run_hindsight_probe "$address" "$exec_user" "$node_role" \
			"$primary_ip" "$enable_hindsight_maple_proxy" "$enable_claude" \
			"$enable_codex" "$enable_agy" "$verify_hindsight_version"
	fi
	verify_print_checklist "$target"
}

verify_fleet() {
	parse_args verify "$@"
	shift "$parsed_count"
	if (($# > 0)); then
		usage_error "keel verify takes no arguments after --"
	fi

	local fleet_name outputs nodes fleet_hostvars
	fleet_name="$(resolve_fleet_name "$fleet")"
	load_tf_encryption "$fleet" "$fleet_name"
	if ! outputs="$("$TOFU" "-chdir=$fleet" output -json)"; then
		die "couldn't read the tofu outputs from $fleet"
	fi
	# Nothing after the state read needs the encryption config, and Python and
	# SSH probes must never see it.
	unset TF_ENCRYPTION BWS_ACCESS_TOKEN

	nodes="$(verify_extract_nodes "$outputs")"
	verify_validate_nodes "$nodes"
	verify_read_kache_bucket "$outputs"
	if ! fleet_hostvars="$("$PYTHON" "$(agentfiles_root)/keel/lib/fleet_config.py" \
		--fleet "$fleet" --fleet-name "$fleet_name" <<<"$nodes")"; then
		die "couldn't build the fleet configuration from $fleet/keel.yaml"
	fi
	if ! verify_playwright_packages="$(verify_playwright_package_list)"; then
		die "couldn't read the playwright package list from the playwright role"
	fi
	if ! verify_hindsight_version="$("$JQ" -er \
		'.dependencies["@vectorize-io/hindsight-coding-agents"] | strings' \
		"$(agentfiles_root)/keel/ansible/roles/hindsight_client/files/hindsight/package.json")"; then
		die "couldn't read the pinned Hindsight version from the hindsight_client role"
	fi
	verify_select_targets "$nodes"
	verify_validate_targets "$nodes"
	verify_resolve_targets "$nodes"

	# The expected key lines come from the same validated read `keel configure`
	# ships to Ansible, so a fleet without valid keys stops verify too.
	verify_root_keys="$(fleet_public_keys root)"
	verify_agent_keys="$(fleet_public_keys agent)"

	local index overall_failed=false
	for ((index = 0; index < ${#verify_target_nodes[@]}; index++)); do
		if ((index > 0)); then
			printf '\n'
		fi
		verify_one_node \
			"${verify_target_nodes[$index]}" \
			"${verify_target_addresses[$index]}" \
			"$nodes" \
			"$fleet_hostvars"
		if [[ "$verify_node_failed" == true ]]; then
			overall_failed=true
		fi
	done

	if [[ "$overall_failed" == true ]]; then
		exit 1
	fi
}
