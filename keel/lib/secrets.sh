# shellcheck shell=bash
# Workstation secrets for keel, sourced by keel/bin/keel: each fleet's
# Bitwarden Secrets Manager access token, encrypted to a YubiKey with age, and
# the age-plugin-yubikey identity stub that decrypts it.
#
# A token or passphrase must never reach the disk, a command line, or the
# DEBUG=1 xtrace. Secrets go to child processes over pipes or in their
# environment, and code that holds one runs with xtrace off. Here-strings are
# avoided for secrets because Bash may back them with a temporary file.

# keel/bin/keel defines the tool paths, die, and the onboard options that
# parse_args fills in.
# shellcheck disable=SC2154

STATE_DIR="${KEEL_STATE_DIR:-$HOME/.local/state/keel}"
STATE_PASSPHRASE_KEY="tofu_state_passphrase"
MIN_STATE_PASSPHRASE_LENGTH=16

# Keel's bws config, byte-for-byte what `bws config server-base ...` and
# `bws config state-opt-out true ...` write for the default profile. It pins
# the Bitwarden US cloud and turns off bws's state cache, so bws never writes
# to ~/.config/bws/state. It holds no secrets.
BWS_CONFIG_CONTENT='[profiles.default]
server_base = "https://vault.bitwarden.com"
state_opt_out = "true"
'

# Filled in by load_yubikey_identities, one entry per hybrid identity on a connected
# YubiKey: the comment block and AGE-PLUGIN-YUBIKEY line as the plugin printed
# them, the recipient from that block, and a label for prompts.
yubikey_identities=()
yubikey_recipients=()
yubikey_labels=()

# Filled in by choose_yubikey_identity.
selected_identity=""
selected_recipient=""

# Filled in by read_bws_token.
bws_token=""

# Filled in by load_fleet_secrets: bws secret list's JSON, held in memory
# only, never exported or written.
fleet_secrets_json=""

# The private directory onboarding encrypts and checks the token in.
onboard_work_dir=""

fleet_token_file() {
	printf '%s/tokens/%s.age' "$STATE_DIR" "$1"
}

fleet_identity_file() {
	printf '%s/identities/%s.txt' "$STATE_DIR" "$1"
}

bws_config_file() {
	printf '%s/bws.toml' "$STATE_DIR"
}

# Creates the directory that holds a saved private file, private.
prepare_private_dir() {
	local dir="$1"
	(umask 077 && mkdir -p "$dir") && chmod 700 "$dir"
}

# Writes $STATE_DIR/bws.toml, creating the state directory private if needed.
# An identical file is left alone apart from its mode; anything else is
# replaced atomically. Returns non-zero when the file can't be written or
# repaired, so callers die before bws runs without its config.
ensure_bws_config() {
	local target
	target="$(bws_config_file)"

	# Callers check this function's status, which turns set -e off for its
	# body, so every failure is checked here.
	prepare_private_dir "$STATE_DIR" || return 1

	if [[ -f "$target" ]]; then
		if printf '%s' "$BWS_CONFIG_CONTENT" | cmp -s - "$target"; then
			# Only the mode may need repair; the content is not rewritten.
			chmod 600 "$target" || return 1
			return
		fi
	elif [[ -e "$target" ]]; then
		# mv would move into a directory, so a non-regular file is refused.
		return 1
	fi

	local tmp
	# mktemp creates the file 0600; the rename keeps the target atomic.
	if ! {
		tmp="$(mktemp "$STATE_DIR/.bws.toml.XXXXXX")" &&
			printf '%s' "$BWS_CONFIG_CONTENT" >"$tmp" &&
			chmod 600 "$tmp" &&
			mv -f "$tmp" "$target"
	}; then
		[[ -n "${tmp:-}" ]] && rm -f -- "$tmp"
		return 1
	fi
}

# Prints the touch confirmation after a successful decrypt, so the operator
# knows the YubiKey worked before the next step runs.
print_unlock_confirmation() {
	local fleet_name="$1"
	printf 'keel: YubiKey unlocked the token for %s\n' "$fleet_name" >&2
}

