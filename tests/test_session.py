"""Session against a scripted /stream: typed text, drop-and-resume, failover, auth, give-up, cancel."""
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqf.audio import SR, AudioLog, feed_pcm  # noqa: E402
from sqf.commit import word_key  # noqa: E402
from sqf.config import Endpoint, EndpointList  # noqa: E402
from sqf.session import Session  # noqa: E402
from tests.fakestream import FakeStream, rescored, timecoded_pcm  # noqa: E402

PHRASES = [(1.0, 3.0, "hello world how are you"),
           (4.0, 7.0, "this is a test of the resume logic"),
           (8.5, 12.0, "call my mum please and tell her i am fine"),
           (14.0, 15.5, "thank you")]
TOTAL_S = 18.0
EXPECTED_WORDS = [w for _, _, ws in PHRASES for w in ws.split()]


def keys(text):
    return [word_key(w) for w in text.split()]


def run(endpoints, mode, *, seconds=TOTAL_S, speed=20.0, grace=15.0, lost_dir=None, wait=60.0):
    audio = AudioLog()
    typed, events = [], []
    s = Session(endpoints, "", mode, audio, lambda d, first: typed.append((d, first)), lambda k, d: events.append((k, d)),
                grace_s=grace, lost_dir=lost_dir)
    s.start()
    feed_pcm(audio, timecoded_pcm(seconds), speed=speed, close=True)
    s.finish()
    finished = s.join(wait)
    return "".join(d for d, _ in typed), typed, events, s, finished


class Clean(unittest.TestCase):
    @mock.patch("sqf.session.CATCHUP", 12.0)
    def test_stream_mode_types_each_word_once_and_answers_pings(self):
        with FakeStream(PHRASES) as srv:
            text, typed, events, s, finished = run(EndpointList.single(srv.url), "stream")
        self.assertTrue(finished)
        self.assertEqual(s.stats.outcome, "done")
        self.assertEqual(keys(text), EXPECTED_WORDS)
        self.assertEqual(len(srv.connections), 1)
        c = srv.connections[0]
        self.assertGreaterEqual(len(c["pong_ids"]), 1)
        self.assertEqual(c["pong_ids"], c["ping_ids"][:len(c["pong_ids"])])    # answered in order, with the server's id
        self.assertGreaterEqual(len(c["pong_ids"]), len(c["ping_ids"]) - 1)    # only a ping racing the close may go unanswered
        self.assertEqual([f for _, f in typed].count(True), 1)           # only the first insertion is flagged
        self.assertTrue(text.rstrip().endswith("you."))                  # the tail of each phrase has rescored punctuation

    @mock.patch("sqf.session.CATCHUP", 12.0)
    def test_chunk_mode_types_each_phrase_whole_after_its_final(self):
        with FakeStream(PHRASES) as srv:
            text, typed, events, s, finished = run(EndpointList.single(srv.url), "chunk")
        self.assertEqual(text, " ".join(rescored(w.split()) for _, _, w in PHRASES))
        self.assertEqual(len(typed), len(PHRASES))                       # one insertion per phrase, never per word
        self.assertEqual(s.stats.finals, len(PHRASES))

    def test_catch_up_is_rate_limited(self):
        # 12 s of audio is available at once; the client must not push it faster than 4x real time (>= ~3 s).
        with FakeStream([]) as srv:
            t0 = time.monotonic()
            run(EndpointList.single(srv.url), "stream", seconds=12.0, speed=1000.0)
            took = time.monotonic() - t0
        self.assertGreater(took, 2.6)
        self.assertLess(took, 8.0)


class Drops(unittest.TestCase):
    CASES = {
        "mid-phrase after one final": [5.5],
        "mid first phrase, before any final": [2.0],
        "in the silence just before a final": [3.5],
        "after the last phrase, while finishing": [16.5],
        "two drops": [5.5, 10.0],
        "three drops": [2.0, 5.5, 10.0],
    }

    @mock.patch("sqf.session.CATCHUP", 12.0)
    def test_resume_loses_and_duplicates_nothing(self):
        for mode in ("stream", "chunk"):
            for name, drops in self.CASES.items():
                with self.subTest(mode=mode, case=name), FakeStream(PHRASES, drops=drops) as srv:
                    text, typed, events, s, finished = run(EndpointList.single(srv.url), mode)
                    self.assertTrue(finished)
                    self.assertEqual(s.stats.outcome, "done")
                    self.assertGreaterEqual(len(srv.connections), len(drops) + 1)
                    if mode == "stream":
                        self.assertEqual(keys(text), EXPECTED_WORDS)
                    else:
                        self.assertEqual(text, " ".join(rescored(w.split()) for _, _, w in PHRASES))
                    # every reconnect resumes exactly at the end of the last final it had received
                    for prev, cur in zip(srv.connections, srv.connections[1:]):
                        if prev["finals"]:
                            want = prev["origin"] + prev["finals"][-1][1]
                        else:
                            want = prev["origin"]
                        got = (cur["first_sample_value"] - 1) * 0.01
                        self.assertAlmostEqual(got, want, delta=0.05, msg=f"resumed at {got:.2f}s, wanted {want:.2f}s")
                    self.assertGreaterEqual(s.stats.reconnects, len(drops))


