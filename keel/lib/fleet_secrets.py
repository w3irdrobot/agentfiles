"""Unlock a fleet's Bitwarden token and fetch its named secrets.

The token lives encrypted at ``~/.config/keel/tokens/<fleet>.age``. It is
decrypted into this process only, handed to ``bws`` through the environment,
and never written to argv, a log line, or an error message.
"""

import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib

import yaml

CONFIG_DIR = Path(".config") / "keel"
TOKEN_DIRECTORY = "tokens"
RECIPIENT_FILE = "recipient"
IDENTITY_FILE = "identity"
SOFTWARE_IDENTITY_VARIABLE = "KEEL_AGE_IDENTITY"
TOOLS_VARIABLE = "KEEL_TOOLS"
DEFAULT_TOOLS = Path(".local/state/keel/tools")
BWS_CONFIG_VARIABLE = "BWS_CONFIG_FILE"
DEFAULT_BWS_SERVER = "https://vault.bitwarden.com"
DEFAULT_BWS_CONFIG = Path(".config") / "bws" / "config"
# Keys bws ignores when BWS_SERVER_URL is set, so our copy sets the URL.
BWS_SERVER_KEYS = {"server_base", "server_api", "server_identity"}

NOT_ONBOARDED = "this machine isn't onboarded for {fleet}; run keel-onboard"
YUBIKEY_SETUP = ("age-plugin-yubikey --generate --touch-policy always "
                 "--pin-policy once")
PCSCD_FIX = ("install pcscd (Debian/Ubuntu: sudo apt-get install pcscd; "
             "Fedora: sudo dnf install pcsc-lite), then run: "
             "sudo systemctl enable --now pcscd")

_RECIPIENT_LINE = re.compile(r"^#\s*Recipient:\s*(\S+)\s*$", re.MULTILINE)


class SecretsError(Exception):
    """A failure safe to show; never carries a token or secret value."""


class NotOnboarded(SecretsError):
    """This machine has no token for the fleet."""


class Secrets(dict):
    """Secret values keyed by name; its repr lists names, never values."""

    def __repr__(self):
        return f"<secrets: {', '.join(sorted(self))}>"

    __str__ = __repr__


def config_dir():
    return Path.home() / CONFIG_DIR


def token_path(fleet):
    return config_dir() / TOKEN_DIRECTORY / f"{fleet}.age"


def recipient_path():
    return config_dir() / RECIPIENT_FILE


def identity_path():
    return config_dir() / IDENTITY_FILE


def fleet_name(fleet_dir):
    path = Path(fleet_dir)
    name = path.name
    if not name or name in {".", ".."}:
        # `keel-onboard .` should use the directory's real name.
        name = path.resolve().name
    if not name:
        raise SecretsError(
            f"{str(fleet_dir)!r} is not a usable fleet directory")
    return name


def find_tool(name):
    """Prefer the pinned tools; fall back to PATH for one they do not have."""
    tools = Path(os.environ.get(TOOLS_VARIABLE, Path.home() / DEFAULT_TOOLS))
    candidate = tools / "bin" / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise SecretsError(
        f"{name} not found; build keel-tools or put {name} on PATH")


def _run(arguments, *, input_bytes=None, env=None, inherit_stderr=False):
    """Run a tool without letting its output leak into errors.

    stdout is captured for parsing. stderr is inherited only when a real
    YubiKey needs to show its touch/PIN prompt; otherwise it is captured and
    dropped, so a failing tool cannot echo a token or secret through us.
    """
    try:
        result = subprocess.run(
            arguments,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=None if inherit_stderr else subprocess.PIPE,
            env=env,
            check=False,
        )
    except OSError:
        raise SecretsError(
            f"could not run {Path(arguments[0]).name}") from None
    if result.returncode != 0:
        raise SecretsError(
            f"{Path(arguments[0]).name} failed "
            f"(exit status {result.returncode})")
    return result.stdout


def _private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _discard(path):
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass


def _temporary_file(path, data):
    """Write bytes to a mode-600 temporary file beside path."""
    _private_dir(path.parent)
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        _discard(temporary)
        raise
    os.chmod(temporary, 0o600)
    return Path(temporary)


def _write_private(path, data):
    """Write bytes to path with mode 600, replacing it atomically."""
    temporary = _temporary_file(path, data)
    try:
        os.replace(temporary, path)
    except BaseException:
        _discard(temporary)
        raise
    os.chmod(path, 0o600)


