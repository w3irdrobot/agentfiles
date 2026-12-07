"""Load and validate a fleet directory: fleet.yaml plus nodes/*.yaml.

Plain data in, problems out. Nothing here touches the network, a machine, or
a secret; each problem is a string naming the file and field, like
`fleet.yaml: ssh_keys.root: malformed SSH public key`.
"""

import base64
import binascii
from pathlib import Path
import re
import struct
from typing import NamedTuple
from urllib.parse import urlsplit

import yaml

PROVIDERS = ("aws", "proxmox", "adopt")
# Providers Keel creates a machine for; adoption covers existing machines.
CREATED_PROVIDERS = ("aws", "proxmox")
TOOLS = ("codex", "claude", "agy", "maple", "paseo")
PROVIDER_TOOLS = ("codex", "claude", "agy", "maple")
NODE_KEYS = {"name", "provider", "os", "role",
             "aws", "proxmox", "adopt", "tools", "kache", "agentfiles", "git"}
# Keys a node may inherit from the fleet file's `defaults`.
DEFAULTABLE_KEYS = ("os", "role", "tools")
FLEET_KEYS = {"project_id", "secrets", "ssh_keys", "defaults", "proxmox", "git"}
PROXMOX_TOKEN_SECRET = "proxmox-api-token"
GITHUB_TOKEN_SECRET = "github-token"
# The runtime role's cache credentials, for nodes without an instance profile.
KACHE_S3_ACCESS_KEY_SECRET = "kache-s3-access-key"
KACHE_S3_SECRET_KEY_SECRET = "kache-s3-secret-key"
PROXMOX_VM_ID_MIN = 100
PROXMOX_VM_ID_MAX = 999999999
# A branch, tag, or commit name git can take as a positional argument: no
# whitespace, and no leading dash git would read as an option.
AGENTFILES_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
# Node names every provider and hostname accepts: lowercase letters,
# digits, and hyphens, at most 63 characters, starting with a letter and
# ending with a letter or digit unless the name is that single letter —
# the shape of a DNS label, the narrowest of AWS resource names, Proxmox
# VM names, and hostnames.
NODE_NAME = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
# AWS IAM role names are capped at 64 characters; aws-node names the node's
# role `${fleet}-${node}-kache` (keel/tofu/modules/aws-node/main.tf).
AWS_IAM_ROLE_NAME_MAX = 64
KACHE_ROLE_SUFFIX = "-kache"
# S3 bucket names: 3-63 characters of lowercase letters, digits, dots,
# and hyphens, starting and ending with a letter or digit. Anything else —
# including a glob — is not a bucket Keel would ever mean.
S3_BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
# Ansible renders the values keel-configure and keel-verify pass as extra
# vars, so a fleet string carrying template syntax would be executed, not
# copied. Every one of these markers opens a template.
TEMPLATE_MARKERS = ("{{", "{%", "{#")

SSH_KEY_TYPES = {
    "ssh-ed25519",
    "ssh-ed448",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
}

# Values that mean a secret ended up in the file instead of in Bitwarden.
# Matching on values, so a secret *name* like "github-token" is fine.
SECRET_VALUE_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}"),
    # A Bitwarden Secrets Manager machine token: 0.<uuid>.<secret>:<base64 key>
    re.compile(r"\b0\.[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
               r"-[0-9a-fA-F]{12}\."),
    re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{10,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    # A Proxmox API token, including its user, realm and token ID.
    re.compile(r"@[^\s!=]+![^\s=]+=[0-9a-fA-F-]{36}\b"),
]
# Keys whose value is a credential, whatever the file's schema says. Plurals
# like `secrets` (a list of names, never values) are deliberately not here.
SECRET_KEY_NAMES = {
    "password", "passwd", "passphrase", "token", "access_token",
    "refresh_token", "private_key", "api_key", "apikey", "client_secret",
    "secret_access_key", "auth_token",
}


def _looks_like_secret(text):
    if any(pattern.search(text) for pattern in SECRET_VALUE_PATTERNS):
        return True
    # A long unbroken token-ish blob (base64-ish, no spaces) is not worth echoing.
    return len(text) >= 32 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", text) is not None


_MAX_SHOWN = 32


