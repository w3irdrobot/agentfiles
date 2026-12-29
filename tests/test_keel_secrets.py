"""Exercise fleet secrets with stub age, age-plugin-yubikey, and bws.

The stub age "encrypts" by base64-encoding the token next to the recipient,
and decrypts only with the identity stub that belongs to that recipient, so a
token saved with the wrong identity fails the same way it would for real.
The OpenTofu round trip uses only a built-in resource and needs no network.
"""

import hashlib
import json
import os
from pathlib import Path
import pty
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
KEEL = ROOT / "keel/bin/keel"


def real_tool(name):
    tools = os.environ.get("KEEL_TOOLS")
    if tools:
        binary = Path(tools) / "bin" / name
        if binary.is_file() and os.access(binary, os.X_OK):
            return binary.resolve()
    return shutil.which(name)


REAL_JQ = real_tool("jq")
REAL_TOFU = real_tool("tofu")
REAL_BWS = real_tool("bws")

BWS_CONFIG_CONTENT = (
    '[profiles.default]\n'
    'server_base = "https://vault.bitwarden.com"\n'
    'state_opt_out = "true"\n'
)

TOKEN = "0.stub-machine-account.token-value:c2VjcmV0"
PASSPHRASE = "correct horse battery staple"
PASSPHRASE_KEY = "tofu_state_passphrase"
TOKEN_PROMPT = "access token for personal: "
# keel init asks for the fleet's Git settings before the token prompt when
# no keel.yaml exists, so terminal inits answer those first.
GIT_REPLIES = [
    ("Git name", "Test Dev"),
    ("Git email", "test@example.com"),
    ("signing key", "y"),
]
CHOICE_PROMPT = "YubiKey identity: "
DIALOG_TIMEOUT_SECONDS = 10

# Each stub appends its arguments to calls.jsonl. bws also records a hash of
# the token it found in BWS_ACCESS_TOKEN, and whether that token appears in
# any file under the scratch directory, which holds HOME and TMPDIR.
RECORD_CALL = """\
import base64, hashlib, json, os, sys
from pathlib import Path
scratch = Path(os.environ["KEEL_TEST_SCRATCH"])
def record(**extra):
    call = {"command": Path(sys.argv[0]).name, "args": sys.argv[1:], **extra}
    with open(scratch / "calls.jsonl", "a") as log:
        log.write(json.dumps(call) + "\\n")
"""
RECORD_RUNTIME = RECORD_CALL + """\
encryption = os.environ.get("TF_ENCRYPTION")
config = json.loads(encryption) if encryption else None
passphrase_sha256 = None
if config is not None:
    key = config["key_provider"]["pbkdf2"]["keel"]
    passphrase_sha256 = hashlib.sha256(key.pop("passphrase").encode()).hexdigest()
record(config=config, passphrase_sha256=passphrase_sha256,
       has_encryption="TF_ENCRYPTION" in os.environ,
       has_bws_token="BWS_ACCESS_TOKEN" in os.environ,
       has_bws_config_file="BWS_CONFIG_FILE" in os.environ,
       has_bws_profile="BWS_PROFILE" in os.environ)
"""
STUBS = {
    "tofu": RECORD_RUNTIME + textwrap.dedent("""\
        if (scratch / "tofu-fails").exists():
            sys.exit(42)
        if sys.argv[2:] == ["output", "-json", "nodes"]:
            print(json.dumps({"personal-1": {"public_ip": "192.0.2.5", "exec_user": "agent"}}))
        """),
    "ssh": RECORD_RUNTIME,
    "ansible-playbook": RECORD_CALL,
    "age-plugin-yubikey": RECORD_CALL + textwrap.dedent("""\
        record()
        listing = scratch / "yubikeys.txt"
        if sys.argv[1:] == ["--identity"] and listing.exists():
            sys.stdout.write(listing.read_text())
        """),
    "age": RECORD_CALL + textwrap.dedent("""\
        record(pqc_required=os.environ.get("AGE_PQC_REQUIRED"))
        args = sys.argv[1:]
        if args[0] == "--encrypt":
            recipient = args[args.index("-r") + 1]
            output = Path(args[args.index("-o") + 1])
            token = sys.stdin.buffer.read()
            output.write_text(recipient + "\\n" + base64.b64encode(token).decode())
        elif args[0] == "--decrypt":
            if (scratch / "age-decrypt-fails").exists():
                sys.exit("age: error: no identity matched any of the recipients")
            identity = Path(args[args.index("-i") + 1]).read_text()
            recipient, encoded = Path(args[-1]).read_text().splitlines()
            tag = recipient.split("1", 2)[2]
            if f"AGE-PLUGIN-YUBIKEY-1{tag.upper()}" not in identity:
                sys.exit("age: error: no identity matched any of the recipients")
            sys.stdout.buffer.write(base64.b64decode(encoded))
        """),
    "bws": RECORD_CALL + textwrap.dedent("""\
        token = os.environ.get("BWS_ACCESS_TOKEN", "")
        on_disk = any(
            path.is_file() and token.encode() in path.read_bytes()
            for path in scratch.rglob("*")
        )
        config_file = os.environ.get("BWS_CONFIG_FILE")
        config_contents = None
        if config_file:
            try:
                with open(config_file) as handle:
                    config_contents = handle.read()
            except OSError:
                pass
        record(token_sha256=hashlib.sha256(token.encode()).hexdigest(),
               token_on_disk=on_disk,
               config_file=config_file,
               config_profile=os.environ.get("BWS_PROFILE"),
               config_contents=config_contents)
        if (scratch / "bws-fails").exists():
            sys.exit("Error: Access token is invalid")
        sys.stdout.write((scratch / "bws-secrets.json").read_text())
        """),
}


def yubikey_identity(serial, slot, name, tag, prefix="age1tagpq1"):
    """One identity block as age-plugin-yubikey --identity prints it."""
    return textwrap.dedent(f"""\
        #       Serial: {serial}, Slot: {slot}
        #         Name: {name}
        #      Created: Sat, 12 Dec 2026 12:00:00 +0000
        #   PIN policy: Once   (A PIN is required once per session, if set)
        # Touch policy: Always (A physical touch is required for every decryption)
        #    Recipient: {prefix}{tag}
        AGE-PLUGIN-YUBIKEY-1{tag.upper()}
        """)


