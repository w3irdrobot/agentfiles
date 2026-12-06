"""keel-onboard and the unlock library, with real age and a stub bws."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FLEET_SECRETS_LIB = ROOT / "keel/lib/fleet_secrets.py"
CLI = ROOT / "keel/lib/cli.py"
KEEL_ONBOARD = ROOT / "keel/bin/keel-onboard"
TOOLS = Path(os.environ.get(
    "KEEL_TOOLS", Path.home() / ".local/state/keel/tools"))

# A machine token is 0.<access-token-id>.<secret>:<base64 key>.
TOKEN = ("0.11111111-2222-3333-4444-555555555555."
         + "a" * 26 + ":" + "b" * 43)
OTHER_TOKEN = ("0.99999999-8888-7777-6666-555555555555."
               + "c" * 26 + ":" + "d" * 43)
SECRET_VALUE = "github-token-value-that-must-not-leak"
OTHER_SECRET_VALUE = "proxmox-token-value-that-must-not-leak"

FLEET_YAML = """\
project_id: 00000000-0000-4000-8000-000000000001
secrets:
  - github-token
  - proxmox-api-token
"""

BWS_STUB = """\
#!/usr/bin/env python3
import json, os, sys

token_ok = (os.environ.get("BWS_ACCESS_TOKEN")
            == os.environ["EXPECTED_TOKEN"])
with open(os.environ["BWS_ARGV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({
        "argv": sys.argv[1:],
        "token_ok": token_ok,
    }) + "\\n")

if not token_ok:
    print("invalid token", file=sys.stderr)
    sys.exit(1)

values = json.loads(os.environ["BWS_VALUES"])
if os.environ.get("BWS_FAIL") == "1":
    for value in values.values():
        print(value)
        print(value, file=sys.stderr)
    sys.exit(1)
