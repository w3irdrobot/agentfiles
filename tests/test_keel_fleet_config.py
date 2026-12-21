"""keel/lib/fleet_config.py against temporary fleets and nodes JSON."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
FLEET_CONFIG = ROOT / "keel/lib/fleet_config.py"

NODES = {
    "builder-1": {
        "public_ip": "198.51.100.10",
        "admin_user": "fedora",
        "exec_user": "agent",
    },
    "builder-2": {
        "public_ip": "198.51.100.11",
        "admin_user": "fedora",
        "exec_user": "agent",
    },
}

DEFAULT_HOSTVARS = {
    "keel_enable_podman": True,
    "keel_enable_kache": True,
    "keel_enable_kache_remote": True,
    "keel_enable_git_signing": False,
    "keel_enable_claude": True,
    "keel_enable_codex": True,
    "keel_enable_agy": True,
    "keel_enable_maple": True,
    "keel_enable_paseo": True,
    "keel_enable_paseo_relay": False,
    "keel_enable_anytype": False,
    "keel_enable_gui": False,
    "keel_enable_playwright": False,
    "keel_enable_capstan": True,
    "keel_enable_agentfiles_pull_timer": True,
    "keel_nix_max_jobs": 2,
    "keel_nix_cores": 4,
    "keel_nix_min_free": "10737418240",
    "keel_nix_max_free": "21474836480",
    "keel_kache_max_size": "50GiB",
    "keel_kache_remote_prefix": "artifacts",
    "keel_cargo_jobs": 4,
    "keel_git_name": "",
    "keel_git_email": "",
}


class FleetConfigTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fleet = Path(temp.name) / "fleet"
        self.fleet.mkdir()

    def write_config(self, text):
        (self.fleet / "keel.yaml").write_text(textwrap.dedent(text))

    def run_config(self, nodes=None, config=None, nodes_file=False):
        if config is not None:
            self.write_config(config)
        nodes = NODES if nodes is None else nodes
        command = [sys.executable, str(FLEET_CONFIG), "--fleet", str(self.fleet)]
        stdin = json.dumps(nodes)
        if nodes_file:
            path = self.fleet / "nodes.json"
            path.write_text(stdin)
            command += ["--nodes-file", str(path)]
            stdin = ""
        return subprocess.run(
            command, input=stdin, capture_output=True, text=True
        )

    def assert_hostvars(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_invalid(self, result, *messages):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        for message in messages:
            self.assertIn(message, result.stderr)


class DefaultsTests(FleetConfigTestCase):
    def test_missing_keel_yaml_uses_built_in_defaults_for_every_node(self):
        hostvars = self.assert_hostvars(self.run_config())

        self.assertEqual(set(hostvars), set(NODES))
        for node_hostvars in hostvars.values():
            self.assertEqual(node_hostvars, DEFAULT_HOSTVARS)

    def test_empty_keel_yaml_uses_built_in_defaults(self):
        hostvars = self.assert_hostvars(self.run_config(config=""))

        self.assertEqual(hostvars["builder-1"], DEFAULT_HOSTVARS)

    def test_a_stray_keel_yml_is_not_read(self):
        (self.fleet / "keel.yml").write_text(
            "defaults:\n  git_name: Wrong\n  agy: false\n"
        )

        hostvars = self.assert_hostvars(self.run_config(config="""
            defaults:
              git_name: Alex
        """))

        self.assertEqual(hostvars["builder-1"]["keel_git_name"], "Alex")
        self.assertTrue(hostvars["builder-1"]["keel_enable_agy"])

    def test_nodes_can_come_from_a_file(self):
        hostvars = self.assert_hostvars(self.run_config(nodes_file=True))

        self.assertEqual(set(hostvars), set(NODES))

    def test_defaults_apply_to_every_node_and_node_overrides_win(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            defaults:
              git_name: Alex
              git_email: alex@example.com
              git_signing: true
              kache: false
              nix_max_jobs: 8
              paseo_relay: true
              anytype: true
            nodes:
              builder-2:
                agy: false
                maple: false
                paseo: false
                paseo_relay: false
                anytype: false
                cargo_jobs: 2
        """))

        first = hostvars["builder-1"]
        self.assertEqual(first["keel_git_name"], "Alex")
        self.assertEqual(first["keel_git_email"], "alex@example.com")
        self.assertTrue(first["keel_enable_git_signing"])
        self.assertFalse(first["keel_enable_kache"])
        self.assertEqual(first["keel_nix_max_jobs"], 8)
        self.assertTrue(first["keel_enable_agy"])
        self.assertTrue(first["keel_enable_maple"])
        self.assertTrue(first["keel_enable_paseo"])
        self.assertTrue(first["keel_enable_paseo_relay"])
        self.assertTrue(first["keel_enable_anytype"])
        self.assertEqual(first["keel_cargo_jobs"], 4)

        second = hostvars["builder-2"]
        self.assertEqual(second["keel_git_name"], "Alex")
        self.assertFalse(second["keel_enable_agy"])
        self.assertFalse(second["keel_enable_maple"])
        self.assertFalse(second["keel_enable_paseo"])
        self.assertFalse(second["keel_enable_paseo_relay"])
        self.assertFalse(second["keel_enable_anytype"])
        self.assertEqual(second["keel_cargo_jobs"], 2)
        self.assertFalse(second["keel_enable_kache"])

    def test_byte_settings_accept_integers_and_digit_strings(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            defaults:
              nix_min_free: 1073741824
              nix_max_free: "21474836480"
        """))

        self.assertEqual(hostvars["builder-1"]["keel_nix_min_free"], 1073741824)
        self.assertEqual(hostvars["builder-1"]["keel_nix_max_free"], "21474836480")


class ValidationTests(FleetConfigTestCase):
    def test_invalid_yaml_fails_cleanly(self):
        result = self.run_config(config="defaults: [\n")

        self.assert_invalid(result, "invalid YAML", "keel.yaml")

    def test_top_level_must_be_a_mapping(self):
        result = self.run_config(config="- just\n- a list\n")

        self.assert_invalid(result, "top level", "mapping")

    def test_unknown_top_level_keys_are_rejected(self):
        result = self.run_config(config="""
            defaults: {}
            node:
              builder-1: {}
        """)

        self.assert_invalid(result, "unknown top-level key", "node")

    def test_defaults_must_be_a_mapping(self):
        result = self.run_config(config="defaults: false\n")

        self.assert_invalid(result, "defaults", "mapping")

    def test_nodes_must_be_a_mapping(self):
        result = self.run_config(config="nodes: []\n")

        self.assert_invalid(result, "nodes", "mapping")

    def test_node_overrides_must_be_a_mapping(self):
        result = self.run_config(config="""
            nodes:
              builder-1: false
        """)

        self.assert_invalid(result, "nodes.builder-1", "mapping")

    def test_unknown_settings_are_rejected_in_defaults_and_nodes(self):
        for section in (
            "defaults:\n  nonsense: true\n",
            "nodes:\n  builder-1:\n    nonsense: true\n",
        ):
            with self.subTest(section=section):
                result = self.run_config(config=section)

                self.assert_invalid(result, "unknown setting", "nonsense")

    def test_node_not_in_tofu_output_is_rejected(self):
        result = self.run_config(config="""
            nodes:
              ghost:
                agy: false
        """)

        self.assert_invalid(result, "ghost", "not in the tofu nodes output")

    def test_non_string_node_names_are_rejected(self):
        result = self.run_config(config="""
            nodes:
              7:
                agy: false
        """)

        self.assert_invalid(result, "node names", "strings")

    def test_boolean_settings_reject_strings_and_ints(self):
        for value in ("yes please", 1, 0):
            with self.subTest(value=value):
                result = self.run_config(config=f"defaults:\n  podman: {value!r}\n")

                self.assert_invalid(result, "defaults.podman", "boolean")

    def test_gui_is_off_unless_a_node_turns_it_on(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            nodes:
              builder-2:
                gui: true
        """))

        self.assertIs(hostvars["builder-1"]["keel_enable_gui"], False)
        self.assertIs(hostvars["builder-2"]["keel_enable_gui"], True)

    def test_gui_rejects_a_string(self):
        result = self.run_config(config="nodes:\n  builder-1:\n    gui: 'yes'\n")

        self.assert_invalid(result, "nodes.builder-1.gui", "boolean")

    def test_playwright_is_off_unless_a_node_turns_it_on(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            nodes:
              builder-2:
                playwright: true
        """))

        self.assertIs(hostvars["builder-1"]["keel_enable_playwright"], False)
        self.assertIs(hostvars["builder-2"]["keel_enable_playwright"], True)

    def test_playwright_rejects_a_string(self):
        result = self.run_config(
            config="nodes:\n  builder-1:\n    playwright: 'yes'\n")

        self.assert_invalid(result, "nodes.builder-1.playwright", "boolean")

    def test_positive_integer_settings_reject_bools_and_non_positive_numbers(self):
        for value in ("4", 0, -1, True, 2.5):
            with self.subTest(value=value):
                result = self.run_config(
                    config=f"defaults:\n  nix_max_jobs: {value!r}\n"
                )

                self.assert_invalid(
                    result, "defaults.nix_max_jobs", "positive integer"
                )

    def test_string_settings_reject_other_types(self):
        for key, value in (("git_name", False), ("kache_max_size", 50)):
            with self.subTest(key=key):
                result = self.run_config(
                    config=f"defaults:\n  {key}: {value!r}\n"
                )

                self.assert_invalid(result, f"defaults.{key}", "string")

    def test_byte_settings_reject_bools_lists_and_negative_numbers(self):
        for value in (True, -1, "[1, 2]"):
            with self.subTest(value=value):
                result = self.run_config(
                    config=f"defaults:\n  nix_min_free: {value}\n"
                )

                self.assert_invalid(result, "defaults.nix_min_free", "byte count")

    def test_byte_settings_reject_size_strings(self):
        for value in ("20GiB", "10GB", "10 GB", "1e3", "", "١٢٣"):
            with self.subTest(value=value):
                result = self.run_config(
                    config=f"defaults:\n  nix_max_free: {value!r}\n"
                )

                self.assert_invalid(result, "defaults.nix_max_free", "byte count")

    def test_invalid_nodes_json_fails_cleanly(self):
        result = subprocess.run(
            [sys.executable, str(FLEET_CONFIG), "--fleet", str(self.fleet)],
            input="not json", capture_output=True, text=True,
        )

        self.assert_invalid(result, "invalid nodes JSON")

    def test_nodes_json_must_be_an_object(self):
        result = self.run_config(nodes=["builder-1"])

        self.assert_invalid(result, "nodes JSON", "object")

    def test_missing_nodes_json_fails_cleanly(self):
        result = subprocess.run(
            [sys.executable, str(FLEET_CONFIG), "--fleet", str(self.fleet)],
            input="", capture_output=True, text=True,
        )

        self.assert_invalid(result, "no nodes JSON")

    def test_missing_fleet_directory_fails_cleanly(self):
        missing = self.fleet / "missing"

        result = subprocess.run(
            [sys.executable, str(FLEET_CONFIG), "--fleet", str(missing)],
            input=json.dumps(NODES), capture_output=True, text=True,
        )

        self.assert_invalid(result, "fleet directory not found")


class CapstanBackendsTests(FleetConfigTestCase):
    DESIGN_EXAMPLE = """
        defaults:
          capstan_backends:
            github.com/w3irdrobot/agentfiles:
              backend: anytype
              space: Personal
    """
    DESIGN_EXAMPLE_MAPPING = {
        "github.com/w3irdrobot/agentfiles": {
            "backend": "anytype",
            "space": "Personal",
        }
    }

    def test_capstan_backends_is_absent_from_hostvars_by_default(self):
        hostvars = self.assert_hostvars(self.run_config())

        self.assertNotIn("keel_capstan_backends", hostvars["builder-1"])

    def test_accepts_the_designs_example_into_every_nodes_hostvars(self):
        hostvars = self.assert_hostvars(self.run_config(config=self.DESIGN_EXAMPLE))

        for node_hostvars in hostvars.values():
            self.assertEqual(
                node_hostvars["keel_capstan_backends"], self.DESIGN_EXAMPLE_MAPPING
            )

    def test_a_node_level_value_replaces_the_default_whole(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            defaults:
              capstan_backends:
                github.com/w3irdrobot/agentfiles:
                  backend: anytype
                  space: Personal
            nodes:
              builder-2:
                capstan_backends:
                  github.com/w3irdrobot/other-repo:
                    backend: anytype
                    space: Work
        """))

        self.assertEqual(
            hostvars["builder-1"]["keel_capstan_backends"],
            self.DESIGN_EXAMPLE_MAPPING,
        )
        self.assertEqual(
            hostvars["builder-2"]["keel_capstan_backends"],
            {"github.com/w3irdrobot/other-repo": {
                "backend": "anytype", "space": "Work",
            }},
        )

    def test_rejects_a_non_mapping_value_in_defaults_and_nodes(self):
        for config in (
            "defaults:\n  capstan_backends:\n    - backend: anytype\n",
            "nodes:\n  builder-1:\n    capstan_backends:\n      - backend: anytype\n",
        ):
            with self.subTest(config=config.splitlines()[0]):
                result = self.run_config(config=config)

                self.assert_invalid(result, "capstan_backends must be a mapping")

    def test_rejects_empty_and_non_string_repository_keys(self):
        # The YAML key as written, and how the error names it.
        cases = (
            ('""', "''"),
            ("7", "7"),
        )
        for key, shown in cases:
            with self.subTest(key=shown):
                result = self.run_config(config=f"""
                    defaults:
                      capstan_backends:
                        {key}:
                          backend: anytype
                """)

                self.assert_invalid(
                    result, "capstan_backends keys must be non-empty strings: " + shown
                )

    def test_rejects_an_entry_without_a_backend(self):
        for entry in ("space: Personal\n", "backend: \"\"\n"):
            with self.subTest(entry=entry.split(":")[0]):
                result = self.run_config(config=f"""
                    defaults:
                      capstan_backends:
                        github.com/w3irdrobot/agentfiles:
                          {entry}
                """)

                self.assert_invalid(
                    result,
                    "capstan_backends['github.com/w3irdrobot/agentfiles'] must "
                    "have a non-empty string backend",
                )

    def test_rejects_an_entry_that_is_not_a_mapping(self):
        result = self.run_config(config="""
            defaults:
              capstan_backends:
                github.com/w3irdrobot/agentfiles: anytype
        """)

        self.assert_invalid(
            result,
            "capstan_backends['github.com/w3irdrobot/agentfiles'] must be a mapping",
        )

    def test_rejects_a_non_string_entry_value(self):
        result = self.run_config(config="""
            defaults:
              capstan_backends:
                github.com/w3irdrobot/agentfiles:
                  backend: anytype
                  space: 5
        """)

        self.assert_invalid(
            result,
            "capstan_backends['github.com/w3irdrobot/agentfiles'].space must "
            "be a string",
        )