KEEL_KEY = yubikey_identity(15000001, 1, "keel", "qkeelone")
BACKUP_KEY = yubikey_identity(15000002, 1, "keel-backup", "qbackuptwo")
LEGACY_KEY = yubikey_identity(15000001, 2, "old", "qold", "age1yubikey1")
TAG_KEY = yubikey_identity(15000001, 2, "old", "qtag", "age1tag1").replace(
    "AGE-PLUGIN-YUBIKEY-", "# Legacy recipient: age1yubikey1qold\nAGE-PLUGIN-YUBIKEY-"
)


def secret(key, value):
    return {"id": f"id-{key}", "key": key, "value": value, "note": ""}


@unittest.skipUnless(REAL_JQ, "keel onboard checks bws output with a real jq")
class OnboardTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scratch = Path(temp.name)
        self.tools = self.scratch / "tools"
        (self.tools / "bin").mkdir(parents=True)
        for name in ("tofu", "age", "age-plugin-yubikey", "bws", "ssh", "ansible-playbook"):
            self.write_stub(name)
        # The passphrase check is jq logic worth running for real.
        (self.tools / "bin/jq").symlink_to(REAL_JQ)
        (self.tools / "bin/python3").symlink_to(sys.executable)

        self.tmp = self.scratch / "tmp"
        self.tmp.mkdir()
        self.state = self.scratch / ".local/state/keel"
        self.fleet = self.scratch / "fleets/personal"
        self.fleet.mkdir(parents=True)
        (self.fleet / "terraform.tfvars").write_text(
            'fleet_name    = "personal"\naws_region    = "us-east-2"\n'
        )
        self.connect_yubikeys(KEEL_KEY)
        self.set_bws_secrets(secret(PASSPHRASE_KEY, PASSPHRASE))

        self.environment = {
            "HOME": str(self.scratch),
            "PATH": f"/usr/bin{os.pathsep}/bin",
            "TMPDIR": str(self.tmp),
            "KEEL_TOOLS": str(self.tools),
            "KEEL_TEST_SCRATCH": str(self.scratch),
        }
        self.keel_bin = KEEL

    def write_stub(self, name):
        path = self.tools / "bin" / name
        path.write_text(f"#!{sys.executable}\n" + STUBS[name])
        path.chmod(0o755)

    def connect_yubikeys(self, *identities):
        (self.scratch / "yubikeys.txt").write_text("\n".join(identities))

    def set_bws_secrets(self, *secrets):
        (self.scratch / "bws-secrets.json").write_text(json.dumps(list(secrets)))

    def onboard(self, *args, token=TOKEN):
        """Run keel onboard --token-stdin in the fleet, piping in token."""
        return subprocess.run(
            [str(self.keel_bin), "onboard", "--token-stdin", *args],
            env=self.environment, cwd=self.fleet, input=token + "\n",
            capture_output=True, text=True,
        )

    def keel(self, *args):
        return subprocess.run(
            [str(self.keel_bin), *args], env=self.environment, cwd=self.fleet,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )

    def keel_on_terminal(self, *args, replies, cwd=None):
        """Run keel on a pseudo-terminal, answering each prompt in replies, a
        list of (prompt, answer), only once the prompt shows up. Returns the
        exit code and everything the terminal displayed."""
        master, slave = pty.openpty()
        process = subprocess.Popen(
            [str(self.keel_bin), *args], cwd=cwd or self.fleet, env=self.environment,
            stdin=slave, stdout=slave, stderr=slave, close_fds=True,
        )
        os.close(slave)
        transcript = b""
        pending = list(replies)
        deadline = time.monotonic() + DIALOG_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                transcript += chunk
            if pending and pending[0][0].encode() in transcript:
                _, answer = pending.pop(0)
                os.write(master, answer.encode() + b"\n")
        os.close(master)
        returncode = process.wait(timeout=DIALOG_TIMEOUT_SECONDS)
        self.assertEqual(pending, [], transcript.decode(errors="replace"))
        return returncode, transcript.decode(errors="replace")

    def onboard_on_terminal(self, *args, replies):
        """Run keel onboard on a pseudo-terminal, answering each prompt in
        replies, a list of (prompt, answer), only once the prompt shows up.
        Returns the exit code and everything the terminal displayed."""
        return self.keel_on_terminal("onboard", *args, replies=replies)

    def all_calls(self):
        log = self.scratch / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def calls(self, command):
        return [call for call in self.all_calls() if call["command"] == command]

    def encrypted_recipient(self):
        (encrypt,) = [call for call in self.calls("age") if call["args"][0] == "--encrypt"]
        return encrypt["args"][encrypt["args"].index("-r") + 1]

    def state_files(self):
        if not self.state.exists():
            return []
        return sorted(str(path.relative_to(self.state)) for path in self.state.rglob("*"))

    def assert_onboarded(self, fleet_name, identity):
        token_file = self.state / f"tokens/{fleet_name}.age"
        identity_file = self.state / f"identities/{fleet_name}.txt"
        self.assertEqual(self.state_files(), [
            "bws.toml",
            "identities", f"identities/{fleet_name}.txt",
            "tokens", f"tokens/{fleet_name}.age",
        ])
        self.assertEqual(identity_file.read_text(), identity)
        self.assertNotIn(TOKEN, token_file.read_text())

    def assert_fails(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)

    def assert_unlock_follows_touch(self, stderr, touch_prompt, fleet_name):
        unlock_line = f"keel: YubiKey unlocked the token for {fleet_name}"
        self.assertIn(touch_prompt, stderr)
        self.assertIn(unlock_line, stderr)
        self.assertLess(stderr.index(touch_prompt), stderr.index(unlock_line))

    def assert_nothing_saved(self):
        # bws.toml is keel's own config, not fleet secrets.
        self.assertEqual([p for p in self.state_files() if p != "bws.toml"], [])
        self.assertEqual(list(self.tmp.iterdir()), [])


