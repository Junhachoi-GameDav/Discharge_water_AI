import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.runtime_config import DEFAULTS, config_file, configured_path, load_config, setting


class RuntimeConfigTests(unittest.TestCase):
    def test_missing_default_config_uses_shared_legacy_defaults(self):
        self.assertEqual(DEFAULTS["schemaVersion"], 1)
        self.assertEqual(DEFAULTS["collection"]["intervalMinutes"], 10)
        self.assertEqual(DEFAULTS["paths"]["training"], "output/processed_training")
        self.assertNotIn("waterPolicy", DEFAULTS["paths"])
        self.assertNotIn("releasePolicy", DEFAULTS["paths"])
        self.assertEqual(setting("collection", "wrmsUrl", config=DEFAULTS), DEFAULTS["collection"]["wrmsUrl"])

    def test_explicit_missing_config_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "does not exist"):
                load_config(Path(folder) / "missing.json")

    def test_relative_paths_are_resolved_from_config_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "runtime.json"
            source.write_text(json.dumps({"schemaVersion": 1, "paths": {"output": "var/data", "training": "inputs/monthly"}}), encoding="utf-8")
            config = load_config(source)
            self.assertEqual(configured_path("output", config=config, source_path=source), (Path(folder) / "var/data").resolve())
            self.assertEqual(configured_path("training", config=config, source_path=source), (Path(folder) / "inputs/monthly").resolve())

    def test_environment_override_selects_config_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "custom.json"
            source.write_text(json.dumps({"schemaVersion": 1, "collection": {"intervalMinutes": 15}}), encoding="utf-8")
            with patch.dict(os.environ, {"HYDRO_CONFIG_FILE": str(source)}):
                self.assertEqual(load_config()["collection"]["intervalMinutes"], 15)
            relative_to_repo = Path('tests/runtime-config-temp.json')
            with patch.dict(os.environ, {"HYDRO_CONFIG_FILE": str(relative_to_repo)}):
                self.assertEqual(config_file().parent, (Path(__file__).resolve().parents[1] / "tests").resolve())

    def test_rejects_wrong_schema_invalid_interval_and_non_http_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "runtime.json"
            for payload in ({"schemaVersion": 2}, {"schemaVersion": True}, {"schemaVersion": 1, "collection": {"intervalMinutes": True}}, {"schemaVersion": 1, "collection": {"wrmsUrl": "file:///tmp/source"}}):
                source.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(source)


if __name__ == "__main__":
    unittest.main()