def _write_recipient(recipient):
    if len(recipient.splitlines()) != 1 or not recipient.startswith("age1"):
        raise SecretsError("refusing to write a malformed age recipient")
    _write_private(recipient_path(), (recipient + "\n").encode("utf-8"))


def read_recipient():
    path = recipient_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SecretsError(
            f"no age recipient at {path}; run keel-onboard") from None
    except OSError as error:
        raise SecretsError(
            f"cannot read {path}: "
            f"{error.strerror or 'unknown error'}") from None
    recipients = [line.strip() for line in text.splitlines()
                  if line.strip() and not line.startswith("#")]
    if len(recipients) != 1 or not recipients[0].startswith("age1"):
        raise SecretsError(
            f"{path} does not contain one age recipient; run keel-onboard")
    return recipients[0]


def _software_identity():
    """The test-only software key named by KEEL_AGE_IDENTITY, if any.

    There is deliberately no fallback to the YubiKey identity path: a stray
    software key there must not bypass the hardware key.
    """
    configured = os.environ.get(SOFTWARE_IDENTITY_VARIABLE)
    return Path(configured).expanduser() if configured else None


def _is_software_identity(path):
    try:
        return "AGE-SECRET-KEY-" in path.read_text(
            encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _ensure_software_identity(path, status):
    if not path.is_file():
        raise SecretsError(f"age identity file not found: {path}")
    if not _is_software_identity(path):
        raise SecretsError(
            f"{path} is not a software age identity; set "
            f"{SOFTWARE_IDENTITY_VARIABLE} to an age key file")
    age_keygen = find_tool("age-keygen")
    derived = _run([age_keygen, "-y", str(path)]).decode(
        "utf-8", "replace").strip()
    if not derived.startswith("age1"):
        raise SecretsError(f"could not read the public key for {path}")
    if recipient_path().is_file():
        configured = read_recipient()
        if configured != derived:
            raise SecretsError(
                f"{recipient_path()} does not match {path}; "
                "remove it or use the matching identity")
        return configured
    _write_recipient(derived)
    status(f"wrote {recipient_path()}")
    return derived


def _plugin_recipients(*, all_keys=False):
    plugin = find_tool("age-plugin-yubikey")
    option = "--list-all" if all_keys else "--list"
    output = _run([plugin, option]).decode("utf-8", "replace")
    return [line.strip() for line in output.splitlines()
            if line.strip().startswith("age1")]


def _identity_recipient(text):
    match = _RECIPIENT_LINE.search(text)
    return match.group(1) if match else None


def _plugin_identity_for(recipient):
    plugin = find_tool("age-plugin-yubikey")
    output = _run([plugin, "--identity"]).decode("utf-8", "replace")
    for block in re.split(r"\n\s*\n", output):
        if _identity_recipient(block) == recipient:
            return block.strip() + "\n"
    raise SecretsError(
        "could not read this YubiKey's identity; write it with: "
        f"age-plugin-yubikey --identity --slot <slot> > {identity_path()}")


def _check_pcscd():
    systemctl = shutil.which("systemctl")
    if systemctl is not None:
        for unit in ("pcscd.socket", "pcscd.service"):
            active = subprocess.run(
                [systemctl, "is-active", "--quiet", unit],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            if active.returncode == 0:
                return
        raise SecretsError(f"pcscd is not running; {PCSCD_FIX}")
    pgrep = shutil.which("pgrep")
    if pgrep is not None:
        running = subprocess.run(
            [pgrep, "-x", "pcscd"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if running.returncode == 0:
            return
    raise SecretsError(f"cannot check whether pcscd is running; {PCSCD_FIX}")


def _missing_identity_message():
    try:
        compatible = _plugin_recipients(all_keys=True)
    except SecretsError:
        compatible = []
    if compatible:
        return (
            "the YubiKey has no age identity; create one with: "
            f"{YUBIKEY_SETUP}")
    return (
        "no YubiKey found; insert your YubiKey, then create an identity "
        f"with: {YUBIKEY_SETUP}")


def _select_recipient(recipients, status):
    unique = list(dict.fromkeys(recipients))
    if recipient_path().is_file():
        configured = read_recipient()
        if configured not in unique:
            raise SecretsError(
                f"{recipient_path()} does not match a connected YubiKey; "
                "connect the right key or remove that file and rerun")
        return configured
    if len(unique) > 1:
        raise SecretsError(
            f"{len(unique)} YubiKey recipients found; write the one to use "
            f"to {recipient_path()} and rerun")
    _write_recipient(unique[0])
    status(f"wrote {recipient_path()}")
    return unique[0]


def _ensure_yubikey_identity(status):
    _check_pcscd()
    try:
        recipients = _plugin_recipients()
    except SecretsError:
        raise SecretsError(
            "could not read the YubiKey; check that pcscd is running and "
            "your YubiKey is inserted, then create an identity with: "
            f"{YUBIKEY_SETUP}") from None
    if not recipients:
        raise SecretsError(_missing_identity_message())
    recipient = _select_recipient(recipients, status)

    identity = identity_path()
    if identity.is_file():
        configured = _identity_recipient(
            identity.read_text(encoding="utf-8", errors="ignore"))
        if configured is not None and configured != recipient:
            raise SecretsError(
                f"{identity} belongs to a different recipient; "
                "move it aside and rerun")
        return recipient

    contents = _plugin_identity_for(recipient)
    _write_private(identity, contents.encode("utf-8"))
    status(f"wrote {identity}")
    return recipient


def ensure_identity(status=print):
    """Make the age recipient and identity available for this machine."""
    software_identity = _software_identity()
    if software_identity is not None:
        return _ensure_software_identity(software_identity, status)
    return _ensure_yubikey_identity(status)


def encrypt_token(token, recipient):
    age = find_tool("age")
    return _run([age, "-r", recipient], input_bytes=token.encode("utf-8"))


def _stage_token(fleet, token, recipient):
    """Encrypt a token to a temporary file in the tokens directory."""
    encrypted = encrypt_token(token, recipient)
    # mkdir -p would leave ~/.config/keel world-readable, so create it first.
    _private_dir(config_dir())
    return _temporary_file(token_path(fleet), encrypted)


def _install_staged_token(temporary, fleet):
    """Move a verified temporary token over the fleet's token file."""
    path = token_path(fleet)
    try:
        os.replace(temporary, path)
    except BaseException:
        _discard(temporary)
        raise
    os.chmod(path, 0o600)
    return path


def _decrypt_file(path):
    software_identity = _software_identity()
    identity = software_identity or identity_path()
    if not identity.is_file():
        raise SecretsError(
            f"no age identity at {identity}; run keel-onboard")
    age = find_tool("age")
    # A software identity never prompts; only the YubiKey path inherits
    # stderr so its touch/PIN prompt reaches the terminal.
    output = _run([age, "-d", "-i", str(identity), str(path)],
                  inherit_stderr=software_identity is None)
    try:
        return output.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise SecretsError("the decrypted token is not valid UTF-8") from None


def _require_token(fleet):
    """Fail with the not-onboarded message when the fleet has no token."""
    if not token_path(fleet).is_file():
        raise NotOnboarded(NOT_ONBOARDED.format(fleet=fleet))


def decrypt_token(fleet):
    """Decrypt this fleet's token into memory, or fail if not onboarded."""
    _require_token(fleet)
    return _decrypt_file(token_path(fleet))


def _fleet_secret_config(fleet_dir):
    """Read project_id and secret names from fleet.yaml, without values."""
    path = Path(fleet_dir) / "fleet.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SecretsError(
            f"{path}: {error.strerror or 'cannot read'}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise SecretsError(f"{path}: invalid YAML{where}") from None
    if not isinstance(data, dict):
        raise SecretsError(f"{path}: expected a mapping at the top level")

    project_id = data.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise SecretsError(f"{path}: project_id: missing or not a string")
    names = data.get("secrets")
    if not isinstance(names, list) or any(
            not isinstance(name, str) or not name.strip() for name in names):
        raise SecretsError(
            f"{path}: secrets: expected a list of secret names")
    return project_id, list(dict.fromkeys(names))


def _toml_key(name):
    if re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return name
    return json.dumps(name)


def _toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    return None


def _bws_profiles():
    configured = os.environ.get(BWS_CONFIG_VARIABLE)
    path = (Path(configured).expanduser() if configured
            else Path.home() / DEFAULT_BWS_CONFIG)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise SecretsError(
            f"cannot read {path}: "
            f"{error.strerror or 'unknown error'}") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise SecretsError(
            f"{path}: invalid TOML; fix the bws config") from None
    profiles = data.get("profiles", {})
    if not isinstance(profiles, dict):
        raise SecretsError(f"{path}: profiles: expected a table")
    return profiles


def _bws_config_with_state_opt_out(*, server_url=None):
    """The user's bws profiles, with state files disabled on every one.

    bws 2.1.0 writes ~/.config/bws/state/<access-token-id> by default and has
    no environment variable for state_opt_out. A temporary config opts out
    without changing the user's own file or putting token-derived data on disk.

    bws 2.1.0 ignores the config file entirely when BWS_SERVER_URL is set, so
    the caller passes that URL here and removes it from the environment.
    """
    profiles = _bws_profiles()
    lines = []
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        lines.append(f"[profiles.{_toml_key(str(name))}]")
        for key, value in profile.items():
            is_server_key = key in BWS_SERVER_KEYS
            if key == "state_opt_out" or (server_url and is_server_key):
                continue
            rendered = _toml_value(value)
            if rendered is not None:
                lines.append(f"{key} = {rendered}")
        if server_url:
            lines.append(f"server_base = {json.dumps(server_url)}")
        lines.append('state_opt_out = "true"')
        lines.append("")
    if "default" not in profiles:
        lines.extend([
            "[profiles.default]",
            f"server_base = {json.dumps(server_url or DEFAULT_BWS_SERVER)}",
            'state_opt_out = "true"',
            "",
        ])
    return "\n".join(lines)


@contextmanager
def _bws_environment(token):
    env = os.environ.copy()
    # The token goes only in the environment. bws reads BWS_ACCESS_TOKEN.
    env["BWS_ACCESS_TOKEN"] = token
    server_url = env.pop("BWS_SERVER_URL", None)
    with tempfile.TemporaryDirectory(prefix="keel-bws-") as directory:
        config = Path(directory) / "config"
        config.write_text(
            _bws_config_with_state_opt_out(server_url=server_url),
            encoding="utf-8")
        os.chmod(config, 0o600)
        env[BWS_CONFIG_VARIABLE] = str(config)
        yield env


def fetch_secrets(project_id, names, token):
    """Fetch the named secrets from a Bitwarden project with bws."""
    bws = find_tool("bws")
    with _bws_environment(token) as env:
        try:
            output = _run([bws, "secret", "list", project_id], env=env)
        except SecretsError as error:
            raise SecretsError(
                f"{error}; check the fleet token and project_id") from None
    try:
        entries = json.loads(output)
    except (ValueError, UnicodeDecodeError):
        raise SecretsError("bws returned invalid JSON") from None
    if not isinstance(entries, list):
        raise SecretsError("bws returned an unexpected secret list")

    values = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        value = entry.get("value")
        if isinstance(key, str) and key in names and isinstance(value, str):
            values[key] = value
    missing = [name for name in names if name not in values]
    if missing:
        raise SecretsError(
            f"the Bitwarden project has no secret named {missing[0]!r}")
    return Secrets((name, values[name]) for name in names)


def unlock(fleet_dir, *, names=None):
    """Return the requested fleet secrets, or all configured names by default.

    Raises NotOnboarded without prompting when this machine has no token.
    """
    fleet = fleet_name(fleet_dir)
    _require_token(fleet)
    project_id, configured_names = _fleet_secret_config(fleet_dir)
    if names is None:
        names = configured_names
    for name in names:
        if name not in configured_names:
            raise SecretsError(
                f"{Path(fleet_dir) / 'fleet.yaml'}: secrets: add {name!r}")
    token = decrypt_token(fleet)
    return fetch_secrets(project_id, names, token)


def onboard(fleet_dir, read_token, *, replace=False, status=print):
    """Store a fleet token and prove it by fetching one named secret.

    ``read_token`` reads the token without echo. The token is used to fetch
    the first secret named in fleet.yaml before anything is written, then
    encrypted to a temporary file and decrypted back to prove the round
    trip. Only then does it replace the stored token. Its value is never
    printed.
    """
    fleet = fleet_name(fleet_dir)
    project_id, names = _fleet_secret_config(fleet_dir)
    if not names:
        raise SecretsError(
            f"{Path(fleet_dir) / 'fleet.yaml'}: secrets: "
            "name at least one secret so onboarding can verify the token")

    path = token_path(fleet)
    if path.exists() and not replace:
        raise SecretsError(
            f"already onboarded for {fleet} ({path}); "
            "use --replace to replace the token")

    recipient = ensure_identity(status=status)
    token = read_token().strip()
    if not token:
        raise SecretsError("no token entered")

    # Prove the token works before touching the stored one. A bad token or
    # no network leaves the previous file (or its absence) exactly as it was.
    fetch_secrets(project_id, [names[0]], token)

    temporary = _stage_token(fleet, token, recipient=recipient)
    try:
        if _decrypt_file(temporary) != token:
            raise SecretsError(
                "the staged token did not decrypt to the same value")
        path = _install_staged_token(temporary, fleet)
    except BaseException:
        _discard(temporary)
        raise

    status(f"onboarded {fleet}: token stored at {path}; "
           f"verified {names[0]}")
    return path
