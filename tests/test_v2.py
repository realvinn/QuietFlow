"""v2 tests: STT auto-fallback router, history rotation + pending audio, the
pipeline.process LLM path (the big v1 coverage gap), check_llm, VAD fail-open,
installer logic, and the opt-in whisper.cpp engine selection. All hermetic."""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
# Every test file here carries an `if __name__ == "__main__"` block promising
# direct execution, but running one directly puts tests/ on sys.path instead of
# the repo root, so `import app` failed in all of them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import tempfile
import unittest
from pathlib import Path

from app import install, local_stt, pipeline, stt_router, updater, vad
from app.pipeline import TranscriptionError
from app.store import Store


# ----------------------------- STT router --------------------------------
class TestSTTRouter(unittest.TestCase):
    def _ok_cloud(self, *a, **k): return "cloud text"
    def _ok_local(self, *a, **k): return "local text"

    def test_online_cloud_ok(self):
        r = stt_router.transcribe(b"x", {"offline_mode": False}, {"groq": "k"},
                                  cloud=self._ok_cloud, local=self._ok_local,
                                  local_available=lambda p: "faster-whisper", sleep=lambda s: None)
        self.assertEqual(r.text, "cloud text")
        self.assertEqual(r.engine, "cloud")

    def test_online_falls_back_to_local_after_transient(self):
        tries = {"n": 0}
        def cloud(*a, **k):
            tries["n"] += 1
            raise TranscriptionError("Groq error 503: temporarily unavailable")
        r = stt_router.transcribe(b"x", {"offline_mode": False, "stt_cloud_retries": 1},
                                  {"groq": "k"}, cloud=cloud, local=self._ok_local,
                                  local_available=lambda p: "onnx", sleep=lambda s: None)
        self.assertEqual(r.text, "local text")
        self.assertEqual(r.engine, "local:onnx")
        self.assertEqual(tries["n"], 2)  # initial + 1 retry on a transient error

    def test_total_failure_returns_none_and_transient_flag(self):
        def cloud(*a, **k):
            raise TranscriptionError("Could not reach Groq: timed out")
        r = stt_router.transcribe(b"x", {"offline_mode": False}, {"groq": "k"},
                                  cloud=cloud, local=self._ok_local,
                                  local_available=lambda p: None, sleep=lambda s: None)
        self.assertIsNone(r.text)
        self.assertTrue(r.transient)

    def test_non_transient_cloud_error_not_retried(self):
        tries = {"n": 0}
        def cloud(*a, **k):
            tries["n"] += 1
            raise TranscriptionError("No Groq API key set.")
        r = stt_router.transcribe(b"x", {"offline_mode": False, "stt_cloud_retries": 3},
                                  {"groq": ""}, cloud=cloud, local=self._ok_local,
                                  local_available=lambda p: None, sleep=lambda s: None)
        self.assertEqual(tries["n"], 1)  # not retried — not transient
        self.assertIsNone(r.text)

    def test_offline_uses_local_only(self):
        seen = {"cloud": 0}
        def cloud(*a, **k):
            seen["cloud"] += 1
            return "cloud"
        r = stt_router.transcribe(b"x", {"offline_mode": True}, {"groq": "k"},
                                  cloud=cloud, local=self._ok_local,
                                  local_available=lambda p: "onnx", sleep=lambda s: None)
        self.assertEqual(r.text, "local text")
        self.assertEqual(seen["cloud"], 0)  # privacy: never touched the cloud

    def test_offline_no_cloud_fallback_by_default(self):
        def local(*a, **k): raise RuntimeError("model missing")
        r = stt_router.transcribe(b"x", {"offline_mode": True}, {"groq": "k"},
                                  cloud=self._ok_cloud, local=local,
                                  local_available=lambda p: "onnx", sleep=lambda s: None)
        self.assertIsNone(r.text)  # stayed local (private), did not fall to cloud

    def test_offline_cloud_fallback_when_opted_in(self):
        def local(*a, **k): raise RuntimeError("model missing")
        r = stt_router.transcribe(b"x", {"offline_mode": True, "offline_cloud_fallback": True},
                                  {"groq": "k"}, cloud=self._ok_cloud, local=local,
                                  local_available=lambda p: "onnx", sleep=lambda s: None)
        self.assertEqual(r.engine, "cloud")

    def test_is_transient(self):
        self.assertTrue(stt_router.is_transient("Groq error 503"))
        self.assertTrue(stt_router.is_transient("could not reach Groq"))
        self.assertFalse(stt_router.is_transient("No Groq API key set"))