# A fleet's name picks its token and identity files. keel init writes it to
# terraform.tfvars; a fleet without one there is named after its directory.
resolve_fleet_name() {
	local dir="$1"
	local tfvars="$dir/terraform.tfvars"
	local assignment='^[[:space:]]*fleet_name[[:space:]]*='
	local quoted_value='^[[:space:]]*fleet_name[[:space:]]*=[[:space:]]*"([^"]*)"[[:space:]]*$'
	local name="" line

	if [[ ! -d "$dir" ]]; then
		die "no fleet directory at $dir"
	fi
	if [[ -f "$tfvars" ]]; then
		while IFS= read -r line || [[ -n "$line" ]]; do
			if [[ ! "$line" =~ $assignment ]]; then
				continue
			fi
			# Falling back to the directory name here could pick another
			# fleet's token, so an unreadable assignment is an error.
			if [[ ! "$line" =~ $quoted_value ]]; then
				die "can't read fleet_name from $tfvars; set it to a quoted name"
			fi
			name="${BASH_REMATCH[1]}"
			break
		done <"$tfvars"
	fi
	if [[ -z "$name" ]]; then
		name="$(default_fleet_name "$dir")"
	fi

	if ! valid_fleet_name "$name"; then
		die "invalid fleet name '$name'; use lowercase letters, digits, and '-', starting with a letter, at most 30 characters, without a trailing hyphen"
	fi
	printf '%s' "$name"
}

# Keep each --identity block intact, including the plugin's slot and type
# information. For older slots, 0.6 also prints a "Legacy recipient" comment.
# Only the primary Recipient line determines eligibility for onboarding.
load_yubikey_identities() {
	local listing line
	local block="" recipient="" serial="" name=""
	local recipient_line='^#[[:space:]]*Recipient:[[:space:]]*(age1(tagpq|tag|yubikey)1[0-9a-z]+)$'
	local serial_line='^#[[:space:]]*(Serial:.*)$'
	local name_line='^#[[:space:]]*Name:[[:space:]]*(.*)$'

	if ! listing="$("$AGE_PLUGIN_YUBIKEY" --identity)"; then
		die "age-plugin-yubikey --identity failed; is the YubiKey plugged in?"
	fi

	while IFS= read -r line; do
		if [[ -z "$line" ]]; then
			continue
		fi
		block+="$line"$'\n'
		if [[ "$line" =~ $recipient_line ]]; then
			recipient="${BASH_REMATCH[1]}"
		elif [[ "$line" =~ $serial_line ]]; then
			serial="${BASH_REMATCH[1]}"
		elif [[ "$line" =~ $name_line ]]; then
			name="${BASH_REMATCH[1]}"
		elif [[ "$line" == AGE-PLUGIN-YUBIKEY-* ]]; then
			if [[ -z "$recipient" ]]; then
				die "age-plugin-yubikey printed an identity without a recipient"
			fi
			if [[ "$recipient" == age1tagpq1* ]]; then
				yubikey_identities+=("$block")
				yubikey_recipients+=("$recipient")
				yubikey_labels+=("$name ($serial) [hybrid PQ]")
			else
				printf 'keel: skipping %s (%s) [non-PQ, decrypt only]\n' "$name" "$serial" >&2
			fi
			block=""
			recipient=""
			serial=""
			name=""
		fi
	done <<<"$listing"
}

select_yubikey_identity() {
	local index="$1"
	selected_identity="${yubikey_identities[$index]}"
	selected_recipient="${yubikey_recipients[$index]}"
}

