"""A scripted stand-in for STOCR's /stream, faithful to docs/stream-protocol.md where SQF depends on it.

Audio is "time-coded": the sample at global index i has the value i // 160 + 1 (10 ms steps, good for ~5 min), so the
server can tell WHICH part of the dictation each frame carries, even after a client reconnects and resumes mid-stream.
Phrases are scripted in global time: (start_s, end_s, "words"). It produces what the real server does:
  ready; partials (the whole hypothesis so far, newest word half-heard); a final after `hangover` s of silence with
  t0/t1 on the CONNECTION clock; app_ping every 2 s of audio (the client must app_pong); flush / stop -> final(s) +
  flushed (+ close 1000 after stop); abrupt drops at scripted global times; optional 401 on the upgrade.
"""
import json
import socket
import struct
import threading

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

SR = 16000
HANGOVER = 0.9
PARTIAL_EVERY = 0.56


def timecoded_pcm(seconds: float) -> bytes:
    """Silence-shaped audio whose samples carry their own global position (see module docstring)."""
    n = int(seconds * SR)
    return b"".join(struct.pack("<h", i // 160 + 1) * 160 for i in range(0, n, 160))[: n * 2]


def rescored(words):
    t = " ".join(words)
    return t[:1].upper() + t[1:] + "."


class FakeStream:
    def __init__(self, phrases, drops=(), reject=None, ping_every=2.0):
        self.phrases = [(a, b, w.split()) for a, b, w in phrases]
        self._drops = sorted(drops)
        self.reject = reject                      # an HTTP status to answer the upgrade with (e.g. 401)
        self.ping_every = ping_every
        self.connections = []                     # one dict per connection, in order
        self._server = None

    # -------------------------------------------------------------- lifecycle
    def __enter__(self):
        self._server = serve(self._handler, "127.0.0.1", 0, process_request=self._process, compression=None,
                             max_size=2 ** 20)
        self.port = self._server.socket.getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/stream"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self._server.shutdown()

    def _process(self, conn, request):
        if self.reject:
            return conn.respond(self.reject, "refused\n")
        return None

    # -------------------------------------------------------------- one connection
    def _handler(self, conn):
        rec = {"origin": None, "samples": 0, "finals": [], "pong_ids": [], "ping_ids": [], "ended": None}
        self.connections.append(rec)
        st = {"open": None, "done": set(), "last_partial_local": -9.0, "next_ping": self.ping_every, "seq": 0}
        try:
            start = json.loads(conn.recv(timeout=5))
            assert start.get("type") == "start" and start.get("sample_rate") == SR
            conn.send(json.dumps({"type": "ready", "sample_rate": SR, "engine": "fake", "partial_ms": 560,
                                  "reconnect": {"min_ms": 250, "max_ms": 8000, "jitter": True}}))
            while True:
                raw = conn.recv()
                if isinstance(raw, bytes):
                    if not self._audio(conn, rec, st, raw):
                        rec["ended"] = "dropped"
                        return
                    continue
                m = json.loads(raw)
                if m["type"] == "app_pong":
                    rec["pong_ids"].append(m.get("id"))
                elif m["type"] in ("flush", "stop"):
                    self._close_phrase(conn, rec, st, "flush")
                    conn.send(json.dumps({"type": "flushed", "next_seq": st["seq"]}))
                    if m["type"] == "stop":
                        conn.close(1000)
                        rec["ended"] = "stop"
                        return
        except ConnectionClosed:
            rec["ended"] = rec["ended"] or "closed"

    def _local(self, rec):
        return rec["samples"] / SR

    def _audio(self, conn, rec, st, raw) -> bool:
        n = len(raw) // 2
        v = struct.unpack_from("<h", raw, 0)[0]
        g0 = max(0.0, (v - 1) * 0.01)
        if rec["origin"] is None:
            rec["origin"] = g0
            rec["first_sample_value"] = v
        rec["samples"] += n
        g_end = rec["origin"] + rec["samples"] / SR
        if self._drops and g_end >= self._drops[0]:
            self._drops.pop(0)
            try:
                conn.socket.shutdown(socket.SHUT_RDWR)       # no close frame: whatever was in flight is lost
            except OSError:
                pass
            return False
        local = self._local(rec)
        if local >= st["next_ping"]:
            st["next_ping"] += self.ping_every
            rec["ping_ids"].append(f"p{len(rec['ping_ids']) + 1}")
            conn.send(json.dumps({"type": "app_ping", "id": rec["ping_ids"][-1], "at": 0}))
        for idx, (a, b, words) in enumerate(self.phrases):
            if idx in st["done"] or b + HANGOVER <= rec["origin"]:
                st["done"].add(idx)                          # transcribed before this connection started
                continue
            if g_end < a:
                break
            st["open"] = idx
            if g_end >= b + HANGOVER:
                self._final(conn, rec, st, idx, "silence", t1=b + HANGOVER - rec["origin"])
                continue
            if local - st["last_partial_local"] >= PARTIAL_EVERY:
                prog = min(1.0, max(0.0, (g_end - a) / (b - a)))
                k = int(prog * len(words))
                if k >= 1:
                    hyp = words[:k]
                    if prog < 0.95:
                        hyp = hyp[:-1] + [hyp[-1][: max(1, len(hyp[-1]) - 1)]]     # "Call m" before "Call mum"
                    st["last_partial_local"] = local
                    conn.send(json.dumps({"type": "partial", "revision": k, "text": " ".join(hyp), "t0": 0.0, "t1": local}))
            break
        return True

    def _final(self, conn, rec, st, idx, reason, t1):
        a, b, words = self.phrases[idx]
        conn.send(json.dumps({"type": "final", "seq": st["seq"], "text": rescored(words), "t0": max(0.0, a - rec["origin"] - 0.2),
                              "t1": t1, "reason": reason, "engine": "fake", "route": "native"}))
        rec["finals"].append((idx, t1))
        st["seq"] += 1
        st["done"].add(idx)
        st["open"] = None

    def _close_phrase(self, conn, rec, st, reason):
        idx = st["open"]
        if idx is not None and idx not in st["done"]:
            self._final(conn, rec, st, idx, reason, t1=self._local(rec))
