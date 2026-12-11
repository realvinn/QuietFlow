"""Unit tests for app.hardware — pure-stdlib hardware survey + recommendation.

Runs headless on any OS / CI: needs no GPU, psutil, or onnxruntime.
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

from app import hardware


class TestSurvey(unittest.TestCase):
    def test_survey_shape(self):
        s = hardware.survey()
        # The module promises all keys are always present.
        for key in ("os", "cpu_cores", "ram_gb", "accelerators"):
            self.assertIn(key, s)
        self.assertIsInstance(s["os"], str)
        self.assertIsInstance(s["cpu_cores"], int)
        self.assertIsInstance(s["accelerators"], list)
        # ram_gb is a number or None — never raises.
        self.assertTrue(s["ram_gb"] is None or isinstance(s["ram_gb"], (int, float)))

    def test_survey_is_stable(self):
        self.assertEqual(set(hardware.survey()), set(hardware.survey()))


class TestRecommend(unittest.TestCase):
    def _rec(self, cores, ram, accel):
        return hardware.recommend({"os": "Test", "cpu_cores": cores,
                                   "ram_gb": ram, "accelerators": accel})

    def test_keys_present(self):
        rec = self._rec(4, 8, [])
        for key in ("tier", "engine", "sizes", "recommended_size",
                    "accelerators", "pip", "summary", "survey"):
            self.assertIn(key, rec)

    def test_strong_with_gpu_uses_onnx(self):
        rec = self._rec(8, 16, ["CUDA"])
        self.assertEqual(rec["tier"], "strong")
        self.assertEqual(rec["engine"], "onnx")
        self.assertEqual(rec["pip"], "onnx-asr[hub]")
        self.assertEqual(rec["recommended_size"], "small")
        self.assertIn("medium", rec["sizes"])

    def test_strong_no_gpu_uses_faster_whisper(self):
        rec = self._rec(8, 16, [])
        self.assertEqual(rec["tier"], "strong")
        self.assertEqual(rec["engine"], "faster-whisper")
        self.assertEqual(rec["pip"], "faster-whisper")
        self.assertEqual(rec["recommended_size"], "base")

    def test_medium_tier(self):
        rec = self._rec(4, 8, [])
        self.assertEqual(rec["tier"], "medium")
        self.assertEqual(rec["engine"], "faster-whisper")
        self.assertEqual(rec["recommended_size"], "base")
        self.assertEqual(rec["sizes"], ["tiny", "base", "small"])

    def test_light_tier(self):
        rec = self._rec(2, 4, [])
        self.assertEqual(rec["tier"], "light")
        self.assertEqual(rec["recommended_size"], "tiny")
        self.assertEqual(rec["sizes"], ["tiny", "base"])

    def test_gpu_but_weak_box_keeps_onnx_engine(self):
        # Engine follows the accelerator; the size tier follows CPU/RAM.
        rec = self._rec(2, 4, ["DirectML"])
        self.assertEqual(rec["engine"], "onnx")     # an accelerator is present
        self.assertEqual(rec["tier"], "light")       # but the box is weak
        self.assertEqual(rec["recommended_size"], "tiny")

    def test_unknown_ram_is_not_treated_as_light(self):
        rec = self._rec(4, None, [])
        self.assertEqual(rec["tier"], "medium")

    def test_recommended_size_is_offered_and_valid(self):
        for cores, ram, accel in [(8, 16, ["CUDA"]), (8, 16, []),
                                  (4, 8, []), (2, 4, []), (4, None, [])]:
            rec = self._rec(cores, ram, accel)
            self.assertIn(rec["recommended_size"], rec["sizes"])
            for sz in rec["sizes"]:
                self.assertIn(sz, ["tiny", "base", "small", "medium"])

    def test_summary_mentions_tier(self):
        rec = self._rec(8, 16, ["CUDA"])
        self.assertIsInstance(rec["summary"], str)
        self.assertIn(rec["tier"], rec["summary"])

    def test_recommend_with_no_arg_does_not_raise(self):
        rec = hardware.recommend()
        self.assertIn(rec["engine"], ("onnx", "faster-whisper"))


if __name__ == "__main__":
    unittest.main()