print(json.dumps([
    {"key": key, "value": value} for key, value in values.items()
]))
"""


def tool(name):
    pinned = TOOLS / "bin" / name
    if pinned.is_file() and os.access(pinned, os.X_OK):
        return str(pinned)
    return shutil.which(name)


AGE = tool("age")
AGE_KEYGEN = tool("age-keygen")
BWS = tool("bws")

if not (AGE and AGE_KEYGEN):
    message = "real age not available; build .#keel-tools or install age"
    if os.environ.get("CI"):
        raise RuntimeError(message)
    raise unittest.SkipTest(message)

# Use the linked command when the pinned tools exist (as on a Keel node);
# otherwise run the CLI module directly with this Python.
if (TOOLS / "bin" / "python3").is_file():
    ONBOARD_COMMAND = [str(KEEL_ONBOARD)]
else:
    ONBOARD_COMMAND = [sys.executable, str(CLI), "keel-onboard"]

spec = importlib.util.spec_from_file_location(
    "keel_fleet_secrets", FLEET_SECRETS_LIB)
fleet_secrets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fleet_secrets)


def write_executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


class FindToolTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.tools = root / "tools"
        (self.tools / "bin").mkdir(parents=True)
        self.path_bin = root / "path"
        self.path_bin.mkdir()

    def make_executable(self, path, text="#!/bin/sh\nexit 0\n"):
        write_executable(path, text)
        return str(path)

    def test_keel_tools_win_over_path(self):
        self.make_executable(self.tools / "bin" / "keel-fake-tool")
        self.make_executable(self.path_bin / "keel-fake-tool")
        with mock.patch.dict(os.environ, {
                "KEEL_TOOLS": str(self.tools),
                "PATH": str(self.path_bin)}):
            self.assertEqual(
                fleet_secrets.find_tool("keel-fake-tool"),
                str(self.tools / "bin" / "keel-fake-tool"))

    def test_path_is_used_when_keel_tools_lack_the_tool(self):
        expected = self.make_executable(self.path_bin / "keel-fake-tool")
        with mock.patch.dict(os.environ, {
                "KEEL_TOOLS": str(self.tools),
                "PATH": str(self.path_bin)}):
            self.assertEqual(fleet_secrets.find_tool("keel-fake-tool"), expected)

    def test_a_missing_tool_is_an_error(self):
        with mock.patch.dict(os.environ, {
                "KEEL_TOOLS": str(self.tools),
                "PATH": str(self.path_bin)}):
            with self.assertRaises(fleet_secrets.SecretsError):
                fleet_secrets.find_tool("keel-fake-tool")


class OnboardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.home = root / "home"
        self.home.mkdir()
        self.fleet = root / "fleet"
        self.fleet.mkdir()
        (self.fleet / "fleet.yaml").write_text(FLEET_YAML)
        self.token_path = self.home / ".config/keel/tokens/fleet.age"
        self.argv_log = root / "bws-argv.jsonl"
        self.values = {
            "github-token": SECRET_VALUE,
            "proxmox-api-token": OTHER_SECRET_VALUE,
        }

        self.key = root / "age-key.txt"
        generated = subprocess.run(
            [AGE_KEYGEN, "-o", str(self.key)],
            capture_output=True, text=True)
        self.assertEqual(0, generated.returncode, generated.stderr)

        self.tools_bin = root / "tools" / "bin"
        self.tools_bin.mkdir(parents=True)
        for name, real in (("age", AGE), ("age-keygen", AGE_KEYGEN)):
            os.symlink(real, self.tools_bin / name)
        pinned_python = TOOLS / "bin" / "python3"
        if pinned_python.is_file():
            os.symlink(pinned_python, self.tools_bin / "python3")
        write_executable(self.tools_bin / "bws", BWS_STUB)
        self.stub_bin = root / "bin"
        self.stub_bin.mkdir()
        path = os.pathsep.join([
            str(self.stub_bin),
            os.environ.get("PATH", ""),
        ])
        self.env = {
            "HOME": str(self.home),
            "PATH": path,
            "KEEL_TOOLS": str(root / "tools"),
            "KEEL_AGE_IDENTITY": str(self.key),
            "BWS_ARGV_LOG": str(self.argv_log),
            "BWS_VALUES": json.dumps(self.values),
            "BWS_FAIL": "0",
            "EXPECTED_TOKEN": TOKEN,
        }

    def run_onboard(self, *, token=TOKEN, env=None, unset=(), extra_args=()):
        environment = self.env.copy()
        if env:
            environment.update(env)
        for name in unset:
            environment.pop(name, None)
        return subprocess.run(
            [*ONBOARD_COMMAND, str(self.fleet), *extra_args],
            input=token + "\n",
            capture_output=True,
            text=True,
            env=environment,
            cwd=ROOT,
            timeout=120,
            start_new_session=True,
        )

    def run_onboard_ok(self, **kwargs):
        result = self.run_onboard(**kwargs)
        self.assertEqual(0, result.returncode, result.stderr)
        return result

    def use_environment(self, **overrides):
        environment = self.env.copy()
        environment.update(overrides)
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fleet_files(self):
        return {
            path.relative_to(self.fleet): path.read_bytes()
            for path in self.fleet.rglob("*") if path.is_file()
        }

    def argv_records(self):
        return [json.loads(line) for line in
                self.argv_log.read_text().splitlines()]

    def test_onboard_writes_an_encrypted_token_with_private_modes(self):
        before = self.fleet_files()

        self.run_onboard_ok()

        self.assertEqual(before, self.fleet_files())
        self.assertTrue(self.token_path.is_file())
        self.assertEqual(
            0o600, stat.S_IMODE(self.token_path.stat().st_mode))
        self.assertEqual(
            0o700, stat.S_IMODE(self.token_path.parent.stat().st_mode))
        self.assertNotIn(TOKEN.encode(), self.token_path.read_bytes())

    def test_token_and_secret_values_stay_out_of_output_and_argv(self):
        result = self.run_onboard_ok()

        combined = result.stdout + result.stderr
        self.assertNotIn(TOKEN, combined)
        self.assertNotIn(SECRET_VALUE, combined)
        self.assertNotIn(OTHER_SECRET_VALUE, combined)
        self.assertIn("verified github-token", result.stdout)

        records = self.argv_records()
        self.assertTrue(records)
        for record in records:
            self.assertTrue(record["token_ok"])
            for argument in record["argv"]:
                self.assertNotIn(TOKEN, argument)
                self.assertNotIn(SECRET_VALUE, argument)
                self.assertNotIn(OTHER_SECRET_VALUE, argument)

    def test_a_bad_token_on_a_fresh_onboard_leaves_no_token(self):
        result = self.run_onboard(token=OTHER_TOKEN)

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.token_path.exists())

        self.use_environment()
        with self.assertRaises(fleet_secrets.NotOnboarded) as caught:
            fleet_secrets.unlock(self.fleet)
        self.assertIn(
            "this machine isn't onboarded for fleet; run keel-onboard",
            str(caught.exception))

    def test_replace_with_a_bad_token_keeps_the_working_token(self):
        self.run_onboard_ok()
        original = self.token_path.read_bytes()

        result = self.run_onboard(
            token=OTHER_TOKEN, extra_args=("--replace",))

        self.assertNotEqual(0, result.returncode)
        self.assertEqual(original, self.token_path.read_bytes())

        self.use_environment()
        values = fleet_secrets.unlock(self.fleet)
        self.assertEqual(SECRET_VALUE, values["github-token"])

    def test_unlock_returns_the_named_secrets(self):
        self.run_onboard_ok()
        self.use_environment()

        values = fleet_secrets.unlock(self.fleet)

        self.assertEqual(SECRET_VALUE, values["github-token"])
        self.assertEqual(OTHER_SECRET_VALUE, values["proxmox-api-token"])
        self.assertNotIn(SECRET_VALUE, repr(values))
        self.assertNotIn(OTHER_SECRET_VALUE, str(values))

    def test_unlock_without_a_token_fails_without_prompting(self):
        # A subprocess with empty stdin: a prompt would hang or fail it.
        script = textwrap.dedent(f"""\
            import importlib.util
            import sys

            spec = importlib.util.spec_from_file_location(
                "keel_fleet_secrets", {str(FLEET_SECRETS_LIB)!r})
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            try:
                module.unlock(sys.argv[1])
            except module.SecretsError as error:
                print(error, file=sys.stderr)
                sys.exit(1)
            """)

        result = subprocess.run(
            [sys.executable, "-c", script, str(self.fleet)],
            input="",
            capture_output=True,
            text=True,
            env=self.env,
            cwd=ROOT,
            timeout=120,
            start_new_session=True,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn(
            "this machine isn't onboarded for fleet; run keel-onboard",
            result.stderr)
        self.assertNotIn("Bitwarden machine token", result.stderr)

    def test_onboard_refuses_to_replace_without_the_flag(self):
        self.run_onboard_ok()
        original = self.token_path.read_bytes()

        refused = self.run_onboard(token=OTHER_TOKEN)

        self.assertNotEqual(0, refused.returncode)
        self.assertIn("--replace", refused.stderr)
        self.assertNotIn("Bitwarden machine token", refused.stderr)
        self.assertEqual(original, self.token_path.read_bytes())

        replaced = self.run_onboard(
            token=OTHER_TOKEN,
            env={"EXPECTED_TOKEN": OTHER_TOKEN},
            extra_args=("--replace",))
        self.assertEqual(0, replaced.returncode, replaced.stderr)
        self.assertNotIn(OTHER_TOKEN.encode(), self.token_path.read_bytes())

    def test_a_failing_bws_cannot_leak_values_through_an_error(self):
        self.run_onboard_ok()
        self.use_environment(BWS_FAIL="1")

        with self.assertRaises(fleet_secrets.SecretsError) as caught:
            fleet_secrets.unlock(self.fleet)

        message = str(caught.exception)
        self.assertIn("bws failed", message)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn(SECRET_VALUE, message)
        self.assertNotIn(OTHER_SECRET_VALUE, message)

    def test_a_stray_software_identity_does_not_bypass_the_yubikey(self):
        identity = self.home / ".config/keel/identity"
        identity.parent.mkdir(parents=True)
        identity.write_text(self.key.read_text())
        write_executable(self.stub_bin / "systemctl", "#!/bin/sh\nexit 1\n")

        result = self.run_onboard(unset=("KEEL_AGE_IDENTITY",))

        self.assertNotEqual(0, result.returncode)
        self.assertIn("pcscd", result.stderr)

    def test_a_plugin_list_failure_names_the_fix(self):
        write_executable(self.stub_bin / "systemctl", "#!/bin/sh\nexit 0\n")
        write_executable(
            self.tools_bin / "age-plugin-yubikey", "#!/bin/sh\nexit 1\n")

        result = self.run_onboard(unset=("KEEL_AGE_IDENTITY",))

        self.assertNotEqual(0, result.returncode)
        self.assertIn("could not read the YubiKey", result.stderr)
        self.assertIn(
            "age-plugin-yubikey --generate --touch-policy always",
            result.stderr)

    def test_bws_config_opts_out_of_state_files(self):
        self.use_environment()

        config = fleet_secrets._bws_config_with_state_opt_out()

        self.assertIn('state_opt_out = "true"', config)
        self.assertIn(
            'server_base = "https://vault.bitwarden.com"', config)

    def test_bws_config_keeps_user_profiles_and_disables_state(self):
        bws_config = self.home / ".config/bws/config"
        bws_config.parent.mkdir(parents=True)
        bws_config.write_text(
            '[profiles.work]\n'
            'server_base = "https://bws.example"\n'
            'state_opt_out = "false"\n')
        self.use_environment()

        config = fleet_secrets._bws_config_with_state_opt_out()

        self.assertIn("[profiles.work]", config)
        self.assertIn('server_base = "https://bws.example"', config)
        self.assertIn("[profiles.default]", config)
        self.assertNotIn('state_opt_out = "false"', config)
        self.assertIn('state_opt_out = "true"', config)

    @unittest.skipUnless(BWS, "bws not available; build .#keel-tools")
    def test_real_bws_writes_no_state_file(self):
        self.use_environment(BWS_SERVER_URL="http://127.0.0.1:9")
        token = ("0.ec2c1d46-6a4b-4751-a310-af9601317f2d."
                 "C2IgxjjLF7qSshsbwe8JGcbM075YXw:"
                 "X8vbvA0bduihIDe/qrzIQQ==")

        with fleet_secrets._bws_environment(token) as env:
            subprocess.run(
                [BWS, "secret", "list",
                 "00000000-0000-4000-8000-000000000001"],
                env=env,
                capture_output=True,
                timeout=30,
                check=False,
            )

        self.assertFalse((self.home / ".config/bws/state").exists())

    def test_missing_pcscd_names_the_fix(self):
        write_executable(self.stub_bin / "systemctl", "#!/bin/sh\nexit 1\n")
        result = self.run_onboard(unset=("KEEL_AGE_IDENTITY",))

        self.assertNotEqual(0, result.returncode)
        self.assertIn("pcscd", result.stderr)
        self.assertIn("apt-get install pcscd", result.stderr)
        self.assertIn("systemctl enable --now pcscd", result.stderr)

    def test_an_absent_yubikey_names_the_fix(self):
        write_executable(self.stub_bin / "systemctl", "#!/bin/sh\nexit 0\n")
        write_executable(
            self.tools_bin / "age-plugin-yubikey", "#!/bin/sh\nexit 0\n")
        result = self.run_onboard(unset=("KEEL_AGE_IDENTITY",))

        self.assertNotEqual(0, result.returncode)
        self.assertIn("YubiKey", result.stderr)
        self.assertIn(
            "age-plugin-yubikey --generate --touch-policy always",
            result.stderr)


if __name__ == "__main__":
    unittest.main()