def _describe(value):
    """How a value may appear in a diagnostic.

    Only a short, plain scalar is shown; anything else becomes a word for its
    type, so a message never carries a mapping, a list, or a secret-shaped
    string.
    """
    if isinstance(value, (bool, int, float)):
        return str(value)
    if isinstance(value, str):
        if len(value) > _MAX_SHOWN or "\n" in value or "\r" in value:
            return "<redacted>"
        if _looks_like_secret(value):
            return "<redacted>"
        return repr(value)
    if value is None:
        return "null"
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    return f"a {type(value).__name__}"


def _key_text(key):
    """A mapping key for a field path, redacted when it isn't a short plain string."""
    if isinstance(key, str) and len(key) <= _MAX_SHOWN and not _looks_like_secret(key):
        return key
    if isinstance(key, (bool, int, float)):
        return str(key)
    return "<redacted>"


class Report(NamedTuple):
    problems: list[str]
    nodes: int


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


class _DuplicateKeyError(yaml.constructor.ConstructorError):
    """Raised for a repeated mapping key; the problem text is ours, not PyYAML's."""


def _no_duplicate_keys(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in mapping:
            raise _DuplicateKeyError(
                "while constructing a mapping", node.start_mark,
                f"duplicate key {_describe(key)}", key_node.start_mark)
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicate_keys)


def _load_yaml(path, problems):
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.load(text, Loader=_UniqueKeyLoader)
    except _DuplicateKeyError as error:
        mark = error.problem_mark
        where = f" at line {mark.line + 1}" if mark is not None else ""
        problems.append(f"{path}: {error.problem}{where}")
        return None
    except yaml.YAMLError as error:
        # PyYAML's message can quote the offending line, which may carry a
        # token; report only where the problem is, never what it saw.
        mark = getattr(error, "problem_mark", None)
        if mark is not None:
            problems.append(f"{path}: invalid YAML at line {mark.line + 1}, "
                            f"column {mark.column + 1}")
        else:
            problems.append(f"{path}: invalid YAML")
        return None
    except OSError as error:
        problems.append(f"{path}: {error.strerror or error}")
        return None
    if data is None:
        problems.append(f"{path}: file is empty")
        return None
    if not isinstance(data, dict):
        problems.append(f"{path}: expected a mapping at the top level")
        return None
    return data


def _scan_for_secrets(value, file, field, problems):
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{field}.{_key_text(key)}" if field else _key_text(key)
            key_name = str(key).lower().replace("-", "_")
            if key_name in SECRET_KEY_NAMES and isinstance(item, str) and item.strip():
                problems.append(
                    f"{file}: {child}: looks like a credential value; "
                    "secrets belong in Bitwarden, not in this file")
            _scan_for_secrets(item, file, child, problems)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_for_secrets(item, file, f"{field}[{index}]", problems)
    elif isinstance(value, str):
        for pattern in SECRET_VALUE_PATTERNS:
            if pattern.search(value):
                problems.append(
                    f"{file}: {field}: looks like a private key or token value; "
                    "secrets belong in Bitwarden, not in this file")
                break


