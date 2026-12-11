"""First-run config bootstrap and the 'no personal server baked in' guarantee."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config as cfgmod

ROOT = Path(__file__).resolve().parent.parent


class TestEnsureConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg_path = self.dir / "config.json"
        self.example = self.dir / "config.example.json"
        self.patches = [mock.patch.object(cfgmod, "CONFIG_PATH", self.cfg_path),
                        mock.patch.object(cfgmod, "EXAMPLE_CONFIG_PATH", self.example)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_copies_example_when_missing(self):
        self.example.write_text(json.dumps({"hotkey": ["right ctrl"]}), encoding="utf-8")
        self.assertTrue(cfgmod.ensure_config())
        self.assertEqual(cfgmod.load_config()["hotkey"], ["right ctrl"])

    def test_falls_back_to_defaults_without_example(self):
        self.assertTrue(cfgmod.ensure_config())
        data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(data["stt_custom_url"], "")

    def test_never_overwrites_existing_config(self):
        self.cfg_path.write_text(json.dumps({"language": "de"}), encoding="utf-8")
        self.example.write_text(json.dumps({"language": "en"}), encoding="utf-8")
        self.assertFalse(cfgmod.ensure_config())
        self.assertEqual(cfgmod.load_config()["language"], "de")

    def test_broken_example_does_not_raise(self):
        self.example.write_text("{not json", encoding="utf-8")
        self.assertFalse(cfgmod.ensure_config())
        self.assertIn("hotkey", cfgmod.load_config())


class TestNoBuiltInServer(unittest.TestCase):
    def test_defaults_have_no_custom_server(self):
        self.assertEqual(cfgmod.DEFAULTS["stt_custom_url"], "")

    def test_example_has_no_custom_server(self):
        # Blank, not a placeholder: config.json is copied from the example on first
        # run, and a blank URL gives the clear "No custom STT URL set" message.
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("stt_custom_url", ""), "")
        self.assertNotEqual(cfg.get("stt_mode"), "custom")
        for value in map(str, cfg.values()):
            self.assertIsNone(re.search(
                r"\b(10\.\d+|192\.168|172\.(1[6-9]|2\d|3[01])|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d+",
                value), value)


if __name__ == "__main__":
    unittest.main()