class SuccessTests(OnboardTestCase):
    def test_saves_the_encrypted_token_and_identity(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("personal", KEEL_KEY)

    def test_reports_the_saved_token_and_the_yubikey_unlock(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        token_file = self.state / "tokens/personal.age"
        self.assertIn(
            f"Saved personal's Bitwarden token, encrypted to your YubiKey, at {token_file}",
            result.stdout,
        )
        self.assert_unlock_follows_touch(
            result.stderr,
            "keel: touch the YubiKey to check that it decrypts the token",
            "personal",
        )

    def test_saved_files_are_private(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        for directory in ("tokens", "identities"):
            mode = stat.S_IMODE((self.state / directory).stat().st_mode)
            self.assertEqual(mode, 0o700, directory)
        for file in ("tokens/personal.age", "identities/personal.txt"):
            mode = stat.S_IMODE((self.state / file).stat().st_mode)
            self.assertEqual(mode, 0o600, file)

    def test_saved_token_decrypts_with_saved_identity(self):
        result = self.onboard()
        self.assertEqual(result.returncode, 0, result.stderr)

        decrypted = subprocess.run(
            [str(self.tools / "bin/age"), "--decrypt",
             "-i", str(self.state / "identities/personal.txt"),
             str(self.state / "tokens/personal.age")],
            env=self.environment, capture_output=True, text=True,
        )

        self.assertEqual(decrypted.returncode, 0, decrypted.stderr)
        self.assertEqual(decrypted.stdout, TOKEN)

    def test_bws_gets_the_token_in_its_environment_only(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertEqual(bws["args"], ["secret", "list", "-o", "json"])
        self.assertEqual(bws["token_sha256"], hashlib.sha256(TOKEN.encode()).hexdigest())
        for call in self.calls("age") + self.calls("age-plugin-yubikey"):
            self.assertNotIn(TOKEN, " ".join(call["args"]))

    def test_plaintext_token_never_touches_the_disk(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertFalse(bws["token_on_disk"])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_keel_state_dir_moves_the_saved_files(self):
        self.state = self.scratch / "elsewhere"
        self.environment["KEEL_STATE_DIR"] = str(self.state)

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("personal", KEEL_KEY)

    def test_fleet_option_onboards_another_directory(self):
        other = self.scratch / "fleets/work"
        other.mkdir()

        result = self.onboard("--fleet", str(other))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("work", KEEL_KEY)

    def test_debug_trace_leaks_neither_token_nor_passphrase(self):
        self.environment["DEBUG"] = "1"

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("+ ", result.stderr, "DEBUG=1 should trace keel")
        for value in (TOKEN, PASSPHRASE):
            self.assertNotIn(value, result.stdout + result.stderr)


class FleetNameTests(OnboardTestCase):
    def test_fleet_name_comes_from_terraform_tfvars(self):
        (self.fleet / "terraform.tfvars").write_text('fleet_name = "home-lab"\n')

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("home-lab", KEEL_KEY)

    def test_fleet_name_falls_back_to_the_directory_name(self):
        (self.fleet / "terraform.tfvars").unlink()

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("personal", KEEL_KEY)

    def test_unquoted_fleet_name_is_refused(self):
        (self.fleet / "terraform.tfvars").write_text("fleet_name = var.name\n")

        result = self.onboard()

        self.assert_fails(result, "can't read fleet_name")
        self.assert_nothing_saved()

    def test_invalid_fleet_name_is_refused(self):
        (self.fleet / "terraform.tfvars").write_text('fleet_name = "../Personal"\n')

        result = self.onboard()

        self.assert_fails(result, "invalid fleet name")
        self.assert_nothing_saved()

    def test_missing_fleet_directory_is_refused(self):
        result = self.onboard("--fleet", str(self.scratch / "missing"))

        self.assert_fails(result, "no fleet directory")
        self.assert_nothing_saved()


class YubiKeyTests(OnboardTestCase):
    def test_only_hybrid_identity_is_eligible_in_a_mixed_listing(self):
        self.connect_yubikeys(TAG_KEY, KEEL_KEY, LEGACY_KEY)
        self.environment["AGE_PQC_REQUIRED"] = "ALLOW_INSECURE"

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("non-PQ, decrypt only", result.stderr)
        self.assert_onboarded("personal", KEEL_KEY)
        encrypt, decrypt = self.calls("age")
        self.assertEqual(encrypt["pqc_required"], "YES")
        self.assertEqual(decrypt["pqc_required"], "ALLOW_INSECURE")

    def test_no_hybrid_identity_fails_before_reading_token(self):
        for identity in (LEGACY_KEY, TAG_KEY):
            with self.subTest(identity=identity):
                self.connect_yubikeys(identity)
                result = self.keel("onboard")
                self.assert_fails(result, "no hybrid PQ identity")
                self.assertIn("--generate --type tagpq", result.stderr)
                self.assertEqual(self.calls("age"), [])
                self.assert_nothing_saved()

    def test_explicit_non_pq_recipient_never_falls_back_to_hybrid(self):
        self.connect_yubikeys(TAG_KEY, KEEL_KEY)
        for recipient in ("age1yubikey1qold", "age1tag1qtag", "age1pq1qsoftware"):
            with self.subTest(recipient=recipient):
                result = self.onboard("--force", "--recipient", recipient)
                self.assert_fails(result, "requires a hybrid PQ YubiKey recipient")
                self.assertEqual(self.calls("age"), [])
                self.assert_nothing_saved()

    def test_long_hybrid_recipient_is_shortened_only_in_the_menu(self):
        tag = "q" * 2005
        identity = yubikey_identity(15000001, 3, "long", tag)
        self.connect_yubikeys(TAG_KEY, KEEL_KEY, identity)

        code, transcript = self.onboard_on_terminal(replies=[
            (CHOICE_PROMPT, "2"), (TOKEN_PROMPT, TOKEN),
        ])

        self.assertEqual(code, 0, transcript)
        self.assertIn("2) long (Serial: 15000001, Slot: 3) [hybrid PQ]", transcript)
        self.assertNotIn(tag, transcript)
        self.assertEqual(self.encrypted_recipient(), "age1tagpq1" + tag)
        self.assert_onboarded("personal", identity)

    def test_a_single_identity_is_picked_automatically(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.encrypted_recipient(), "age1tagpq1qkeelone")
        self.assertIn("using YubiKey identity keel", result.stderr)

    def test_recipient_option_picks_among_several(self):
        self.connect_yubikeys(KEEL_KEY, BACKUP_KEY)

        result = self.onboard("--recipient", "age1tagpq1qbackuptwo")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.encrypted_recipient(), "age1tagpq1qbackuptwo")
        self.assert_onboarded("personal", BACKUP_KEY)

    def test_unknown_recipient_is_refused(self):
        result = self.onboard("--recipient", "age1tagpq1qmissing")

        self.assert_fails(result, "no connected YubiKey has the recipient")
        self.assert_nothing_saved()

    def test_several_identities_without_a_terminal_need_recipient(self):
        self.connect_yubikeys(KEEL_KEY, BACKUP_KEY)

        result = self.onboard()

        self.assert_fails(result, "--recipient")
        self.assert_nothing_saved()

    def test_several_identities_are_offered_on_a_terminal(self):
        self.connect_yubikeys(KEEL_KEY, BACKUP_KEY)

        returncode, transcript = self.onboard_on_terminal(replies=[
            (CHOICE_PROMPT, "2"),
            (TOKEN_PROMPT, TOKEN),
        ])

        self.assertEqual(returncode, 0, transcript)
        self.assertIn("1) keel (Serial: 15000001, Slot: 1)", transcript)
        self.assertIn("2) keel-backup (Serial: 15000002, Slot: 1)", transcript)
        self.assertEqual(self.encrypted_recipient(), "age1tagpq1qbackuptwo")
        self.assert_onboarded("personal", BACKUP_KEY)

    def test_no_identity_explains_how_to_make_one(self):
        self.connect_yubikeys()

        result = self.onboard()

        self.assert_fails(result, "age-plugin-yubikey --generate --type tagpq --name keel")
        self.assert_nothing_saved()


class TokenInputTests(OnboardTestCase):
    def test_terminal_prompt_does_not_echo_the_token(self):
        returncode, transcript = self.onboard_on_terminal(
            replies=[(TOKEN_PROMPT, TOKEN)]
        )

        self.assertEqual(returncode, 0, transcript)
        self.assertNotIn(TOKEN, transcript)
        self.assert_onboarded("personal", KEEL_KEY)

    def test_token_stdin_drops_a_trailing_carriage_return(self):
        result = self.onboard(token=TOKEN + "\r")

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertEqual(bws["token_sha256"], hashlib.sha256(TOKEN.encode()).hexdigest())

    def test_empty_token_is_refused(self):
        result = self.onboard(token="")

        self.assert_fails(result, "the access token is empty")
        self.assert_nothing_saved()

    def test_no_terminal_without_token_stdin_is_refused(self):
        result = subprocess.run(
            [str(self.keel_bin), "onboard"], env=self.environment, cwd=self.fleet,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )

        self.assert_fails(result, "--token-stdin")
        self.assert_nothing_saved()

    def test_onboard_has_no_option_that_takes_the_token(self):
        for option in ("--token", "--access-token", "-t"):
            with self.subTest(option=option):
                result = self.onboard(option, TOKEN)

                self.assert_fails(result, f"unknown option for keel onboard: {option}")
                self.assert_nothing_saved()


class VerificationFailureTests(OnboardTestCase):
    def test_failed_decrypt_does_not_print_the_unlock_line(self):
        (self.scratch / "age-decrypt-fails").touch()

        result = self.onboard()

        self.assert_fails(result, "couldn't decrypt")
        self.assertNotIn("YubiKey unlocked the token", result.stderr)

    def test_failed_checks_save_nothing(self):
        cases = (
            ("decrypt fails", "age-decrypt-fails", (), "couldn't decrypt"),
            ("bws fails", "bws-fails", (), "bws secret list failed"),
            ("no passphrase", None, (secret("other", PASSPHRASE),),
             "no secret named tofu_state_passphrase"),
            ("duplicate passphrase", None,
             (secret(PASSPHRASE_KEY, PASSPHRASE), secret(PASSPHRASE_KEY, PASSPHRASE)),
             "2 secrets named tofu_state_passphrase"),
            ("short passphrase", None, (secret(PASSPHRASE_KEY, "x" * 15),),
             "shorter than 16 characters"),
        )
        for name, flag_file, secrets, message in cases:
            with self.subTest(name):
                if flag_file:
                    (self.scratch / flag_file).touch()
                if secrets:
                    self.set_bws_secrets(*secrets)

                result = self.onboard()

                self.assert_fails(result, message)
                self.assert_nothing_saved()
                if flag_file:
                    (self.scratch / flag_file).unlink()
                self.set_bws_secrets(secret(PASSPHRASE_KEY, PASSPHRASE))

    def test_a_passphrase_of_exactly_16_characters_passes(self):
        self.set_bws_secrets(secret(PASSPHRASE_KEY, "x" * 16))

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_check_leaves_an_existing_onboarding_alone(self):
        self.assertEqual(self.onboard().returncode, 0)
        saved = {name: (self.state / name).read_bytes()
                 for name in ("tokens/personal.age", "identities/personal.txt")}
        self.connect_yubikeys(BACKUP_KEY)
        (self.scratch / "bws-fails").touch()

        result = self.onboard("--force")

        self.assert_fails(result, "bws secret list failed")
        for name, content in saved.items():
            self.assertEqual((self.state / name).read_bytes(), content, name)


class OverwriteTests(OnboardTestCase):
    def test_legacy_token_still_unlocks_and_can_be_replaced_with_hybrid(self):
        # Produce a pre-upgrade token with the same stub that reads it.
        token = self.state / "tokens/personal.age"
        identity = self.state / "identities/personal.txt"
        token.parent.mkdir(parents=True)
        identity.parent.mkdir()
        identity.write_text(LEGACY_KEY)
        subprocess.run(
            [self.tools / "bin/age", "--encrypt", "-r", "age1yubikey1qold", "-o", token],
            env=self.environment, input=TOKEN, text=True, check=True,
        )
        self.connect_yubikeys(TAG_KEY)
        result = self.keel("plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls("age-plugin-yubikey"), [])
        self.assertIsNone(self.calls("age")[-1]["pqc_required"])

        self.connect_yubikeys(TAG_KEY, KEEL_KEY)
        result = self.onboard("--force", token="replacement")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("personal", KEEL_KEY)
        result = self.keel("plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls("bws")[-1]["token_sha256"],
                         hashlib.sha256(b"replacement").hexdigest())

    def test_existing_token_is_kept_without_force(self):
        self.assertEqual(self.onboard().returncode, 0)
        token_before = (self.state / "tokens/personal.age").read_bytes()
        (self.scratch / "calls.jsonl").unlink()

        result = self.onboard()

        self.assert_fails(result, "pass --force")
        self.assertEqual((self.state / "tokens/personal.age").read_bytes(), token_before)
        self.assertEqual(self.calls("bws"), [])

    def test_force_replaces_the_token_and_identity(self):
        self.assertEqual(self.onboard().returncode, 0)
        self.connect_yubikeys(BACKUP_KEY)

        result = self.onboard("--force")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_onboarded("personal", BACKUP_KEY)
        token = (self.state / "tokens/personal.age").read_text()
        self.assertTrue(token.startswith("age1tagpq1qbackuptwo\n"))


class SaveFailureTests(OnboardTestCase):
    """A failure while installing the saved files reports nothing saved."""

    def test_a_directory_at_the_identity_path_is_refused(self):
        self.state.mkdir(parents=True)
        (self.state / "identities").mkdir()
        (self.state / "identities/personal.txt").mkdir()

        result = self.onboard()

        self.assert_fails(result, "couldn't save the onboarding files for personal")
        self.assertNotIn("Saved personal's", result.stdout)
        self.assertFalse((self.state / "tokens/personal.age").exists())

    def test_a_failed_token_install_leaves_no_identity_behind(self):
        self.state.mkdir(parents=True)
        (self.state / "tokens").mkdir()
        (self.state / "tokens/personal.age").mkdir()

        # --force only skips the already-onboarded check; the save itself
        # still has to succeed.
        result = self.onboard("--force")

        self.assert_fails(result, "couldn't save the onboarding files for personal")
        self.assertNotIn("Saved personal's", result.stdout)
        self.assertFalse((self.state / "identities/personal.txt").exists())
        self.assertFalse((self.state / "tokens/personal.age").is_file())

    def test_a_failed_replacement_keeps_the_previous_identity(self):
        self.assertEqual(self.onboard().returncode, 0)
        self.connect_yubikeys(BACKUP_KEY)
        # Fail just the final rename so the original token stays in place.
        move = self.tools / "bin/mv"
        move.write_text(textwrap.dedent("""\
            #!/bin/bash
            if [[ "${!#}" == */tokens/personal.age ]]; then exit 1; fi
            exec /bin/mv "$@"
            """))
        move.chmod(0o755)

        result = self.onboard("--force")

        self.assert_fails(result, "couldn't save the onboarding files for personal")
        self.assert_onboarded("personal", KEEL_KEY)
        result = self.keel("plan")
        self.assertEqual(result.returncode, 0, result.stderr)


class OptionTests(OnboardTestCase):
    def test_onboard_options_belong_to_onboard_only(self):
        for option in ("--recipient", "--token-stdin", "--force"):
            with self.subTest(option=option):
                result = subprocess.run(
                    [str(self.keel_bin), "plan", option, "age1tagpq1qkeelone"],
                    env=self.environment, cwd=self.fleet,
                    capture_output=True, text=True,
                )

                self.assert_fails(result, f"keel plan doesn't take {option}")

    def test_arguments_after_double_dash_are_refused(self):
        result = self.onboard("--", "extra")

        self.assert_fails(result, "takes no arguments after --")
        self.assert_nothing_saved()


class FleetEncryptionTests(OnboardTestCase):
    def onboard_for_run(self):
        onboard = self.onboard()
        self.assertEqual(onboard.returncode, 0, onboard.stderr)
        (self.scratch / "calls.jsonl").unlink()

    def test_plan_prints_the_unlock_line_after_the_touch_prompt(self):
        self.onboard_for_run()
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_unlock_follows_touch(
            result.stderr,
            "keel: touch the YubiKey to decrypt the token for personal",
            "personal",
        )
        self.assertEqual(len(self.calls("tofu")), 1)

    def test_plan_without_a_working_yubikey_prints_no_unlock_line(self):
        self.onboard_for_run()
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')
        (self.scratch / "age-decrypt-fails").touch()

        result = self.keel("plan")

        self.assert_fails(result, "couldn't decrypt")
        self.assertNotIn("YubiKey unlocked the token", result.stderr)
        self.assertEqual(self.calls("tofu"), [])

    def test_state_commands_require_both_onboarding_files(self):
        cases = (("plan",), ("apply",), ("destroy",), ("output",), ("ssh", "personal-1"))
        for args in cases:
            with self.subTest(args=args):
                self.assert_fails(self.keel(*args), "run keel onboard")

        self.onboard_for_run()
        (self.state / "identities/personal.txt").unlink()
        self.assert_fails(self.keel("plan"), "run keel onboard")
        self.assertEqual(self.calls("age"), [])
        self.assertEqual(self.calls("tofu"), [])
        self.assertEqual(self.calls("ssh"), [])

    def test_init_requires_onboarding_when_state_exists_without_tf_files(self):
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')

        self.assert_fails(self.keel("init"), "run keel onboard")
        self.assertEqual(self.calls("tofu"), [])
        self.assertFalse((self.fleet / "main.tf").exists())

    def test_init_without_state_or_onboarding_runs_without_encryption(self):
        (self.fleet / "main.tf").touch()
        self.environment["BWS_ACCESS_TOKEN"] = "ambient fixture"
        self.environment["TF_ENCRYPTION"] = "ambient fixture"

        result = self.keel("init")

        self.assertEqual(result.returncode, 0, result.stderr)
        (tofu,) = self.calls("tofu")
        self.assertFalse(tofu["has_encryption"])
        self.assertFalse(tofu["has_bws_token"])
        self.assertEqual(self.calls("age"), [])

    def test_plaintext_state_is_refused_before_decrypting_the_token(self):
        self.onboard_for_run()
        (self.fleet / "main.tf").touch()
        (self.fleet / "terraform.tfstate").write_text('{"version":4,"resources":[]}')

        for args in (("plan",), ("init",), ("ssh", "personal-1")):
            with self.subTest(args=args):
                self.assert_fails(self.keel(*args), "plaintext state migration is unsupported")

        self.assertEqual(self.calls("age"), [])
        self.assertEqual(self.calls("tofu"), [])

    def test_runtime_refuses_a_passphrase_that_changed_after_onboarding(self):
        self.onboard_for_run()
        self.set_bws_secrets(secret(PASSPHRASE_KEY, "too short"))

        self.assert_fails(self.keel("plan"), "shorter than 16 characters")
        self.assertEqual(self.calls("tofu"), [])

    def test_state_commands_pass_enforced_encryption_only_to_tofu(self):
        self.onboard_for_run()
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')
        (self.fleet / "tfplan").touch()
        self.environment["BWS_ACCESS_TOKEN"] = "ambient fixture"

        cases = (
            ("init",), ("plan",), ("apply",), ("destroy",),
            ("output",), ("ssh", "personal-1"),
        )
        for args in cases:
            with self.subTest(args=args):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(*args)

                self.assertEqual(result.returncode, 0, result.stderr)
                (tofu,) = self.calls("tofu")
                self.assert_encryption(tofu)
                if args[0] == "ssh":
                    (ssh,) = self.calls("ssh")
                    self.assertFalse(ssh["has_encryption"])
                    self.assertFalse(ssh["has_bws_token"])

    def assert_encryption(self, tofu):
        self.assertTrue(tofu["has_encryption"])
        self.assertFalse(tofu["has_bws_token"])
        self.assertEqual(
            tofu["config"],
            {
                "key_provider": {"pbkdf2": {"keel": {}}},
                "method": {"aes_gcm": {"keel": {"keys": "key_provider.pbkdf2.keel"}}},
                "state": {"method": "method.aes_gcm.keel", "enforced": True},
                "plan": {"method": "method.aes_gcm.keel", "enforced": True},
            },
        )
        self.assertEqual(
            tofu["passphrase_sha256"], hashlib.sha256(PASSPHRASE.encode()).hexdigest()
        )

    def test_debug_trace_never_prints_runtime_secrets(self):
        self.onboard_for_run()
        (self.fleet / "tfplan").touch()
        self.environment["DEBUG"] = "1"

        for args in (("plan",), ("apply",), ("ssh", "personal-1")):
            with self.subTest(args=args):
                result = self.keel(*args)

                self.assertEqual(result.returncode, 0)
                self.assertIn("+ ", result.stderr)
                transcript = result.stdout + result.stderr
                for label, value in (
                    ("token", TOKEN), ("passphrase", PASSPHRASE),
                    ("encryption config", '"key_provider"'),
                ):
                    self.assertFalse(value in transcript, f"debug leaked the {label}")


    def test_other_commands_ignore_a_hindsight_llm_api_key_in_bitwarden(self):
        self.onboard_for_run()
        llm_key = "fixture-maple-llm-key"
        self.set_bws_secrets(
            secret("tofu_state_passphrase", PASSPHRASE),
            secret("hindsight_llm_api_key", llm_key),
        )
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')
        self.environment["DEBUG"] = "1"

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(llm_key, result.stdout + result.stderr)
        self.assertEqual(len(self.calls("bws")), 1)


class BwsConfigTests(OnboardTestCase):
    def onboard_with_state(self):
        onboard = self.onboard()
        self.assertEqual(onboard.returncode, 0, onboard.stderr)
        self.prepare_for_plan()

    def prepare_for_plan(self):
        (self.scratch / "calls.jsonl").unlink(missing_ok=True)
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')

    def test_onboard_passes_keels_bws_config(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertEqual(bws["config_file"], str(self.state / "bws.toml"))
        self.assertEqual(bws["config_profile"], "default")
        self.assertEqual(bws["config_contents"], BWS_CONFIG_CONTENT)

    def test_plan_passes_keels_bws_config(self):
        self.onboard_with_state()

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertEqual(bws["config_file"], str(self.state / "bws.toml"))
        self.assertEqual(bws["config_profile"], "default")
        self.assertEqual(bws["config_contents"], BWS_CONFIG_CONTENT)

    def test_caller_set_bws_environment_is_overridden(self):
        self.environment["BWS_CONFIG_FILE"] = "/elsewhere/bws.toml"
        self.environment["BWS_PROFILE"] = "elsewhere"

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        (bws,) = self.calls("bws")
        self.assertEqual(bws["config_file"], str(self.state / "bws.toml"))
        self.assertEqual(bws["config_profile"], "default")

    def test_bws_config_is_private_in_a_private_state_dir(self):
        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        config = self.state / "bws.toml"
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)

    def test_identical_bws_config_is_not_rewritten(self):
        self.assertEqual(self.onboard().returncode, 0)
        config = self.state / "bws.toml"
        mtime_before = config.stat().st_mtime_ns
        self.prepare_for_plan()

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.stat().st_mtime_ns, mtime_before)

    def test_loose_bws_config_mode_is_repaired(self):
        self.assertEqual(self.onboard().returncode, 0)
        config = self.state / "bws.toml"
        config.chmod(0o644)
        self.state.chmod(0o755)
        self.prepare_for_plan()

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), BWS_CONFIG_CONTENT)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)

    def test_plan_dies_naming_bws_toml_when_its_write_fails(self):
        self.onboard_with_state()
        (self.state / "bws.toml").unlink()
        (self.state / "bws.toml").mkdir()

        result = self.keel("plan")

        self.assert_fails(result, "couldn't write the bws config at")
        self.assertIn("bws.toml", result.stderr)
        self.assertEqual(self.calls("tofu"), [])

    def test_onboard_dies_naming_bws_toml_when_its_write_fails(self):
        self.state.mkdir(parents=True)
        (self.state / "bws.toml").mkdir()

        result = self.onboard()

        self.assert_fails(result, "couldn't write the bws config at")
        self.assertIn("bws.toml", result.stderr)
        self.assert_nothing_saved()

    def test_changed_bws_config_is_rewritten(self):
        self.assertEqual(self.onboard().returncode, 0)
        config = self.state / "bws.toml"
        config.write_text("# clobbered\n")
        self.prepare_for_plan()

        result = self.keel("plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), BWS_CONFIG_CONTENT)
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)

    def test_tofu_and_ssh_never_see_the_bws_config_variables(self):
        self.onboard_with_state()
        (self.fleet / "tfplan").touch()
        self.environment["BWS_CONFIG_FILE"] = "/elsewhere/bws.toml"
        self.environment["BWS_PROFILE"] = "elsewhere"

        for args in (("init",), ("plan",), ("apply",), ("destroy",), ("output",), ("ssh", "personal-1")):
            with self.subTest(args=args):
                (self.scratch / "calls.jsonl").unlink(missing_ok=True)

                result = self.keel(*args)

                self.assertEqual(result.returncode, 0, result.stderr)
                for call in self.calls("tofu") + self.calls("ssh"):
                    self.assertFalse(call["has_bws_config_file"])
                    self.assertFalse(call["has_bws_profile"])

    @unittest.skipUnless(REAL_BWS, "keel checks its bws.toml against a real bws")
    def test_keels_bws_config_matches_what_real_bws_writes(self):
        reference = self.scratch / "reference.toml"
        commands = (
            ["config", "server-base", "https://vault.bitwarden.com"],
            ["config", "state-opt-out", "true"],
        )
        for command in commands:
            result = subprocess.run(
                [str(REAL_BWS), *command, "--config-file", str(reference), "--profile", "default"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        result = self.onboard()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "bws.toml").read_bytes(), reference.read_bytes())


@unittest.skipUnless(REAL_TOFU, "encrypted round trip needs a real OpenTofu")
class OpenTofuEncryptionTests(OnboardTestCase):
    def test_open_tofu_round_trip_encrypts_state_and_saved_plan(self):
        tofu = self.tools / "bin/tofu"
        tofu.unlink()
        tofu.symlink_to(REAL_TOFU)
        (self.fleet / "terraform.tfvars").unlink()
        (self.fleet / "main.tf").write_text(textwrap.dedent("""\
            resource "terraform_data" "local" {
              input = "round-trip"
            }

            output "value" {
              value = terraform_data.local.output
            }
            """))
        self.set_bws_secrets(secret(PASSPHRASE_KEY, r'fixture " \ ${interp} %{dir}'))

        initialized = self.keel("init", "--", "-input=false")
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        onboarded = self.onboard()
        self.assertEqual(onboarded.returncode, 0, onboarded.stderr)

        for command in ("plan", "apply"):
            result = self.keel(command, "--", "-input=false")
            self.assertEqual(result.returncode, 0, result.stderr)

        output = self.keel("output", "--", "-json", "value")
        self.assertEqual(output.returncode, 0, output.stderr)
        self.assertEqual(json.loads(output.stdout), "round-trip")

        for filename, bare_args in (
            ("terraform.tfstate", ["output", "-json", "value"]),
            ("tfplan", ["show", "-json", "tfplan"]),
        ):
            with self.subTest(filename=filename):
                envelope = json.loads((self.fleet / filename).read_bytes())
                self.assertIsInstance(envelope["encrypted_data"], str)
                self.assertTrue(envelope["encrypted_data"])

                bare = subprocess.run(
                    [str(REAL_TOFU), *bare_args], env=self.environment, cwd=self.fleet,
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                )
                self.assertNotEqual(bare.returncode, 0)
                self.assertIn("encrypted", bare.stderr.lower())


@unittest.skipUnless(shutil.which("ssh-keygen"), "keel init checks key files with ssh-keygen")
class InitOnboardingTests(OnboardTestCase):
    """keel init onboards an un-onboarded fleet when stdin is a terminal."""

    def setUp(self):
        super().setUp()
        # A fresh, empty directory for the new fleet, plus a scratch checkout
        # so scaffolding can resolve the template and a pushed ref.
        self.new_fleet = self.scratch / "new-fleet"
        self.new_fleet.mkdir()
        for name in ("root", "agent"):
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{name}@example",
                 "-f", str(self.scratch / name)],
                check=True, stdin=subprocess.DEVNULL, capture_output=True,
            )
        self.checkout = self.scratch / "checkout"
        (self.checkout / "keel/bin").mkdir(parents=True)
        shutil.copy2(ROOT / "keel/bin/keel", self.checkout / "keel/bin/keel")
        shutil.copytree(ROOT / "keel/lib", self.checkout / "keel/lib")
        shutil.copytree(ROOT / "keel/templates", self.checkout / "keel/templates")
        self.git("init", "-q")
        self.git("add", ".")
        self.git(
            "-c", "user.name=Keel Tests",
            "-c", "user.email=keel@example.invalid",
            "commit", "-qm", "template",
        )
        self.git("branch", "-M", "main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.ref = self.git("rev-parse", "HEAD").strip()
        self.keel_bin = self.checkout / "keel/bin/keel"

    def git(self, *args):
        result = subprocess.run(
            ["git", *args], cwd=self.checkout, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def scaffold_args(self, *extra):
        return (
            "init",
            "--name", "personal",
            "--region", "us-east-2",
            "--instance-type", "t3.medium",
            "--key-name", "alex",
            "--ref", self.ref,
            "--root-key", str(self.scratch / "root.pub"),
            "--agent-key", str(self.scratch / "agent.pub"),
            *extra,
        )

    def scaffold_on_terminal(self, replies):
        return self.keel_on_terminal(
            *self.scaffold_args(), replies=[*GIT_REPLIES, *replies], cwd=self.new_fleet,
        )

    def command_order(self):
        return [call["command"] for call in self.all_calls()]

    def assert_ran_before(self, first, second):
        order = self.command_order()
        self.assertIn(first, order)
        self.assertIn(second, order)
        self.assertLess(order.index(first), order.index(second))

    def test_new_fleet_on_a_terminal_onboards_after_tofu_init(self):
        returncode, transcript = self.scaffold_on_terminal([(TOKEN_PROMPT, TOKEN)])

        self.assertEqual(returncode, 0, transcript)
        token_file = self.state / "tokens/personal.age"
        self.assertEqual(
            transcript.rstrip().splitlines()[-1],
            f"Saved personal's Bitwarden token, encrypted to your YubiKey, at {token_file}",
        )
        self.assertEqual(self.state_files(), [
            "bws.toml",
            "identities", "identities/personal.txt",
            "tokens", "tokens/personal.age",
        ])
        self.assertTrue((self.new_fleet / "main.tf").exists())
        (tofu,) = self.calls("tofu")
        self.assertFalse(tofu["has_encryption"])
        self.assert_ran_before("tofu", "age")

    def test_new_fleet_onboarding_failure_leaves_it_initialized(self):
        (self.scratch / "bws-fails").touch()

        returncode, transcript = self.scaffold_on_terminal([(TOKEN_PROMPT, TOKEN)])

        self.assertNotEqual(returncode, 0)
        self.assertIn("keel: the fleet is initialized; run keel onboard to finish", transcript)
        self.assertTrue((self.new_fleet / "main.tf").exists())
        self.assert_nothing_saved()
        self.assert_ran_before("tofu", "bws")

    def make_token_save_fail(self):
        # A regular file where the tokens directory belongs, so installing
        # the token fails even though the identity install would work.
        self.state.mkdir(parents=True)
        (self.state / "tokens").write_text("not a directory\n")

    def test_new_fleet_a_failed_token_save_prints_no_saved_line(self):
        self.make_token_save_fail()

        returncode, transcript = self.scaffold_on_terminal([(TOKEN_PROMPT, TOKEN)])

        self.assertNotEqual(returncode, 0)
        self.assertIn("keel: the fleet is initialized; run keel onboard to finish", transcript)
        self.assertNotIn("Saved personal's", transcript)
        self.assertFalse((self.state / "identities/personal.txt").exists())
        self.assertFalse((self.state / "tokens/personal.age").exists())
        self.assertTrue((self.new_fleet / "main.tf").exists())

    def test_existing_fleet_a_failed_token_save_never_runs_tofu(self):
        (self.fleet / "main.tf").write_text("# cloned fleet\n")
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')
        self.make_token_save_fail()

        returncode, transcript = self.keel_on_terminal(
            "init", replies=[*GIT_REPLIES, (TOKEN_PROMPT, TOKEN)],
        )

        self.assertNotEqual(returncode, 0)
        self.assertNotIn("Saved personal's", transcript)
        self.assertEqual(self.calls("tofu"), [])
        self.assertFalse((self.state / "identities/personal.txt").exists())
        self.assertFalse((self.state / "tokens/personal.age").exists())

    def test_failing_tofu_init_skips_onboarding_and_keeps_its_exit_code(self):
        (self.scratch / "tofu-fails").touch()

        returncode, transcript = self.scaffold_on_terminal(replies=[])

        self.assertEqual(returncode, 42)
        self.assertNotIn(TOKEN_PROMPT, transcript)
        self.assertEqual(self.calls("bws"), [])
        self.assertEqual(self.calls("age"), [])
        self.assertTrue((self.new_fleet / "main.tf").exists())

    def test_failing_tofu_init_without_a_terminal_keeps_its_exit_code(self):
        (self.scratch / "tofu-fails").touch()

        result = subprocess.run(
            [str(self.keel_bin), *self.scaffold_args()], env=self.environment,
            cwd=self.new_fleet, stdin=subprocess.DEVNULL,
            capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 42)
        self.assertEqual(self.calls("bws"), [])
        self.assertEqual(self.calls("age"), [])

    def test_new_fleet_without_a_terminal_ends_with_the_onboard_reminder(self):
        result = subprocess.run(
            [str(self.keel_bin), *self.scaffold_args()], env=self.environment,
            cwd=self.new_fleet, stdin=subprocess.DEVNULL,
            capture_output=True, text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stderr.rstrip().splitlines()[-1],
            "keel: run keel onboard before keel plan",
        )
        (tofu,) = self.calls("tofu")
        self.assertFalse(tofu["has_encryption"])
        self.assertEqual(self.calls("age"), [])
        self.assertEqual(self.calls("bws"), [])
        self.assertEqual(self.state_files(), [])

    def test_cloned_fleet_with_encrypted_state_onboards_then_runs_tofu(self):
        (self.fleet / "main.tf").write_text("# cloned fleet\n")
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')

        returncode, transcript = self.keel_on_terminal(
            "init", replies=[*GIT_REPLIES, (TOKEN_PROMPT, TOKEN)],
        )

        self.assertEqual(returncode, 0, transcript)
        self.assert_onboarded("personal", KEEL_KEY)
        (tofu,) = self.calls("tofu")
        self.assertTrue(tofu["has_encryption"])
        self.assertEqual(
            tofu["passphrase_sha256"], hashlib.sha256(PASSPHRASE.encode()).hexdigest()
        )
        self.assert_ran_before("bws", "tofu")

    def test_existing_fleet_without_state_onboards_then_loads_encryption(self):
        (self.fleet / "main.tf").write_text("# existing fleet\n")

        returncode, transcript = self.keel_on_terminal(
            "init", replies=[*GIT_REPLIES, (TOKEN_PROMPT, TOKEN)],
        )

        self.assertEqual(returncode, 0, transcript)
        self.assert_onboarded("personal", KEEL_KEY)
        (tofu,) = self.calls("tofu")
        self.assertTrue(tofu["has_encryption"])
        self.assertEqual(
            tofu["passphrase_sha256"], hashlib.sha256(PASSPHRASE.encode()).hexdigest()
        )
        self.assert_ran_before("bws", "tofu")

    def test_cloned_fleet_with_state_without_a_terminal_fails_naming_onboard(self):
        (self.fleet / "main.tf").write_text("# cloned fleet\n")
        (self.fleet / "terraform.tfstate").write_text('{"encrypted_data":"fixture"}')

        result = self.keel("init")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("run keel onboard", result.stderr)
        self.assertEqual(self.calls("tofu"), [])
        self.assertEqual(self.state_files(), [])

    def test_plaintext_state_is_refused_before_the_token_prompt(self):
        (self.fleet / "main.tf").write_text("# cloned fleet\n")
        (self.fleet / "terraform.tfstate").write_text('{"version":4,"resources":[]}')

        returncode, transcript = self.keel_on_terminal("init", replies=list(GIT_REPLIES))

        self.assertNotEqual(returncode, 0)
        self.assertIn("plaintext state migration is unsupported", transcript)
        self.assertNotIn(TOKEN_PROMPT, transcript)
        self.assertEqual(self.calls("age"), [])
        self.assertEqual(self.state_files(), [])

    def test_an_onboarded_fleet_does_not_prompt_on_a_terminal(self):
        self.assertEqual(self.onboard().returncode, 0)
        (self.scratch / "calls.jsonl").unlink()
        (self.fleet / "main.tf").write_text("# existing fleet\n")

        returncode, transcript = self.keel_on_terminal("init", replies=list(GIT_REPLIES))

        self.assertEqual(returncode, 0, transcript)
        self.assertNotIn(TOKEN_PROMPT, transcript)
        (tofu,) = self.calls("tofu")
        self.assertTrue(tofu["has_encryption"])

    def test_an_onboarded_fleet_keeps_tofus_exit_code(self):
        self.assertEqual(self.onboard().returncode, 0)
        (self.fleet / "main.tf").write_text("# existing fleet\n")
        (self.scratch / "tofu-fails").touch()

        result = self.keel("init")

        self.assertEqual(result.returncode, 42)

    def test_debug_trace_leaks_no_secrets_during_init_with_onboarding(self):
        self.environment["DEBUG"] = "1"

        returncode, transcript = self.scaffold_on_terminal([(TOKEN_PROMPT, TOKEN)])

        self.assertEqual(returncode, 0, transcript)
        self.assertIn("+ ", transcript)
        for value in (TOKEN, PASSPHRASE):
            self.assertNotIn(value, transcript)

if __name__ == "__main__":
    unittest.main()