choose_yubikey_identity() {
	local count="${#yubikey_identities[@]}" index choice

	if [[ -n "$onboard_recipient" && "$onboard_recipient" != age1tagpq1* ]]; then
		die "onboarding requires a hybrid PQ YubiKey recipient (age1tagpq1...)"
	fi
	if ((count == 0)); then
		die "no hybrid PQ identity on a connected YubiKey; use age-plugin-yubikey 0.6.0 or newer to create one in a free slot: $AGE_PLUGIN_YUBIKEY --generate --type tagpq --name keel"
	fi

	if [[ -n "$onboard_recipient" ]]; then
		for ((index = 0; index < count; index++)); do
			if [[ "${yubikey_recipients[$index]}" == "$onboard_recipient" ]]; then
				select_yubikey_identity "$index"
				return
			fi
		done
		die "no connected YubiKey has the recipient specified by --recipient"
	fi

	if ((count == 1)); then
		select_yubikey_identity 0
		printf 'keel: using YubiKey identity %s\n' "${yubikey_labels[0]}" >&2
		return
	fi

	if [[ ! -t 0 ]]; then
		die "$count hybrid PQ YubiKey identities are connected; pick one with --recipient <age1tagpq1...>"
	fi
	printf 'YubiKey identities from age-plugin-yubikey --identity:\n' >&2
	for ((index = 0; index < count; index++)); do
		# A full hybrid public key is about 2,000 characters long.
		printf '  %d) %s %.18s...\n' "$((index + 1))" "${yubikey_labels[$index]}" \
			"${yubikey_recipients[$index]}" >&2
	done
	while true; do
		if ! read -r -p "YubiKey identity: " choice; then
			die "couldn't read the YubiKey identity choice"
		fi
		if [[ "$choice" =~ ^[0-9]+$ ]] && ((10#$choice >= 1 && 10#$choice <= count)); then
			select_yubikey_identity "$((10#$choice - 1))"
			return
		fi
		printf 'keel: choose a number from 1 to %d\n' "$count" >&2
	done
}

# Every function that holds a token or passphrase calls this first. xtrace
# stays off for the rest of the run, so DEBUG=1 never expands a secret.
hide_secrets_from_xtrace() {
	{ set +x; } 2>/dev/null
}

# Reads the token into bws_token. There is deliberately no option that takes
# the token itself, since a command line shows up in ps and shell history.
read_bws_token() {
	local fleet_name="$1"
	hide_secrets_from_xtrace

	if [[ "$onboard_token_stdin" == true ]]; then
		IFS= read -r bws_token || true
	elif [[ -t 0 ]]; then
		IFS= read -rs -p "Bitwarden Secrets Manager access token for $fleet_name: " bws_token || true
		printf '\n' >&2
	else
		die "no terminal to read the access token from; pipe it in with --token-stdin"
	fi

	bws_token="${bws_token%$'\r'}"
	if [[ -z "$bws_token" ]]; then
		die "the access token is empty"
	fi
}

# Prints why bws secret list's JSON doesn't hold a usable state passphrase, or
# nothing when it does. The passphrase itself never leaves jq.
state_passphrase_problem() {
	hide_secrets_from_xtrace
	local secrets_json="$1"

	# $key and $min are jq variables, bound with --arg and --argjson.
	# shellcheck disable=SC2016
	printf '%s' "$secrets_json" | "$JQ" -r \
		--arg key "$STATE_PASSPHRASE_KEY" \
		--argjson min "$MIN_STATE_PASSPHRASE_LENGTH" '
		[.[] | select(.key == $key)]
		| if length == 0 then "bws lists no secret named \($key)"
		  elif length > 1 then "bws lists \(length) secrets named \($key); keep one"
		  elif (.[0].value | if type == "string" then length else 0 end) < $min
		  then "\($key) is shorter than \($min) characters"
		  else empty
		  end'
}

fleet_is_onboarded() {
	local fleet_name="$1"
	[[ -f "$(fleet_token_file "$fleet_name")" && -f "$(fleet_identity_file "$fleet_name")" ]]
}

require_onboarded_fleet() {
	local fleet_name="$1"
	if ! fleet_is_onboarded "$fleet_name"; then
		die "fleet $fleet_name needs onboarding; run keel onboard for this fleet"
	fi
}

fleet_has_state() {
	local state="$1/terraform.tfstate"
	[[ -e "$state" || -L "$state" ]]
}

check_not_plaintext_state() {
	local dir="$1" state="$1/terraform.tfstate"
	if ! fleet_has_state "$dir"; then
		return
	fi
	if [[ ! -f "$state" ]] || ! "$JQ" -es '
		length == 1 and (.[0] | type == "object" and (.encrypted_data | type == "string"))
	' "$state" >/dev/null 2>&1; then
		die "$state is not encrypted OpenTofu state; plaintext state migration is unsupported"
	fi
}

# Prints bws secret list's JSON for the fleet once it holds a usable state
# passphrase. This is the run's one YubiKey touch and one Bitwarden read.
fetch_fleet_secrets() {
	hide_secrets_from_xtrace
	local fleet_name="$1"
	local token_file identity_file decrypted secrets_json problem
	token_file="$(fleet_token_file "$fleet_name")"
	identity_file="$(fleet_identity_file "$fleet_name")"

	printf 'keel: touch the YubiKey to decrypt the token for %s\n' "$fleet_name" >&2
	if ! decrypted="$("$AGE" --decrypt -i "$identity_file" "$token_file")"; then
		die "the YubiKey couldn't decrypt the token for $fleet_name"
	fi
	print_unlock_confirmation "$fleet_name"
	ensure_bws_config || die "couldn't write the bws config at $(bws_config_file)"
	if ! secrets_json="$(BWS_CONFIG_FILE="$(bws_config_file)" BWS_PROFILE=default BWS_ACCESS_TOKEN="$decrypted" "$BWS" secret list -o json 2>/dev/null)"; then
		die "bws secret list failed for $fleet_name"
	fi
	if ! problem="$(state_passphrase_problem "$secrets_json" 2>/dev/null)"; then
		die "couldn't read the secrets bws listed for $fleet_name"
	fi
	if [[ -n "$problem" ]]; then
		die "$problem"
	fi
	printf '%s' "$secrets_json"
}

build_tf_encryption() {
	hide_secrets_from_xtrace
	local passphrase_json="$1"

	# OpenTofu interprets JSON strings here as HCL templates.
	# shellcheck disable=SC2016
	printf '%s' "$passphrase_json" | "$JQ" -nc '
		(input | gsub("\\$\\{"; "$${") | gsub("%\\{"; "%%{")) as $passphrase
		| {
			key_provider: {pbkdf2: {keel: {passphrase: $passphrase}}},
			method: {aes_gcm: {keel: {keys: "key_provider.pbkdf2.keel"}}},
			state: {method: "method.aes_gcm.keel", enforced: true},
			plan: {method: "method.aes_gcm.keel", enforced: true}
		}' 2>/dev/null
}

load_tf_encryption() {
	hide_secrets_from_xtrace
	load_fleet_secrets "$@"
	clear_fleet_secrets
}

# What load_tf_encryption does, but keeps the bws listing in
# fleet_secrets_json so keel configure can read another secret from the same
# Bitwarden read once it knows it needs one. Callers clear it with
# clear_fleet_secrets before running anything else.
load_fleet_secrets() {
	hide_secrets_from_xtrace
	local dir="$1" fleet_name="${2:-}"
	local passphrase_json

	if [[ -z "$fleet_name" ]]; then
		fleet_name="$(resolve_fleet_name "$dir")"
	fi
	require_onboarded_fleet "$fleet_name"
	check_not_plaintext_state "$dir"
	unset BWS_ACCESS_TOKEN

	fleet_secrets_json="$(fetch_fleet_secrets "$fleet_name")"
	# The passphrase stays a JSON string so command substitution keeps any
	# trailing newlines in its value.
	# shellcheck disable=SC2016
	if ! passphrase_json="$(printf '%s' "$fleet_secrets_json" | "$JQ" -ec \
		--arg key "$STATE_PASSPHRASE_KEY" '.[] | select(.key == $key) | .value' 2>/dev/null)"; then
		die "couldn't read the state passphrase for $fleet_name"
	fi
	if ! TF_ENCRYPTION="$(build_tf_encryption "$passphrase_json")"; then
		die "couldn't build OpenTofu encryption config for $fleet_name"
	fi
	export TF_ENCRYPTION
}

clear_fleet_secrets() {
	fleet_secrets_json=""
}

# Prints one secret's value from fleet_secrets_json, or dies naming the key
# when Bitwarden lists none, several, or an empty one. Callers capture it in
# a variable, so the value never reaches a terminal.
fleet_secret_value() {
	hide_secrets_from_xtrace
	local key="$1" problem

	# $key is a jq variable, bound with --arg.
	# shellcheck disable=SC2016
	if ! problem="$(printf '%s' "$fleet_secrets_json" | "$JQ" -r --arg key "$key" '
		[.[] | select(.key == $key)]
		| if length == 0 then "bws lists no secret named \($key); add it in Bitwarden Secrets Manager"
		  elif length > 1 then "bws lists \(length) secrets named \($key); keep one"
		  elif (.[0].value | type != "string" or length == 0) then "\($key) is empty in Bitwarden"
		  else empty
		  end' 2>/dev/null)"; then
		die "couldn't read $key from the secrets bws listed"
	fi
	if [[ -n "$problem" ]]; then
		die "$problem"
	fi
	# shellcheck disable=SC2016
	printf '%s' "$fleet_secrets_json" | "$JQ" -j --arg key "$key" \
		'.[] | select(.key == $key) | .value'
}

remove_onboard_work_dir() {
	if [[ -n "$onboard_work_dir" ]]; then
		rm -rf -- "$onboard_work_dir"
	fi
}

# Encrypts bws_token to the selected YubiKey in a private directory, then
# proves the YubiKey decrypts it and that Bitwarden hands back a usable state
# passphrase for it. Leaves token.age and identity.txt in the directory.
encrypt_and_verify_token() {
	local work="$1" fleet_name="$2"
	local decrypted secrets_json problem
	hide_secrets_from_xtrace

	(umask 077 && printf '%s' "$selected_identity" >"$work/identity.txt")

	# Have age enforce PQ on writes. Existing tokens still use the caller's
	# decryption policy until the operator replaces them with onboard --force.
	if ! printf '%s' "$bws_token" | AGE_PQC_REQUIRED=YES "$AGE" --encrypt -r "$selected_recipient" -o "$work/token.age"; then
		die "age couldn't encrypt the token to the selected hybrid PQ YubiKey"
	fi

	printf 'keel: touch the YubiKey to check that it decrypts the token\n' >&2
	if ! decrypted="$("$AGE" --decrypt -i "$work/identity.txt" "$work/token.age")"; then
		die "the YubiKey couldn't decrypt the token; nothing was saved"
	fi
	print_unlock_confirmation "$fleet_name"

	ensure_bws_config || die "couldn't write the bws config at $(bws_config_file)"
	if ! secrets_json="$(BWS_CONFIG_FILE="$(bws_config_file)" BWS_PROFILE=default BWS_ACCESS_TOKEN="$decrypted" "$BWS" secret list -o json)"; then
		die "bws secret list failed with this token; nothing was saved"
	fi
	if ! problem="$(state_passphrase_problem "$secrets_json")"; then
		die "couldn't read the secrets bws listed; nothing was saved"
	fi
	if [[ -n "$problem" ]]; then
		die "$problem; nothing was saved"
	fi
}

# Copies a file next to its target, then renames it into place, so the target
# is never half written. The directory is made private first. Returns
# non-zero when the target can't be replaced, so callers die before
# onboarding reports success.
install_private_file() {
	local source="$1" target="$2"
	local dir staged
	dir="$(dirname "$target")"

	# Callers check this function's status, which turns set -e off for its
	# body, so every failure is checked here.
	if [[ -e "$target" && ! -f "$target" ]]; then
		# mv would move the staged file into a directory, so a non-regular
		# target is refused.
		return 1
	fi
	if ! prepare_private_dir "$dir"; then
		return 1
	fi
	# mktemp creates the staged file with mode 0600, and cp keeps that mode.
	staged="$(mktemp "$dir/.keel-XXXXXX")" || return 1
	# Remove the staged file if copying or renaming fails, so a failed
	# onboarding leaves nothing behind.
	if ! { cp "$source" "$staged" && mv -f "$staged" "$target"; }; then
		rm -f -- "$staged"
		return 1
	fi
}

# Save the token last. A key migration needs the old identity if the token
# install fails. Stage it alongside the target so rollback is just a rename.
install_onboard_files() {
	local work="$1" identity_file="$2" token_file="$3"
	local previous=""
	if [[ -f "$identity_file" ]]; then
		previous="$(mktemp "$identity_file.XXXXXX")" || return 1
		if ! cp "$identity_file" "$previous"; then
			rm -f -- "$previous"
			return 1
		fi
	fi
	if ! install_private_file "$work/identity.txt" "$identity_file"; then
		[[ -z "$previous" ]] || rm -f -- "$previous"
		return 1
	fi
	if ! install_private_file "$work/token.age" "$token_file"; then
		if [[ -n "$previous" ]]; then
			mv -f "$previous" "$identity_file" ||
				die "couldn't restore the previous identity for $token_file; it is saved at $previous"
		else
			rm -f -- "$identity_file"
		fi
		return 1
	fi
	[[ -z "$previous" ]] || rm -f -- "$previous"
}

onboard_fleet() {
	local fleet_dir="$1"
	local fleet_name token_file identity_file
	fleet_name="$(resolve_fleet_name "$fleet_dir")"
	token_file="$(fleet_token_file "$fleet_name")"
	identity_file="$(fleet_identity_file "$fleet_name")"

	if [[ -e "$token_file" && "$onboard_force" != true ]]; then
		die "fleet $fleet_name is already onboarded at $token_file; pass --force to replace it"
	fi

	load_yubikey_identities
	choose_yubikey_identity
	read_bws_token "$fleet_name"

	# mktemp -d makes the directory with mode 0700.
	onboard_work_dir="$(mktemp -d)"
	trap remove_onboard_work_dir EXIT
	encrypt_and_verify_token "$onboard_work_dir" "$fleet_name"

	# Both target directories are prepared before either file is installed,
	# so an unusable one fails the run before anything is saved.
	prepare_private_dir "$(dirname "$identity_file")"
	prepare_private_dir "$(dirname "$token_file")"
	install_onboard_files "$onboard_work_dir" "$identity_file" "$token_file" ||
		die "couldn't save the onboarding files for $fleet_name"
	printf "Saved %s's Bitwarden token, encrypted to your YubiKey, at %s\n" "$fleet_name" "$token_file"
}