def _scan_for_templates(value, file, field, problems):
    """Reject Ansible template syntax in every string, naming where it is.

    keel-configure and keel-verify hand fleet values to Ansible as extra
    vars, and Ansible renders extra vars as templates — so `{{`, `{%`, and
    `{#` in a fleet file would execute as a template on the node instead of
    arriving as the literal string their author wrote.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{field}.{_key_text(key)}" if field else _key_text(key)
            _scan_for_templates(item, file, child, problems)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_for_templates(item, file, f"{field}[{index}]", problems)
    elif isinstance(value, str):
        for marker in TEMPLATE_MARKERS:
            if marker in value:
                problems.append(
                    f"{file}: {field}: template syntax is not allowed "
                    f"(found {marker}); Ansible renders fleet values as "
                    "templates, so this would not arrive as written")
                break


def _unknown_keys(mapping, allowed, file, field, problems):
    where = f"{file}: {field}" if field else file
    for key in mapping:
        if key not in allowed:
            problems.append(f"{where}: {_key_text(key)}: unknown key")


def _string(value, file, field, problems):
    if value is None:
        problems.append(f"{file}: {field}: missing")
        return None
    if not isinstance(value, str):
        problems.append(f"{file}: {field}: expected a non-empty string, "
                        f"got {_describe(value)}")
        return None
    if not value.strip():
        problems.append(f"{file}: {field}: expected a non-empty string")
        return None
    return value


def _count(value, file, field, problems, minimum):
    if value is None:
        problems.append(f"{file}: {field}: missing")
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        problems.append(f"{file}: {field}: expected an integer of at least {minimum}")
        return None
    return value


def _tool_list(value, file, field, problems):
    if not isinstance(value, list) or not value:
        problems.append(f"{file}: {field}: expected a non-empty list of tools")
        return []
    tools = []
    for item in value:
        if not isinstance(item, str) or item not in TOOLS:
            problems.append(f"{file}: {field}: unknown tool {_describe(item)} "
                            f"(expected one of {', '.join(TOOLS)})")
        elif item in tools:
            problems.append(f"{file}: {field}: duplicate tool {_describe(item)}")
        else:
            tools.append(item)
    if "paseo" in tools and not any(tool in PROVIDER_TOOLS for tool in tools):
        problems.append(f"{file}: {field}: paseo needs a provider tool "
                        f"({', '.join(PROVIDER_TOOLS)}) to register")
    return tools


def _read_blob_string(blob, offset):
    if offset + 4 > len(blob):
        raise ValueError("truncated length")
    (length,) = struct.unpack_from(">I", blob, offset)
    offset += 4
    if offset + length > len(blob):
        raise ValueError("truncated string")
    return blob[offset:offset + length], offset + length


def _ssh_public_key_problem(value):
    # One key per role: a literal block with two ssh-keygen lines must not
    # collapse into a key plus a comment.
    if "\n" in value or "\r" in value:
        return "expected a single-line public key; one key per role"
    # The comment is the rest of the line and may contain spaces, the way
    # ssh-keygen writes it.
    parts = value.split(None, 2)
    if len(parts) < 2:
        return "expected '<type> <base64> [comment]'"
    key_type, blob_text = parts[0], parts[1]
    if key_type not in SSH_KEY_TYPES:
        return f"unsupported key type {_describe(key_type)}"
    try:
        blob = base64.b64decode(blob_text, validate=True)
    except (binascii.Error, ValueError):
        return "key body is not valid base64"
    try:
        inner, offset = _read_blob_string(blob, 0)
        inner_type = inner.decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return "key body is malformed"
    if inner_type != key_type:
        return f"key body says {_describe(inner_type)}, not {_describe(key_type)}"
    if key_type == "ssh-ed25519":
        try:
            key, offset = _read_blob_string(blob, offset)
        except ValueError:
            return "key body is malformed"
        if len(key) != 32 or offset != len(blob):
            return "ed25519 key body has the wrong shape"
    return None


def _check_ssh_keys(keys, file, problems):
    if not isinstance(keys, dict):
        problems.append(f"{file}: ssh_keys: expected a mapping with root and execution")
        return
    _unknown_keys(keys, {"root", "execution"}, file, "ssh_keys", problems)
    for role in ("root", "execution"):
        value = keys.get(role)
        if value is None:
            problems.append(f"{file}: ssh_keys.{role}: missing")
            continue
        if not isinstance(value, str):
            problems.append(f"{file}: ssh_keys.{role}: expected a public key string")
            continue
        problem = _ssh_public_key_problem(value.strip())
        if problem:
            problems.append(f"{file}: ssh_keys.{role}: {problem}")


def _check_provider_block(provider, data, file, problems):
    """Each provider block is required for its provider and forbidden otherwise."""
    for provider_name in PROVIDERS:
        present = provider_name in data
        block = data.get(provider_name)
        if provider == provider_name:
            if not present:
                problems.append(f"{file}: {provider_name}: missing provider block for "
                                f"provider '{provider_name}'")
            elif block is None:
                problems.append(f"{file}: {provider_name}: expected a mapping, "
                                "got an empty value")
            elif not isinstance(block, dict):
                problems.append(f"{file}: {provider_name}: expected a mapping")
            else:
                _PROVIDER_CHECKS[provider_name](block, file, problems)
        elif present:
            problems.append(f"{file}: {provider_name}: provider block for a different "
                            f"provider (this node's provider is '{provider}')")


def _execution_user(problems):
    """The execution user named by the base role's defaults, or None.

    The base role's defaults are the one place the name lives; an unreadable
    or malformed file is recorded as a problem rather than silently skipping
    the adopt-user check.
    """
    path = (Path(__file__).resolve().parents[1]
            / "ansible" / "roles" / "base" / "defaults" / "main.yml")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        problems.append(f"cannot read {path} to learn the execution user: "
                        f"{error.strerror or error}")
        return None
    except yaml.YAMLError:
        problems.append(f"{path}: invalid YAML; cannot learn the execution "
                        "user")
        return None
    name = data.get("keel_execution_user") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name.strip():
        problems.append(f"{path}: keel_execution_user: missing or not a string")
        return None
    return name.strip()


def _check_aws(block, file, problems):
    _unknown_keys(block, {"region", "instance_type", "root_gb", "data_gb"},
                  file, "aws", problems)
    _string(block.get("region"), file, "aws.region", problems)
    _string(block.get("instance_type"), file, "aws.instance_type", problems)
    _count(block.get("root_gb"), file, "aws.root_gb", problems, 1)
    # D-008: every created node has a data volume, so zero is not a size.
    _count(block.get("data_gb"), file, "aws.data_gb", problems, 1)


def _check_proxmox(block, file, problems):
    _unknown_keys(block, {"node", "storage", "image_storage", "bridge", "cores",
                          "memory_mb", "root_gb", "data_gb", "vm_id"},
                  file, "proxmox", problems)
    for key in ("node", "storage", "image_storage", "bridge"):
        _string(block.get(key), file, f"proxmox.{key}", problems)
    _count(block.get("cores"), file, "proxmox.cores", problems, 1)
    _count(block.get("memory_mb"), file, "proxmox.memory_mb", problems, 512)
    _count(block.get("root_gb"), file, "proxmox.root_gb", problems, 1)
    # D-008: every created node has a data volume, so zero is not a size.
    _count(block.get("data_gb"), file, "proxmox.data_gb", problems, 1)
    if "vm_id" in block:
        vm_id = _count(block["vm_id"], file, "proxmox.vm_id", problems, PROXMOX_VM_ID_MIN)
        if vm_id is not None and vm_id > PROXMOX_VM_ID_MAX:
            problems.append(f"{file}: proxmox.vm_id: expected an integer no greater "
                            f"than {PROXMOX_VM_ID_MAX}")


def _check_adopt(block, file, problems):
    _unknown_keys(block, {"address", "user"}, file, "adopt", problems)
    _string(block.get("address"), file, "adopt.address", problems)
    if "user" not in block:
        return
    user = _string(block.get("user"), file, "adopt.user", problems)
    if user is None:
        return
    execution_user = _execution_user(problems)
    if execution_user is not None and user.strip() == execution_user:
        problems.append(
            f"{file}: adopt.user: {_describe(user)} is the execution user; the "
            "base role revokes that user's sudo and locks its password, so "
            "Keel could not administer the node; use a separate admin user")


_PROVIDER_CHECKS = {"aws": _check_aws, "proxmox": _check_proxmox, "adopt": _check_adopt}


def _check_kache(value, file, problems):
    if not isinstance(value, dict):
        problems.append(f"{file}: kache: expected a mapping")
        return
    _unknown_keys(value, {"bucket", "region"}, file, "kache", problems)
    bucket = _string(value.get("bucket"), file, "kache.bucket", problems)
    if bucket is not None and not S3_BUCKET_NAME.fullmatch(bucket):
        problems.append(
            f"{file}: kache.bucket: expected an S3 bucket name (3-63 "
            "characters of lowercase letters, digits, dots, and hyphens, "
            f"starting and ending with a letter or digit), got {_describe(bucket)}")
    _string(value.get("region"), file, "kache.region", problems)


def _check_agentfiles(value, file, problems):
    if not isinstance(value, dict):
        problems.append(f"{file}: agentfiles: expected a mapping")
        return
    _unknown_keys(value, {"pull_timer", "revision"}, file, "agentfiles", problems)
    pull_timer = value.get("pull_timer")
    if pull_timer is not None and not isinstance(pull_timer, bool):
        problems.append(f"{file}: agentfiles.pull_timer: expected true or false")
    revision = value.get("revision")
    if revision is not None:
        _check_agentfiles_revision(revision, file, problems)


def _check_agentfiles_revision(value, file, problems):
    revision = _string(value, file, "agentfiles.revision", problems)
    if revision is None:
        return
    is_revision = AGENTFILES_REVISION.fullmatch(revision) is not None
    if not is_revision:
        problems.append(
            f"{file}: agentfiles.revision: expected a branch, tag, or commit "
            "without whitespace or a leading dash")


def _check_git_name(value, file, problems):
    name = _string(value, file, "git.name", problems)
    if name is None:
        return
    if "\n" in name or "\r" in name:
        problems.append(f"{file}: git.name: expected a single-line string")


def _check_git_email(value, file, problems):
    email = _string(value, file, "git.email", problems)
    if email is None:
        return
    has_whitespace = any(character.isspace() for character in email)
    local, separator, domain = email.partition("@")
    has_single_at = bool(separator and local and domain) and "@" not in domain
    if has_whitespace or not has_single_at:
        problems.append(f"{file}: git.email: expected an email address without spaces")


def _check_git(block, file, problems):
    if not isinstance(block, dict):
        problems.append(f"{file}: git: expected a mapping")
        return {}
    _unknown_keys(block, {"name", "email"}, file, "git", problems)
    if "name" in block:
        _check_git_name(block["name"], file, problems)
    if "email" in block:
        _check_git_email(block["email"], file, problems)
    return block


def _check_defaults(defaults, file, problems):
    _unknown_keys(defaults, DEFAULTABLE_KEYS, file, "defaults", problems)
    if "os" in defaults:
        # Only Fedora is supported anywhere in a fleet, so a default that
        # says otherwise is rejected here rather than per node.
        os_value = _string(defaults["os"], file, "defaults.os", problems)
        if os_value is not None and os_value != "fedora":
            problems.append(f"{file}: defaults.os: only fedora is supported, "
                            f"got {_describe(os_value)}")
    if "role" in defaults:
        _string(defaults["role"], file, "defaults.role", problems)
    if "tools" in defaults:
        _tool_list(defaults["tools"], file, "defaults.tools", problems)


def _check_proxmox_endpoint(block, file, problems):
    if not isinstance(block, dict):
        problems.append(f"{file}: proxmox: expected a mapping")
        return
    _unknown_keys(block, {"endpoint"}, file, "proxmox", problems)
    endpoint = _string(block.get("endpoint"), file, "proxmox.endpoint", problems)
    if endpoint is None:
        return
    try:
        url = urlsplit(endpoint)
        port = url.port
        valid = (url.scheme == "https" and url.hostname and url.username is None
                 and url.path in ("", "/") and url.query == url.fragment == ""
                 and not any(character.isspace() for character in endpoint)
                 and port != 0)
    except ValueError:
        valid = False
    if not valid:
        problems.append(f"{file}: proxmox.endpoint: expected an HTTPS server URL "
                        "without credentials, a path, a query, or a fragment")


def _check_fleet(fleet_path, problems):
    data = _load_yaml(fleet_path, problems)
    if data is None:
        return {}, {}
    file = str(fleet_path)
    _unknown_keys(data, FLEET_KEYS, file, "", problems)
    _scan_for_secrets(data, file, "", problems)
    _scan_for_templates(data, file, "", problems)
    _string(data.get("project_id"), file, "project_id", problems)
    if "proxmox" in data:
        _check_proxmox_endpoint(data["proxmox"], file, problems)
    if "git" in data:
        _check_git(data["git"], file, problems)

    secrets = data.get("secrets")
    if secrets is None:
        problems.append(f"{file}: secrets: missing")
    elif not isinstance(secrets, list):
        problems.append(f"{file}: secrets: expected a list of secret names")
    else:
        seen = set()
        for index, item in enumerate(secrets):
            if not isinstance(item, str) or not item.strip():
                problems.append(f"{file}: secrets[{index}]: expected a non-empty string, "
                                f"got {_describe(item)}")
            elif item in seen:
                problems.append(f"{file}: secrets[{index}]: "
                                f"duplicate secret name {_describe(item)}")
            else:
                seen.add(item)

    ssh_keys = data.get("ssh_keys")
    if ssh_keys is None:
        problems.append(f"{file}: ssh_keys: missing")
    else:
        _check_ssh_keys(ssh_keys, file, problems)

    defaults = data.get("defaults")
    if defaults is None:
        return data, {}
    if not isinstance(defaults, dict):
        problems.append(f"{file}: defaults: expected a mapping")
        return data, {}
    _check_defaults(defaults, file, problems)
    return data, {key: defaults[key] for key in DEFAULTABLE_KEYS if key in defaults}


def _fleet_name(fleet_dir):
    """The fleet prefix tofu gets, taken from the directory name."""
    path = Path(fleet_dir)
    # `.` and `..` mean the directory the command ran in.
    if path.name in {"", ".", ".."}:
        path = path.resolve()
    return path.name


def _check_kache_role_length(fleet_name, node_name, file, problems):
    """Catch a fleet and node pair whose AWS Kache role name is too long."""
    role_name = f"{fleet_name}-{node_name}{KACHE_ROLE_SUFFIX}"
    if len(role_name) <= AWS_IAM_ROLE_NAME_MAX:
        return
    # The separators and suffix are fixed, so only the node name can shrink.
    room = AWS_IAM_ROLE_NAME_MAX - len(fleet_name) - 1 - len(KACHE_ROLE_SUFFIX)
    if room < 1:
        room_detail = "the fleet directory name leaves no room for a node name"
    else:
        room_detail = f"at most {room} characters are left for a node name"
    problems.append(
        f"{file}: name: AWS caps the IAM role name "
        f"`${{fleet}}-${{node}}{KACHE_ROLE_SUFFIX}` at "
        f"{AWS_IAM_ROLE_NAME_MAX} characters, and fleet "
        f"{_describe(fleet_name)} plus this node name comes to "
        f"{len(role_name)}; {room_detail}")


def _check_node(node_path, file_stem, defaults, problems, fleet_name,
                fleet_git=None):
    raw = _load_yaml(node_path, problems)
    if raw is None:
        return None
    file = str(node_path)
    _unknown_keys(raw, NODE_KEYS, file, "", problems)
    _scan_for_secrets(raw, file, "", problems)
    _scan_for_templates(raw, file, "", problems)

    # Defaults fill in what the node doesn't set; node values win.
    node = {**defaults, **raw}

    name = raw.get("name")
    if not isinstance(name, str):
        problems.append(f"{file}: name: expected a non-empty string, "
                        f"got {_describe(name)}")
    elif not name.strip():
        problems.append(f"{file}: name: expected a non-empty string")
    elif not NODE_NAME.fullmatch(name):
        problems.append(
            f"{file}: name: expected lowercase letters, digits, and "
            "hyphens, starting with a letter and ending with a letter or "
            "digit, at most 63 characters — the narrowest of every "
            f"provider's and a hostname's rules, got {_describe(name)}")
    else:
        if name != file_stem:
            problems.append(
                f"{file}: name: {_describe(name)} does not match the file name "
                f"{_describe(file_stem)}")
        _check_kache_role_length(fleet_name, name, file, problems)

    provider = raw.get("provider")
    if not isinstance(provider, str) or provider not in PROVIDERS:
        problems.append(f"{file}: provider: expected one of {', '.join(PROVIDERS)}, "
                        f"got {_describe(provider)}")
        provider = None

    os_value = node.get("os")
    if provider in CREATED_PROVIDERS:
        if os_value is None:
            problems.append(f"{file}: os: missing (created nodes run fedora)")
        elif os_value != "fedora":
            problems.append(f"{file}: os: only fedora is supported for created nodes, "
                            f"got {_describe(os_value)}")
    elif "os" in node:
        if not isinstance(os_value, str):
            problems.append(f"{file}: os: expected a string, "
                            f"got {_describe(os_value)}")
        elif os_value != "fedora":
            problems.append(f"{file}: os: only fedora is supported, "
                            f"got {_describe(os_value)}")

    _string(node.get("role"), file, "role", problems)

    if provider is not None:
        _check_provider_block(provider, node, file, problems)

    tools = node.get("tools")
    if tools is None:
        problems.append(f"{file}: tools: missing")
    else:
        _tool_list(tools, file, "tools", problems)

    if "kache" in node:
        _check_kache(node["kache"], file, problems)
    if "agentfiles" in node:
        _check_agentfiles(node["agentfiles"], file, problems)

    node_git = _check_git(raw["git"], file, problems) if "git" in raw else {}
    effective_git = {**(fleet_git or {}), **node_git}
    for key in ("name", "email"):
        if key not in effective_git:
            problems.append(f"{file}: git.{key}: missing")
    return raw


def validate_fleet_dir(fleet_dir):
    """Check a fleet directory and return a Report of every problem found."""
    fleet_dir = Path(fleet_dir)
    problems = []
    if not fleet_dir.is_dir():
        return Report([f"{fleet_dir}: not a directory"], 0)

    fleet_path = fleet_dir / "fleet.yaml"
    settings, defaults = _check_fleet(fleet_path, problems)

    nodes_dir = fleet_dir / "nodes"
    node_files = []
    if nodes_dir.is_dir():
        node_files = sorted(p for p in nodes_dir.iterdir()
                            if p.suffix in (".yaml", ".yml") and p.is_file())
    else:
        problems.append(f"{nodes_dir}: no such directory")

    fleet_name = _fleet_name(fleet_dir)
    fleet_git = settings["git"] if isinstance(settings.get("git"), dict) else {}
    names = {}
    has_proxmox = False
    for node_path in node_files:
        raw = _check_node(node_path, node_path.stem, defaults, problems,
                          fleet_name=fleet_name, fleet_git=fleet_git)
        if raw is None:
            continue
        has_proxmox |= raw.get("provider") == "proxmox"
        if isinstance(raw.get("name"), str):
            names.setdefault(raw["name"], []).append(node_path.name)
    if has_proxmox and settings:
        if "proxmox" not in settings:
            problems.append(f"{fleet_path}: proxmox: missing fleet settings for Proxmox nodes")
        secrets = settings.get("secrets")
        if isinstance(secrets, list) and PROXMOX_TOKEN_SECRET not in secrets:
            problems.append(f"{fleet_path}: secrets: missing {PROXMOX_TOKEN_SECRET} "
                            "for Proxmox nodes")
    for name, files in names.items():
        if len(files) > 1:
            listing = ", ".join(sorted(files))
            for file_name in files:
                problems.append(f"{nodes_dir / file_name}: name: {_describe(name)} is used by "
                                f"more than one node file ({listing})")

    return Report(problems, len(node_files))


def load_fleet(fleet_dir):
    """Load a fleet directory that passed validation.

    Returns (fleet, nodes): the parsed fleet.yaml mapping, and the node
    files keyed by node name with the fleet's defaults applied. Validation
    already ran by the time this is called, so a problem here means the
    files changed underneath us; it raises ValueError rather than returning
    partial data.
    """
    fleet_dir = Path(fleet_dir)
    problems = []
    fleet = _load_yaml(fleet_dir / "fleet.yaml", problems)
    defaults = {}
    fleet_git = {}
    if isinstance(fleet, dict):
        raw_defaults = fleet.get("defaults")
        if isinstance(raw_defaults, dict):
            defaults = {
                key: raw_defaults[key]
                for key in DEFAULTABLE_KEYS
                if key in raw_defaults
            }
        raw_git = fleet.get("git")
        if isinstance(raw_git, dict):
            fleet_git = dict(raw_git)

    nodes = {}
    nodes_dir = fleet_dir / "nodes"
    for node_path in sorted(nodes_dir.iterdir()):
        if node_path.suffix not in (".yaml", ".yml") or not node_path.is_file():
            continue
        raw = _load_yaml(node_path, problems)
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            continue
        merged = {**defaults, **raw}
        node_git = raw.get("git") if isinstance(raw.get("git"), dict) else {}
        if fleet_git or node_git:
            merged["git"] = {**fleet_git, **node_git}
        nodes[raw["name"]] = merged
    if problems:
        raise ValueError("; ".join(problems))
    return fleet, nodes