# ----------------------------- store --------------------------------------
class TestStore(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_rotation_preserves_everything(self):
        s = Store(self.dir, max_history=100)
        for i in range(250):
            s.add_history(f"r{i}", f"t{i}", {"total": 0.1})
        s._maybe_rotate_locked()
        live = (self.dir / "history.jsonl").read_text().splitlines()
        arch = (self.dir / "history.archive.jsonl").read_text().splitlines()
        self.assertEqual(len(live), 100)
        self.assertEqual(len(live) + len(arch), 250)  # nothing deleted
        self.assertIn("t249", live[-1])
        self.assertIn("t0", arch[0])

    def test_unlimited_never_rotates(self):
        s = Store(self.dir, max_history=0)
        for i in range(50):
            s.add_history("r", "t")
        self.assertFalse(s._maybe_rotate_locked())

    def test_pending_audio(self):
        s = Store(self.dir, max_history=100)
        self.assertIsNone(s.save_pending_audio(b""))         # nothing to save
        p = s.save_pending_audio(b"WAVBYTES", "Groq 503")
        self.assertTrue(p.exists())
        self.assertEqual(s.pending_count(), 1)

    def test_recent_newest_first_and_edit_delete(self):
        s = Store(self.dir, max_history=0)
        for i in range(5):
            s.add_history(f"r{i}", f"t{i}")
        rec = s.recent(3)
        self.assertEqual([e["text"] for e in rec], ["t4", "t3", "t2"])
        self.assertTrue(s.edit_history(rec[0]["_line"], "edited"))
        self.assertTrue(s.delete_history(rec[0]["_line"]))


# ----------------------------- pipeline.process (the big gap) -------------
class TestPipelineProcess(unittest.TestCase):
    def test_process_returns_llm_output(self):
        clean = "I think we should move the meeting to Thursday."
        pipeline._chat = staticmethod(lambda *a, **k: clean)  # patched on module
        import app.pipeline as P
        P._chat = lambda *a, **k: clean
        tm = {}
        out = P.process("um i think we should move the meeting to thursday",
                        {"format_with_llm": True, "cleanup_strength": "standard"},
                        "groq", "model", {"groq": "k"}, timings=tm)
        self.assertEqual(out, clean)
        self.assertTrue(tm["llm_used"])

    def test_process_llm_failure_falls_back_to_raw(self):
        import app.pipeline as P
        def boom(*a, **k): raise RuntimeError("ollama down")
        P._chat = boom
        tm = {}
        out = P.process("um the raw text here that must survive",
                        {"format_with_llm": True}, "ollama", "m", {}, timings=tm)
        self.assertIn("raw text here that must survive", out.lower())  # content preserved
        self.assertFalse(tm["llm_used"])
        self.assertIn("llm_error", tm)

    def test_process_anti_omission_falls_back_when_overcompressed(self):
        import app.pipeline as P
        P._chat = lambda *a, **k: "Hi."   # answers far too short -> guard trips both times
        tm = {}
        long = ("so basically what i wanted to say is that the quarterly numbers "
                "came in higher than expected and we should celebrate the whole team")
        out = P.process(long, {"format_with_llm": True, "cleanup_strength": "standard"},
                        "groq", "m", {"groq": "k"}, timings=tm)
        self.assertIn("quarterly numbers", out.lower())  # recovered full text, not "Hi."
        self.assertFalse(tm["llm_used"])

    def test_force_raw_skips_llm(self):
        import app.pipeline as P
        P._chat = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call LLM"))
        tm = {}
        out = P.process("hello world", {"format_with_llm": True}, "groq", "m",
                        {"groq": "k"}, timings=tm, force_raw=True)
        self.assertIn("hello world", out.lower())
        self.assertFalse(tm["llm_used"])


# ----------------------------- check_llm ----------------------------------
class TestCheckLLM(unittest.TestCase):
    def test_groq_key_states(self):
        self.assertFalse(pipeline.check_llm("groq", {}, {"groq": ""})[0])
        self.assertTrue(pipeline.check_llm("groq", {}, {"groq": "gsk_x"})[0])

    def test_ollama_no_models(self):
        class _FakeRequests:
            class RequestException(Exception):
                pass
            @staticmethod
            def get(*a, **k):
                class _R:
                    def json(self_inner): return {"models": []}
                return _R()
        orig = pipeline.requests
        pipeline.requests = _FakeRequests
        try:
            ok, msg = pipeline.check_llm("ollama", {"ollama_url": "http://x"}, {})
            self.assertFalse(ok)
            self.assertIn("no model", msg.lower())
        finally:
            pipeline.requests = orig


# ----------------------------- VAD fail-open ------------------------------
class TestVadFailOpen(unittest.TestCase):
    def test_empty_bytes_is_not_speech(self):
        self.assertFalse(vad.has_speech(b""))

    def test_fails_open_when_session_unavailable(self):
        orig = vad._get_session
        vad._get_session = lambda: None
        try:
            self.assertTrue(vad.has_speech(vad._silent_wav(0.5)))  # can't analyze -> pass through
        finally:
            vad._get_session = orig

    def test_fails_open_on_garbage(self):
        orig = vad._get_session
        vad._get_session = lambda: None
        try:
            self.assertTrue(vad.has_speech(b"not a wav at all"))
        finally:
            vad._get_session = orig


# ----------------------------- installer logic ----------------------------
class TestInstaller(unittest.TestCase):
    def test_detect_keys(self):
        info = install.detect({})
        for k in ("os", "python_ok", "survey", "recommend", "disk_free_gb",
                  "ollama_up", "has_groq_key", "installed_engine"):
            self.assertIn(k, info)

    def test_verify_online_requires_key(self):
        self.assertFalse(install.verify_online({"has_groq_key": False})[0])
        self.assertTrue(install.verify_online({"has_groq_key": True})[0])

    def test_verify_offline_ram_gate(self):
        low = {"survey": {"ram_gb": 1.0}, "disk_free_gb": 50, "recommend": {"summary": ""}}
        self.assertFalse(install.verify_offline(low)[0])
        ok = {"survey": {"ram_gb": 8.0}, "disk_free_gb": 50, "recommend": {"summary": "ok"}}
        self.assertTrue(install.verify_offline(ok)[0])

    def test_imports_ok(self):
        self.assertTrue(install._imports_ok(("os", "sys"))[0])
        self.assertFalse(install._imports_ok(("definitely_not_a_module_xyz",))[0])


# ----------------------------- whisper.cpp opt-in -------------------------
class TestWhisperCppSelection(unittest.TestCase):
    def _mock(self, fw, ox, wc):
        return lambda mod: {"faster_whisper": fw, "onnx_asr": ox, "pywhispercpp": wc}.get(mod, False)

    def test_auto_unchanged_with_all_installed(self):
        orig = local_stt._have
        local_stt._have = self._mock(True, True, True)
        try:
            self.assertEqual(local_stt.resolve_engine("auto"), "faster-whisper")
            self.assertEqual(local_stt.resolve_engine("whispercpp"), "whispercpp")
            self.assertEqual(local_stt.resolve_engine("whisper.cpp"), "whispercpp")
        finally:
            local_stt._have = orig

    def test_whispercpp_only_is_last_resort(self):
        orig = local_stt._have
        local_stt._have = self._mock(False, False, True)
        try:
            self.assertEqual(local_stt.resolve_engine("auto"), "whispercpp")
            self.assertIsNone(local_stt.resolve_engine("onnx"))
        finally:
            local_stt._have = orig


# ----------------------- offline never touches the network ----------------
class TestUpdaterOfflineGuard(unittest.TestCase):
    """Offline mode must make zero network calls — the updater is the one path
    that previously ignored offline_mode and phoned GitHub anyway."""

    def setUp(self):
        self.notes = []

    def _notify(self, msg, ok):
        self.notes.append((msg, ok))

    def test_check_now_paused_when_offline(self):
        called = []
        orig = updater.check_for_updates
        updater.check_for_updates = lambda *a, **k: called.append(1) or {"available": False}
        try:
            updater.check_now({"offline_mode": True}, self._notify, lambda: None)
        finally:
            updater.check_for_updates = orig
        self.assertEqual(called, [])  # never reached the network
        self.assertTrue(any("offline" in m.lower() or "paused" in m.lower()
                            for m, _ in self.notes))

    def test_check_now_runs_with_cloud_fallback_opt_in(self):
        called = []
        orig = updater.check_for_updates
        updater.check_for_updates = lambda *a, **k: (called.append(1) or
                                                     {"available": False, "reason": "up to date"})
        try:
            updater.check_now({"offline_mode": True, "offline_cloud_fallback": True},
                              self._notify, lambda: None)
        finally:
            updater.check_for_updates = orig
        self.assertEqual(len(called), 1)  # explicit opt-in re-enables checks

    def test_loop_never_starts_when_offline(self):
        import threading as _t
        started = []
        orig = updater.threading.Thread
        updater.threading.Thread = (lambda *a, **k:
                                    started.append(1) or _t.Thread(target=lambda: None))
        try:
            updater.start_update_loop({"offline_mode": True, "auto_update": True},
                                      self._notify, lambda: None)
        finally:
            updater.threading.Thread = orig
        self.assertEqual(started, [])  # no background poller spun up


class TestLauncherOfflinePullGuard(unittest.TestCase):
    """The frozen .exe launcher pulls before any dependency exists; it must also
    respect offline mode via config.json or an env override."""

    def _with_base(self, tmp, fn):
        import launcher
        orig = launcher.BASE
        launcher.BASE = Path(tmp)
        try:
            return fn(launcher)
        finally:
            launcher.BASE = orig

    def test_env_var_forces_offline(self):
        import os
        import launcher
        os.environ["QUIETFLOW_OFFLINE"] = "1"
        try:
            self.assertTrue(launcher._offline_requested())
        finally:
            os.environ.pop("QUIETFLOW_OFFLINE", None)

    def test_config_offline_mode_skips_pull(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.json").write_text(json.dumps({"offline_mode": True}))
            self.assertTrue(self._with_base(d, lambda L: L._offline_requested()))

    def test_config_cloud_fallback_allows_pull(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.json").write_text(
                json.dumps({"offline_mode": True, "offline_cloud_fallback": True}))
            self.assertFalse(self._with_base(d, lambda L: L._offline_requested()))

    def test_missing_config_defaults_online(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(self._with_base(d, lambda L: L._offline_requested()))


class TestPendingRotation(unittest.TestCase):
    """Failed-STT clips in data/pending must be bounded (they grew forever during a
    sustained outage) and listable/clearable for a retry path."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_prune_keeps_newest(self):
        s = Store(self.dir, max_history=100, max_pending=3)
        s.pending_dir.mkdir(parents=True, exist_ok=True)
        for i in range(6):
            (s.pending_dir / f"2026010{i}-000000-000000.wav").write_bytes(b"x")
        s._prune_pending()
        remaining = sorted(p.name for p in s.pending_dir.glob("*.wav"))
        self.assertEqual(remaining, ["20260103-000000-000000.wav",
                                     "20260104-000000-000000.wav",
                                     "20260105-000000-000000.wav"])  # newest 3 kept

    def test_save_pending_prunes(self):
        s = Store(self.dir, max_history=100, max_pending=2)
        for i in range(5):
            s.save_pending_audio(b"WAV" + bytes([i]), f"err{i}")
        self.assertLessEqual(s.pending_count(), 2)

    def test_clips_and_remove_and_clear(self):
        s = Store(self.dir, max_history=100, max_pending=10)
        s.pending_dir.mkdir(parents=True, exist_ok=True)
        (s.pending_dir / "20260101-000000-000000.wav").write_bytes(b"x")
        (s.pending_dir / "20260101-000000-000000.txt").write_text("boom", encoding="utf-8")
        clips = s.pending_clips()
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0]["error"], "boom")
        s.remove_pending(clips[0]["wav"])
        self.assertEqual(s.pending_count(), 0)
        self.assertFalse((s.pending_dir / "20260101-000000-000000.txt").exists())


class TestRecorderTailCapture(unittest.TestCase):
    """The recorder must keep the final buffer PortAudio flushes during stop() —
    otherwise the last word is clipped. Skipped where audio deps aren't installed
    (the hermetic CI job runs without numpy/sounddevice)."""

    def test_final_flush_is_kept(self):
        try:
            import numpy as np
            from app.audio import Recorder
        except Exception as e:  # numpy / sounddevice / PortAudio absent
            self.skipTest(f"audio deps unavailable: {e}")

        r = Recorder(sample_rate=16000)
        r.recording = True
        r._started_at = 0.0
        r._frames = [np.zeros((10, 1), dtype=np.int16)]
        tail = np.ones((10, 1), dtype=np.int16)

        class FakeStream:
            def stop(_s):
                r._callback(tail, 10, None, None)  # flushed on stop, recording still True
            def close(_s):
                pass

        r._stream = FakeStream()
        wav = r.stop()
        self.assertIsNotNone(wav)
        # 44-byte WAV header + 20 samples * 2 bytes: the tail survived (old code lost it)
        self.assertEqual(len(wav), 44 + 20 * 2)


class TestLocalPreload(unittest.TestCase):
    """preload() must no-op cleanly with no engine, and otherwise load the model via
    transcribe() so switching to offline doesn't stall on the first dictation."""

    def test_no_engine_returns_false(self):
        orig = local_stt.resolve_engine
        local_stt.resolve_engine = lambda *a, **k: None
        try:
            self.assertFalse(local_stt.preload({"local_stt_engine": "auto"}))
        finally:
            local_stt.resolve_engine = orig

    def test_calls_transcribe_when_engine_present(self):
        calls = []
        orig_r, orig_t = local_stt.resolve_engine, local_stt.transcribe
        local_stt.resolve_engine = lambda *a, **k: "faster-whisper"
        local_stt.transcribe = lambda *a, **k: calls.append((a, k)) or ""
        try:
            self.assertTrue(local_stt.preload({"local_stt_model": "small"}))
            self.assertEqual(len(calls), 1)  # model loaded exactly once
            self.assertEqual(calls[0][1].get("engine"), "faster-whisper")
        finally:
            local_stt.resolve_engine, local_stt.transcribe = orig_r, orig_t


class TestHotkeyPausedFeedback(unittest.TestCase):
    """A hotkey pressed while paused must notify (not sit dead-silent, which reads
    as a crash) and must not start recording. Skipped without the keyboard dep."""

    class _E:
        def __init__(self, name, et):
            self.name = name
            self.event_type = et

    def _engine(self, events):
        from app.hotkeys import HotkeyEngine
        return HotkeyEngine(combo=["ctrl", "windows"], mode="hold",
                            on_start=lambda: events.append("start"),
                            on_stop=lambda: events.append("stop"),
                            on_cancel=lambda: events.append("cancel"),
                            on_paused=lambda: events.append("paused"))

    def test_paused_press_notifies_without_starting(self):
        try:
            events = []
            eng = self._engine(events)
        except Exception as e:
            self.skipTest(f"keyboard dep unavailable: {e}")
        eng.paused = True
        eng._event(self._E("ctrl", "down"))
        eng._event(self._E("left windows", "down"))  # canon -> windows, completes combo
        self.assertIn("paused", events)
        self.assertNotIn("start", events)

    def test_unpaused_press_starts(self):
        try:
            events = []
            eng = self._engine(events)
        except Exception as e:
            self.skipTest(f"keyboard dep unavailable: {e}")
        eng._event(self._E("ctrl", "down"))
        eng._event(self._E("windows", "down"))
        self.assertIn("start", events)
        self.assertNotIn("paused", events)


class TestAskConversation(unittest.TestCase):
    """Answer-box feature: highlight-marker parsing and multi-turn message building."""

    def test_extract_highlights_parses_and_strips(self):
        text = ("The Save button is top-right.\n"
                "[[hl x=80 y=5 w=15 h=8]]\n[[hl x=10, y=90, w=30, h=9]]")
        clean, regions = pipeline.extract_highlights(text)
        self.assertEqual(clean, "The Save button is top-right.")
        self.assertEqual(regions, [(80, 5, 15, 8), (10, 90, 30, 9)])

    def test_extract_highlights_clamps_and_drops_degenerate(self):
        clean, regions = pipeline.extract_highlights(
            "x [[hl x=95 y=95 w=40 h=40]] y [[hl x=100 y=0 w=50 h=10]]")
        self.assertEqual(regions, [(95, 95, 5, 5)])  # clamped; zero-width one dropped
        self.assertEqual(clean, "x  y")

    def test_extract_highlights_none(self):
        clean, regions = pipeline.extract_highlights("plain answer, no markers")
        self.assertEqual(clean, "plain answer, no markers")
        self.assertEqual(regions, [])

    def test_history_included_capped_and_text_only(self):
        hist = [{"role": "user", "content": f"q{i}"} for i in range(20)]
        hist.append({"role": "assistant", "content": ["not", "a", "string"]})
        msgs = pipeline.build_answer_messages("follow-up", history=hist)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[-1], {"role": "user", "content": "follow-up"})
        # capped to the last MAX_HISTORY_MESSAGES; non-string content skipped
        self.assertLessEqual(len(msgs), 2 + pipeline.MAX_HISTORY_MESSAGES)
        self.assertTrue(all(isinstance(m["content"], str) for m in msgs[1:-1]))

    def test_highlight_instructions_only_for_screenshots(self):
        with_img = pipeline.build_answer_messages("where is it?", image_b64="Zm9v",
                                                  highlight=True)
        self.assertIn("[[hl", with_img[0]["content"])
        no_img = pipeline.build_answer_messages("where is it?", highlight=True)
        self.assertNotIn("[[hl", no_img[0]["content"])
        off = pipeline.build_answer_messages("where is it?", image_b64="Zm9v",
                                             highlight=False)
        self.assertNotIn("[[hl", off[0]["content"])


class TestHotkeyMacAndHeldKeys(unittest.TestCase):
    """Mac key aliasing ('windows' = the OS key) and the held-modifier tracking
    that powers Ask+Shift = new conversation. Skipped without the keyboard dep."""

    class _E:
        def __init__(self, name, et):
            self.name = name
            self.event_type = et

    def test_mac_keys_alias_to_canonical_names(self):
        try:
            from app.hotkeys import _canon
        except Exception as e:
            self.skipTest(f"keyboard dep unavailable: {e}")
        for mac, canon in (("command", "windows"), ("left cmd", "windows"),
                           ("right command", "windows"), ("option", "alt"),
                           ("left option", "alt"), ("meta", "windows")):
            self.assertEqual(_canon(mac), canon)

    def test_held_keys_sees_extra_modifier_despite_release_order(self):
        try:
            from app.hotkeys import HotkeyEngine
        except Exception as e:
            self.skipTest(f"keyboard dep unavailable: {e}")
        events = []
        eng = HotkeyEngine(combo=["alt", "windows"], mode="hold",
                           on_start=lambda: events.append("start"),
                           on_stop=lambda: events.append("stop"),
                           on_cancel=lambda: events.append("cancel"),
                           double_tap_seconds=0.0, exclude=["ctrl"])
        # roll: alt, win (combo fires), THEN shift joins mid-hold
        eng._event(self._E("alt", "down"))
        eng._event(self._E("left windows", "down"))
        self.assertIn("start", events)
        eng._event(self._E("shift", "down"))
        self.assertIn("shift", eng.held_keys)
        # shift released FIRST — held_keys must still remember it at stop time
        eng._event(self._E("shift", "up"))
        eng._event(self._E("alt", "up"))
        self.assertIn("stop", events)
        self.assertIn("shift", eng.held_keys)

    def test_held_keys_resets_between_activations(self):
        try:
            from app.hotkeys import HotkeyEngine
        except Exception as e:
            self.skipTest(f"keyboard dep unavailable: {e}")
        eng = HotkeyEngine(combo=["alt", "windows"], mode="hold",
                           on_start=lambda: None, on_stop=lambda: None,
                           on_cancel=lambda: None, double_tap_seconds=0.0)
        eng._event(self._E("alt", "down"))
        eng._event(self._E("windows", "down"))
        eng._event(self._E("shift", "down"))
        eng._event(self._E("shift", "up"))
        eng._event(self._E("alt", "up"))
        eng._event(self._E("windows", "up"))
        self.assertIn("shift", eng.held_keys)  # sticky until the next press
        eng._event(self._E("alt", "down"))
        eng._event(self._E("windows", "down"))  # new activation snapshots afresh
        self.assertNotIn("shift", eng.held_keys)


if __name__ == "__main__":
    unittest.main()


# ------------------- hotkey: recovery from an excluded modifier ---------------
class TestHotkeyExcludedModifierRecovery(unittest.TestCase):
    """The dictation combo excludes Alt/Shift so it can't collide with Ask.

    Firing was only wired to a combo key going DOWN, so this state was
    unreachable: hold Alt (Alt-Tab), press Ctrl+Win, release Alt. You are now
    holding exactly the dictation combo and nothing happens, with no way to
    recover except releasing and pressing again.
    """

    class _Ev:
        def __init__(self, name, event_type):
            self.name, self.event_type = name, event_type

    def _engine(self, **kw):
        from app.hotkeys import HotkeyEngine
        fired = []
        eng = HotkeyEngine(
            combo=["ctrl", "windows"], mode="hold",
            on_start=lambda: fired.append("start"),
            on_stop=lambda: fired.append("stop"),
            on_cancel=lambda: fired.append("cancel"),
            exclude=["alt", "shift"], **kw)
        return eng, fired

    def _play(self, eng, *events):
        for name, kind in events:
            eng._event(self._Ev(name, kind))

    def test_excluded_key_held_first_suppresses_the_trigger(self):
        eng, fired = self._engine()
        self._play(eng, ("alt", "down"), ("ctrl", "down"), ("windows", "down"))
        self.assertEqual(fired, [], "Alt is excluded; the combo must not fire")

    def test_releasing_the_excluded_key_starts_dictation(self):
        eng, fired = self._engine()
        self._play(eng, ("alt", "down"), ("ctrl", "down"), ("windows", "down"),
                   ("alt", "up"))
        self.assertEqual(fired, ["start"])
        self.assertTrue(eng.active)

    def test_shift_behaves_the_same_as_alt(self):
        eng, fired = self._engine()
        self._play(eng, ("shift", "down"), ("ctrl", "down"), ("windows", "down"),
                   ("shift", "up"))
        self.assertEqual(fired, ["start"])

    def test_a_plain_press_still_fires_exactly_once(self):
        eng, fired = self._engine()
        self._play(eng, ("ctrl", "down"), ("windows", "down"))
        self.assertEqual(fired, ["start"])

    def test_an_unrelated_key_release_does_not_double_fire(self):
        eng, fired = self._engine()
        self._play(eng, ("ctrl", "down"), ("windows", "down"),
                   ("a", "down"), ("a", "up"))
        self.assertEqual(fired, ["start"], "typing during a recording re-triggered it")

    def test_releasing_a_combo_key_still_ends_the_recording(self):
        eng, fired = self._engine()
        self._play(eng, ("ctrl", "down"), ("windows", "down"), ("windows", "up"))
        self.assertEqual(fired[0], "start")
        self.assertIn(fired[-1], ("stop", "cancel"))

    def test_paused_reports_instead_of_starting(self):
        hits = []
        eng, fired = self._engine(on_paused=lambda: hits.append(1))
        eng.paused = True
        self._play(eng, ("alt", "down"), ("ctrl", "down"), ("windows", "down"),
                   ("alt", "up"))
        self.assertEqual(fired, [])
        self.assertEqual(len(hits), 1, "a paused hotkey must say so, not do nothing")
