"""Hermetic tests for custom remote STT (mocked HTTP)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import unittest
from unittest import mock

import requests

from app import pipeline, stt_router
from app.pipeline import TranscriptionError


class _FakeResp:
    def __init__(self, status_code=200, payload=None, text="", json_error=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class TestTranscribeCustom(unittest.TestCase):
    def setUp(self):
        # Reset pooled session so our stub is honoured.
        pipeline._SESSION = None
        pipeline._SESSION_FOR = None

    def tearDown(self):
        pipeline._SESSION = None
        pipeline._SESSION_FOR = None

    def _patch_http(self, post):
        stub = mock.Mock()
        stub.Session = mock.Mock(return_value=stub)
        stub.post = post
        return mock.patch.object(pipeline, "requests", stub)

    def test_success(self):
        def post(url, data=None, headers=None, timeout=None):
            self.assertEqual(url, "http://your-server:8000/transcribe")
            self.assertEqual(headers.get("Content-Type"), "audio/wav")
            self.assertEqual(data, b"RIFF-wav")
            return _FakeResp(200, {"text": " hello world "})

        with self._patch_http(post):
            text = pipeline.transcribe_custom(b"RIFF-wav", "http://your-server:8000/transcribe")
        self.assertEqual(text, "hello world")

    def test_empty_text_is_valid(self):
        def post(*a, **k):
            return _FakeResp(200, {"text": ""})

        with self._patch_http(post):
            text = pipeline.transcribe_custom(b"x", "http://example.test/stt")
        self.assertEqual(text, "")

    def test_http_error(self):
        def post(*a, **k):
            return _FakeResp(500, {"error": "boom"}, text='{"error":"boom"}')

        with self._patch_http(post):
            with self.assertRaises(TranscriptionError) as cm:
                pipeline.transcribe_custom(b"x", "http://example.test/stt")
        self.assertIn("500", str(cm.exception))
        self.assertIn("boom", str(cm.exception))

    def test_unreachable(self):
        def post(*a, **k):
            raise requests.ConnectionError("connection refused")

        # Use real RequestException path: patch _http().post to raise
        with mock.patch.object(pipeline, "_http") as http:
            http.return_value.post.side_effect = requests.ConnectionError("connection refused")
            with self.assertRaises(TranscriptionError) as cm:
                pipeline.transcribe_custom(b"x", "http://127.0.0.1:9/transcribe")
        self.assertIn("Could not reach custom STT", str(cm.exception))

    def test_missing_url(self):
        with self.assertRaises(TranscriptionError) as cm:
            pipeline.transcribe_custom(b"x", "  ")
        self.assertIn("No custom STT URL", str(cm.exception))


class TestSTTRouterCustom(unittest.TestCase):
    def test_custom_preferred(self):
        r = stt_router.transcribe(
            b"x",
            {"offline_mode": False, "stt_mode": "custom", "stt_custom_url": "http://x/t"},
            {"groq": "k"},
            cloud=lambda *a, **k: "cloud",
            local=lambda *a, **k: "local",
            custom=lambda *a, **k: "custom text",
            local_available=lambda p: "onnx",
            sleep=lambda s: None,
        )
        self.assertEqual(r.text, "custom text")
        self.assertEqual(r.engine, "custom")

    def test_offline_mode_overrides_custom(self):
        r = stt_router.transcribe(
            b"x",
            {"offline_mode": True, "stt_mode": "custom"},
            {"groq": "k"},
            cloud=lambda *a, **k: "cloud",
            local=lambda *a, **k: "local text",
            custom=lambda *a, **k: "custom",
            local_available=lambda p: "onnx",
            sleep=lambda s: None,
        )
        self.assertEqual(r.text, "local text")
        self.assertEqual(r.engine, "local:onnx")

    def test_custom_falls_back_to_local(self):
        def custom(*a, **k):
            raise TranscriptionError("Could not reach custom STT: timed out")

        r = stt_router.transcribe(
            b"x",
            {"offline_mode": False, "stt_mode": "custom", "stt_auto_fallback": True,
             "stt_cloud_retries": 0},
            {"groq": "k"},
            cloud=lambda *a, **k: "cloud",
            local=lambda *a, **k: "local text",
            custom=custom,
            local_available=lambda p: "faster-whisper",
            sleep=lambda s: None,
        )
        self.assertEqual(r.text, "local text")
        self.assertEqual(r.engine, "local:faster-whisper")

    def test_custom_empty_transcript_ok(self):
        r = stt_router.transcribe(
            b"x",
            {"offline_mode": False, "stt_mode": "custom"},
            {"groq": ""},
            custom=lambda *a, **k: "",
            local_available=lambda p: None,
            sleep=lambda s: None,
        )
        self.assertEqual(r.text, "")
        self.assertEqual(r.engine, "custom")


if __name__ == "__main__":
    unittest.main()