class Endpoints(unittest.TestCase):
    def test_key_is_only_sent_over_tls(self):
        self.assertIsNone(Endpoint("lan", "ws://192.168.1.50:17892/stream").headers("secret"))
        self.assertEqual(Endpoint("pub", "wss://x.example/stream").headers("secret"), {"Authorization": "Bearer secret"})
        self.assertIsNone(Endpoint("pub", "wss://x.example/stream").headers(""))

    def test_failed_endpoint_goes_to_the_back_for_a_minute(self):
        now = [0.0]
        eps = EndpointList([{"name": "a", "url": "ws://a/stream"}, {"name": "b", "url": "wss://b/stream"}], clock=lambda: now[0])
        self.assertEqual([e.name for e in eps.order()], ["a", "b"])
        eps.failed(eps.items[0])
        self.assertEqual([e.name for e in eps.order()], ["b", "a"])
        now[0] = 61.0
        self.assertEqual([e.name for e in eps.order()], ["a", "b"])

    @mock.patch("sqf.session.CATCHUP", 12.0)
    def test_falls_back_to_the_next_endpoint(self):
        with FakeStream(PHRASES) as srv:
            eps = EndpointList([{"name": "dead", "url": "ws://127.0.0.1:9/stream", "timeout": 1.0},
                                {"name": "fake", "url": srv.url}])
            text, typed, events, s, finished = run(eps, "stream")
            self.assertEqual(keys(text), EXPECTED_WORDS)
            self.assertEqual(s.stats.endpoint, "fake")
            self.assertEqual(eps.order()[0].name, "fake")                  # the dead one now waits at the back

    def test_no_endpoints_ends_at_once_with_one_clear_event(self):
        with tempfile.TemporaryDirectory() as d:
            t0 = time.monotonic()
            text, typed, events, s, finished = run(EndpointList([]), "stream", seconds=2.0, lost_dir=Path(d), wait=10)
            self.assertTrue(finished)
            self.assertLess(time.monotonic() - t0, 5.0)                  # no backoff loop until the grace period ends
            self.assertEqual(s.stats.outcome, "no_server")
            self.assertEqual(text, "")
            kinds = [k for k, _ in events]
            self.assertEqual(kinds.count("no_server"), 1)
            self.assertNotIn("reconnecting", kinds)
            self.assertIn("--set-server", dict(events)["no_server"]["message"])
            self.assertEqual(kinds[-1], "done")

    def test_refused_key_is_reported_once_not_retried_forever(self):
        with FakeStream(PHRASES, reject=401) as srv:
            t0 = time.monotonic()
            text, typed, events, s, finished = run(EndpointList.single(srv.url), "stream", seconds=2.0)
        self.assertTrue(finished)
        self.assertEqual(s.stats.outcome, "auth")
        self.assertIn("auth_failed", [k for k, _ in events])
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertEqual(text, "")


class Failure(unittest.TestCase):
    def test_gives_up_and_keeps_the_audio_it_could_not_send(self):
        with tempfile.TemporaryDirectory() as d:
            eps = EndpointList([{"name": "dead", "url": "ws://127.0.0.1:9/stream", "timeout": 0.5}])
            text, typed, events, s, finished = run(eps, "stream", seconds=3.0, grace=1.5, lost_dir=Path(d), wait=30)
            self.assertTrue(finished)
            self.assertEqual(s.stats.outcome, "giveup")
            gave = [data for k, data in events if k == "giveup"]
            self.assertEqual(len(gave), 1)
            self.assertAlmostEqual(gave[0]["lost_s"], 3.0, delta=0.2)
            wavs = list(Path(d).glob("*.wav"))
            self.assertEqual(len(wavs), 1)
            with wave.open(str(wavs[0])) as w:
                self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (SR, 1, 2))
                self.assertAlmostEqual(w.getnframes() / SR, 3.0, delta=0.2)

    def test_cancel_stops_promptly_and_types_nothing_more(self):
        with FakeStream(PHRASES) as srv:
            audio = AudioLog()
            typed = []
            s = Session(EndpointList.single(srv.url), "", "stream", audio, lambda d, f: typed.append(d), grace_s=15)
            s.start()
            threading.Thread(target=feed_pcm, args=(audio, timecoded_pcm(TOTAL_S), 1.0, True), daemon=True).start()
            time.sleep(1.5)
            t0 = time.monotonic()
            s.cancel()
            self.assertTrue(s.join(5))
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertEqual(s.stats.outcome, "abort")


if __name__ == "__main__":
    unittest.main()
