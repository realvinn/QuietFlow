"""Unit tests for app.local_stt engine selection.

faster-whisper / onnx-asr are NOT installed in CI, so we monkeypatch the
availability probe (`_have`) to test the selection logic in isolation. Only
stdlib is imported at module load, so this is safe on the Linux CI job.
    python3 -m unittest discover -s tests -t .
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
# Every test file here carries an `if __name__ == "__main__"` block promising
# direct execution, but running one directly puts tests/ on sys.path instead of
# the repo root, so `import app` failed in all of them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import unittest

from app import local_stt


def _fake_have(*installed):
    names = set(installed)
    return lambda mod: mod in names


class TestResolveEngine(unittest.TestCase):
    def setUp(self):
        self._orig_have = local_stt._have

    def tearDown(self):
        local_stt._have = self._orig_have

    def test_auto_prefers_faster_whisper(self):
        local_stt._have = _fake_have("faster_whisper", "onnx_asr")
        self.assertEqual(local_stt.resolve_engine("auto"), "faster-whisper")

    def test_auto_falls_back_to_onnx(self):
        local_stt._have = _fake_have("onnx_asr")
        self.assertEqual(local_stt.resolve_engine("auto"), "onnx")

    def test_auto_none_when_nothing_installed(self):
        local_stt._have = _fake_have()
        self.assertIsNone(local_stt.resolve_engine("auto"))

    def test_explicit_faster_whisper(self):
        local_stt._have = _fake_have("faster_whisper")
        self.assertEqual(local_stt.resolve_engine("faster-whisper"), "faster-whisper")
        local_stt._have = _fake_have("onnx_asr")  # requested but not installed
        self.assertIsNone(local_stt.resolve_engine("faster-whisper"))

    def test_explicit_onnx(self):
        local_stt._have = _fake_have("onnx_asr")
        self.assertEqual(local_stt.resolve_engine("onnx"), "onnx")
        local_stt._have = _fake_have("faster_whisper")  # requested but not installed
        self.assertIsNone(local_stt.resolve_engine("onnx"))

    def test_underscore_and_case_are_normalized(self):
        local_stt._have = _fake_have("faster_whisper")
        self.assertEqual(local_stt.resolve_engine("Faster_Whisper"), "faster-whisper")

    def test_none_pref_behaves_like_auto(self):
        local_stt._have = _fake_have("faster_whisper")
        self.assertEqual(local_stt.resolve_engine(None), "faster-whisper")

    def test_available_reflects_resolution(self):
        local_stt._have = _fake_have("faster_whisper")
        self.assertTrue(local_stt.available("auto"))
        local_stt._have = _fake_have()
        self.assertFalse(local_stt.available("auto"))


class TestOnnxModelId(unittest.TestCase):
    def test_size_maps_to_whisper_id(self):
        self.assertEqual(local_stt._onnx_model_id("tiny", ""), "onnx-community/whisper-tiny")
        self.assertEqual(local_stt._onnx_model_id("medium", ""), "onnx-community/whisper-medium")

    def test_unknown_size_falls_back_to_base(self):
        self.assertEqual(local_stt._onnx_model_id("ginormous", ""),
                         local_stt._ONNX_WHISPER["base"])

    def test_explicit_override_wins(self):
        self.assertEqual(local_stt._onnx_model_id("tiny", "my/custom-model"), "my/custom-model")


if __name__ == "__main__":
    unittest.main()
