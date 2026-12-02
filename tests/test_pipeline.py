"""Offline orchestration tests: no collector, network, or production model runs."""
import json
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from services.pipeline.runner import AlreadyRunning, exclusive_lock, publish_snapshot, run_pipeline


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.target = self.root / "production.json"
        self.target.write_text('{"last_good": 1}', encoding="utf-8")
        self.config = {
            "version": 1, "command_config_enabled": True, "state_dir": "state",
            "stages": {name: {"command": [sys.executable, "-c", "pass"]} for name in ("collect", "process", "infer")},
        }
        self.config["stages"]["publish"] = {"command": ["{python}", "-m", "services.pipeline", "publish", "--source", "{run_dir}/candidate.json", "--destination", str(self.target)]}
        self.config_path = self.root / "config.json"

    def run_config(self, **kwargs):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        return run_pipeline(self.config_path, root=self.root, **kwargs)

    def test_default_dry_run_and_not_configured_never_launch(self):
        with patch("services.pipeline.runner.subprocess.run") as launch:
            manifest, _ = self.run_config()
            self.assertEqual(manifest["status"], "dry-run")
            self.config["stages"]["infer"]["command"] = []
            manifest, _ = self.run_config(dry_run=False)
            self.assertEqual(manifest["status"], "not-configured")
            self.assertEqual(manifest["missing_stages"], ["infer"])
            launch.assert_not_called()

    def test_disabled_and_environment_preflight_never_launch(self):
        self.config["command_config_enabled"] = False
        with patch("services.pipeline.runner.subprocess.run") as launch:
            manifest, _ = self.run_config(dry_run=False)
            self.assertEqual(manifest["status"], "disabled")
            self.config["command_config_enabled"] = True
            self.config["stages"]["collect"]["required_env"] = ["PIPELINE_TEST_MISSING_VARIABLE"]
            with patch.dict(os.environ, {}, clear=True):
                manifest, path = self.run_config(dry_run=False)
            self.assertEqual(manifest["status"], "environment-missing")
            self.assertNotIn("PIPELINE_TEST_MISSING_VARIABLE", path.read_text(encoding="utf-8"))
            launch.assert_not_called()

    def test_failure_stops_later_stages_preserves_snapshot_and_redacts_manifest(self):
        secret = "credential-value-must-not-appear"
        self.config["stages"]["collect"]["command"].append(secret)
        with patch("services.pipeline.runner.subprocess.run", return_value=subprocess.CompletedProcess([], 7)) as launch:
            manifest, path = self.run_config(dry_run=False)
        self.assertEqual(manifest["status"], "failed")
        self.assertEqual([x["status"] for x in manifest["stages"]], ["failed", "skipped", "skipped", "skipped"])
        self.assertEqual(launch.call_count, 1)
        self.assertIs(launch.call_args.kwargs["shell"], False)
        self.assertEqual(json.loads(self.target.read_text()), {"last_good": 1})
        self.assertNotIn(secret, path.read_text(encoding="utf-8"))

    def test_lock_excludes_another_process_and_is_released(self):
        lock = self.root / "pipeline.lock"
        script = "from pathlib import Path; import sys; from services.pipeline.runner import exclusive_lock, AlreadyRunning\ntry:\n with exclusive_lock(Path(sys.argv[1])): pass\nexcept AlreadyRunning: sys.exit(3)"
        with exclusive_lock(lock):
            child = subprocess.run([sys.executable, "-c", script, str(lock)], capture_output=True, timeout=15)
            self.assertEqual(child.returncode, 3, child.stderr.decode())
        with exclusive_lock(lock):
            self.assertTrue(lock.exists())
        self.assertFalse(lock.exists())

    def test_atomic_publish_rejects_partial_and_retains_last_good_on_replace_failure(self):
        source = self.root / "candidate.json"
        source.write_text('{"partial":', encoding="utf-8")
        with self.assertRaises(ValueError):
            publish_snapshot(source, self.target)
        self.assertEqual(json.loads(self.target.read_text()), {"last_good": 1})
        source.write_text('{"foo": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            publish_snapshot(source, self.target)
        snapshot = {
            "mode": "historical-replay", "generatedAt": "2026-10-20T00:00:00Z", "origin": "2026-10-19T00:00:00Z",
            "reservoir": {"id": "test", "name": "test", "location": "test"},
            "models": {key: {"name": key, "unit": "m", "source": "test", "status": "unavailable", "origin": "2026-10-19T00:00:00Z",
                               "points": [{"time": "2026-10-19T00:00:00Z", "actual": 1, "predicted": None}]} for key in ("waterLevel", "rainfall", "release")},
        }
        source.write_text(json.dumps(snapshot), encoding="utf-8")
        with patch("services.pipeline.runner.os.replace", side_effect=OSError("unavailable")):
            with self.assertRaises(OSError):
                publish_snapshot(source, self.target)
        self.assertEqual(json.loads(self.target.read_text()), {"last_good": 1})
        self.assertEqual(list(self.root.glob(".pipeline-*")), [])
        publish_snapshot(source, self.target)
        self.assertEqual(json.loads(self.target.read_text()), snapshot)
        origin = datetime(2026, 10, 19, tzinfo=timezone.utc)
        for model in snapshot["models"].values():
            model["status"] = "ready"
            model["points"] = [{"time": (origin + timedelta(minutes=10 * i)).isoformat(), "actual": None, "predicted": 2.0} for i in range(73)]
        source.write_text(json.dumps(snapshot), encoding="utf-8")
        publish_snapshot(source, self.target)
        good = self.target.read_bytes()
        for mutation in ("missing-step", "nan", "wrong-origin", "duplicate"):
            invalid = json.loads(json.dumps(snapshot))
            model = invalid["models"]["waterLevel"]
            if mutation == "missing-step":
                model["points"].pop()
            elif mutation == "nan":
                model["points"][0]["predicted"] = float("nan")
            elif mutation == "wrong-origin":
                model["origin"] = "2026-10-19T00:10:00Z"
            else:
                model["points"][1]["time"] = model["points"][0]["time"]
            source.write_text(json.dumps(invalid), encoding="utf-8")
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                publish_snapshot(source, self.target)
            self.assertEqual(self.target.read_bytes(), good)


if __name__ == "__main__":
    unittest.main()