class KacheRemoteTests(FleetConfigTestCase):
    def test_defaults_and_node_overrides_control_remote_and_prefix(self):
        hostvars = self.assert_hostvars(self.run_config(config="""
            defaults:
              kache_remote: false
              kache_remote_prefix: "team/rust-cache"
            nodes:
              builder-2:
                kache_remote: true
                kache_remote_prefix: "v1.0/x86_64/artifacts_2"
        """))

        first = hostvars["builder-1"]
        self.assertIs(first["keel_enable_kache_remote"], False)
        self.assertEqual(first["keel_kache_remote_prefix"], "team/rust-cache")

        second = hostvars["builder-2"]
        self.assertIs(second["keel_enable_kache_remote"], True)
        self.assertEqual(
            second["keel_kache_remote_prefix"], "v1.0/x86_64/artifacts_2"
        )

    def test_kache_remote_rejects_non_booleans(self):
        for value in ("yes", "true", 1, 0):
            with self.subTest(value=value):
                result = self.run_config(
                    config=f"nodes:\n  builder-1:\n    kache_remote: {json.dumps(value)}\n"
                )

                self.assert_invalid(
                    result, "nodes.builder-1.kache_remote", "boolean"
                )

    def test_kache_remote_prefix_rejects_malformed_and_non_string_values(self):
        invalid_values = (
            "",
            "/artifacts",
            "artifacts/",
            "/artifacts/",
            "a//b",
            "a b",
            " artifacts",
            "artifacts ",
            "artifacts\n",
            "a:b",
            123,
            True,
            None,
            ["artifacts"],
        )
        for value in invalid_values:
            with self.subTest(value=value):
                result = self.run_config(
                    config=(
                        "defaults:\n"
                        f"  kache_remote_prefix: {json.dumps(value)}\n"
                    )
                )

                self.assert_invalid(
                    result, "defaults.kache_remote_prefix", "prefix"
                )


if __name__ == "__main__":
    unittest.main()
