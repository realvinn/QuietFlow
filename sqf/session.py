"""One dictation session: a resilient client for the STOCR `/stream` WebSocket.

What it does, so a session can run for hours over a flaky link:
  * Audio goes into an `AudioLog` first and is sent from there, so nothing spoken is lost while the link is down.
  * `/stream` has no session resume (every connection's clock starts at 0 and a phrase open at the drop is lost), but
    every final carries `t1`. After a drop the client reconnects with jittered backoff (250 ms .. 8 s) and re-sends
    from the end of the last final it HAS (sample-exact), at most 4x real time. Measured on the live server (local and
    through Cloudflare): the stitched transcript is word-for-word the uninterrupted one.
  * The server pings every ~20 s and closes after 90 s of silence: `app_ping` is always answered with `app_pong`.
  * The committer survives reconnects, so a phrase half-typed in stream mode is completed, not typed again.
  * Audio it could not get transcribed (gave up, or the server failed the phrase) is saved as a WAV in
    %APPDATA%\\SQF\\lost\\ so it is never gone for good: `python -m sqf --file <that.wav>`.

Events for the UI (`on_event(kind, data)`): connected, caption, reconnecting, auth_failed, no_server, warn, giveup, done.
Text for the typist: `on_text(delta, first)`, always append-only, `first` marks the session's first insertion.
Nothing here logs transcripts or the key.
"""
from __future__ import annotations

import json
import logging
import random
import socket
import threading
import time
import wave
from dataclasses import dataclass

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect as ws_connect

from .audio import FRAME, SR, AudioLog
from .commit import Committer
from .config import EndpointList, home_dir, no_server_message

log = logging.getLogger("sqf.session")

CATCHUP = 4.0                       # most x real time when re-sending buffered audio (the server sustains 4x for hours)
BACKOFF_MIN, BACKOFF_MAX = 0.25, 8.0
KEEP_LOST_FILES = 20
START = {"type": "start", "sample_rate": SR, "channels": 1, "format": "pcm_s16le", "features": ["meta", "resilient"]}


class AuthError(Exception):
    """Every endpoint refused the key."""


@dataclass
class Stats:
    finals: int = 0
    partials: int = 0
    chars: int = 0
    connections: int = 0
    reconnects: int = 0
    lost_s: float = 0.0
    endpoint: str = ""
    engine: str = ""
    outcome: str = ""


def backoff(attempt: int, rnd=random.random) -> float:
    """Full-jitter exponential backoff, the schedule the server advertises in `ready.reconnect`."""
    return min(BACKOFF_MAX, BACKOFF_MIN * 2 ** attempt) * (0.5 + rnd())


def save_wav(path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)


class Session:
    def __init__(self, endpoints: EndpointList, key: str, mode: str, audio: AudioLog, on_text, on_event=None, *,
                 agreement: int = 2, holdback: int = 1, grace_s: float = 20.0, connect=ws_connect, lost_dir=None):
        self.endpoints, self.key, self.mode, self.audio = endpoints, key or "", mode, audio
        self.on_text, self.on_event = on_text, on_event
        self.grace_s = float(grace_s)
        self.stats = Stats()
        self.done = threading.Event()
        self._connect = connect
        self._lost_dir = lost_dir
        self._committer = Committer("live" if mode == "stream" else "phrase", agreement, holdback)
        self._resume = 0                       # global sample index the next connection starts from
        self._typed_any = False
        self._deadline = float("inf")
        self._finish_req = threading.Event()
        self._abort = threading.Event()
        self._lock = threading.Lock()
        self._ws = None
        self._thread = None

    # ------------------------------------------------------------------ control (any thread)
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="sqf-net", daemon=True)
        self._thread.start()

    def finish(self) -> None:
        """No more audio is coming (the mic has stopped): send what is left, flush the open phrase and wait for it."""
        backlog_s = max(0, self.audio.total - self._resume) / SR
        self._deadline = time.monotonic() + self.grace_s + backlog_s / CATCHUP
        self.audio.close()
        self._finish_req.set()

    def cancel(self) -> None:
        """Stop at once. Text already typed stays; nothing more is typed."""
        self._abort.set()
        self.audio.close()
        self._close_ws(self._ws)

    def join(self, timeout: float | None = None) -> bool:
        return self.done.wait(timeout)

    def drop_connection(self) -> None:
        """Test hook: kill the TCP connection with no close frame, like a network failure."""
        ws = self._ws
        if ws is not None:
            try:
                ws.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ------------------------------------------------------------------ plumbing
    def _emit(self, kind: str, **data) -> None:
        if self.on_event:
            try:
                self.on_event(kind, data)
            except Exception:  # noqa: BLE001
                log.exception("event handler failed")

    def _type(self, delta: str) -> None:
        if self._abort.is_set():                   # cancelled (Esc): a result still in flight must not be typed
            return
        first, self._typed_any = not self._typed_any, True
        self.stats.chars += len(delta)
        try:
            self.on_text(delta, first)
        except Exception:  # noqa: BLE001
            log.exception("text handler failed")

    @staticmethod
    def _close_ws(ws) -> None:
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def _lost_path(self, tag: str):
        d = self._lost_dir or (home_dir() / "lost")
        d.mkdir(parents=True, exist_ok=True)
        files = sorted(d.glob("*.wav"), key=lambda p: p.stat().st_mtime)
        for old in files[: max(0, len(files) - KEEP_LOST_FILES + 1)]:
            try:
                old.unlink()
            except OSError:
                pass
        return d / f"{time.strftime('%Y%m%d-%H%M%S')}-{tag}.wav"

    def _save_lost(self, start: int, end: int, tag: str):
        """Keep audio that was never transcribed. Returns the path, or None if there is nothing to keep."""
        pcm = self.audio.read(start, max(0, end - start))
        if len(pcm) < SR // 2 * 2:                          # under half a second: not worth a file
            return None
        try:
            path = self._lost_path(tag)
            save_wav(path, pcm)
            return str(path)
        except OSError as e:
            log.warning("could not save lost audio: %s", e)
            return None

    # ------------------------------------------------------------------ the connection loop
    def _run(self) -> None:
        attempt = 0
        outcome = "abort"
        try:
            if not self.endpoints:                  # nothing configured: say so once instead of retrying until the grace ends
                outcome = "no_server"
                self._emit("no_server", message=no_server_message())
                return
            while not self._abort.is_set():
                if time.monotonic() > self._deadline:
                    outcome = "giveup"
                    break
                try:
                    ws, ready, ep = self._open()
                except AuthError:
                    outcome = "auth"
                    self._emit("auth_failed")
                    break
                except Exception as e:  # noqa: BLE001
                    attempt += 1
                    log.info("connect failed (attempt %d): %s", attempt, e)
                    self._emit("reconnecting", attempt=attempt, buffered_s=(self.audio.total - self._resume) / SR)
                    self._abort.wait(backoff(attempt))
                    continue
                attempt = 0
                outcome = self._serve(ws, ready, ep)
                if outcome in ("done", "timeout", "abort"):
                    break
                self._emit("reconnecting", attempt=0, buffered_s=(self.audio.total - self._resume) / SR)
            else:
                outcome = "abort"
            if outcome in ("giveup", "timeout"):
                path = self._save_lost(self._resume, self.audio.total, "unsent")
                self._emit("giveup", lost_s=(self.audio.total - self._resume) / SR, saved=path)
        except Exception:  # noqa: BLE001
            log.exception("session crashed")
            outcome = "error"
        finally:
            self.stats.outcome = outcome
            self.done.set()
            self._emit("done", stats=self.stats, outcome=outcome)

    def _open(self):
        """Connect to the first endpoint that answers `start` with `ready`. Raises AuthError if all refused the key."""
        errors = []
        for ep in self.endpoints.order():
            if self._abort.is_set():
                raise ConnectionAbortedError("cancelled")
            ws = None
            try:
                ws = self._connect(ep.url, additional_headers=ep.headers(self.key), open_timeout=ep.timeout,
                                   close_timeout=2, max_size=2 ** 20, compression=None, ping_interval=10,
                                   ping_timeout=10, legacy=True)
                ws.send(json.dumps(START))
                ready = json.loads(ws.recv(timeout=max(ep.timeout, 3.0)))
                if ready.get("type") != "ready":
                    raise ValueError("no ready message")
            except InvalidStatus as e:
                code = getattr(getattr(e, "response", None), "status_code", 0)
                errors.append("auth" if code in (401, 403) else f"http {code}")
                if code not in (401, 403):
                    self.endpoints.failed(ep)
                self._close_ws(ws)
                continue
            except Exception as e:  # noqa: BLE001
                errors.append(type(e).__name__)
                self.endpoints.failed(ep)
                self._close_ws(ws)
                continue
            self.endpoints.ok(ep)
            return ws, ready, ep
        if errors and all(e == "auth" for e in errors):
            raise AuthError()
        raise ConnectionError(", ".join(errors) or "no endpoints")

    def _serve(self, ws, ready, ep) -> str:
        """Send audio out and read results in over one connection. Returns done | dropped | timeout | abort."""
        if self._resume < self.audio.base:          # a long outage overflowed the log: that audio is gone
            self.stats.lost_s += (self.audio.base - self._resume) / SR
            self._resume = self.audio.base
        conn_base = self._resume
        self.stats.connections += 1
        if self.stats.connections > 1:
            self.stats.reconnects += 1
            self._committer.on_reconnect()
        self._ws = ws
        dead, flushed = threading.Event(), threading.Event()
        rx = threading.Thread(target=self._rx, args=(ws, conn_base, dead, flushed), name="sqf-rx", daemon=True)
        rx.start()
        self.stats.endpoint, self.stats.engine = ep.name, str(ready.get("engine") or "")
        self._emit("connected", endpoint=ep.name, engine=self.stats.engine, resumed_s=conn_base / SR)
        pos, t_conn, stop_sent = conn_base, time.monotonic(), False
        try:
            while True:
                if self._abort.is_set():
                    return "abort"
                if flushed.is_set():                # rx sets `flushed` before `dead`, so test it first
                    return "done"
                if dead.is_set():
                    return "dropped"
                total = self.audio.total
                if pos < total:
                    backlog = total - pos
                    if backlog > 2 * FRAME:         # catching up: never faster than CATCHUP x real time
                        wait = t_conn + (pos - conn_base) / SR / CATCHUP - time.monotonic()
                        if wait > 0:
                            self._abort.wait(min(wait, 0.05))
                            continue
                    data = self.audio.read(pos, min(backlog, 8 * FRAME))
                    if not data:
                        continue
                    ws.send(data)
                    pos += len(data) // 2
                    continue
                if self.audio.closed:
                    if not stop_sent:
                        ws.send(json.dumps({"type": "stop"}))
                        stop_sent = True
                        if self._deadline == float("inf"):
                            self._deadline = time.monotonic() + self.grace_s
                    elif time.monotonic() > self._deadline:
                        return "timeout"
                self.audio.wait(0.05)
        except (ConnectionClosed, OSError) as e:
            log.info("connection lost: %s", e.__class__.__name__)
            return "dropped"
        finally:
            self._ws = None
            self._close_ws(ws)
            rx.join(2.0)

    def _rx(self, ws, conn_base: int, dead: threading.Event, flushed: threading.Event) -> None:
        code = None
        try:
            for raw in ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    m = json.loads(raw)
                except ValueError:
                    continue
                kind = m.get("type")
                if kind == "partial":
                    self._on_partial(m)
                elif kind == "final":
                    self._on_final(m, conn_base)
                elif kind == "app_ping":
                    ws.send(json.dumps({"type": "app_pong", "id": m.get("id")}))
                elif kind == "flushed":
                    flushed.set()
                elif kind == "error":
                    log.warning("server error: %s (recoverable=%s)", m.get("error"), m.get("recoverable"))
        except ConnectionClosed as e:
            code = e.rcvd.code if e.rcvd else None
        except Exception:  # noqa: BLE001
            log.exception("receiver failed")
        finally:
            log.info("receiver ended (close code %s)", code)
            dead.set()

    def _on_partial(self, m: dict) -> None:
        text = m.get("text") or ""
        self.stats.partials += 1
        delta, _ = self._committer.on_partial(text)
        if delta:
            self._type(delta)
        self._emit("caption", text=text)

    def _on_final(self, m: dict, conn_base: int) -> None:
        try:
            t0, t1 = float(m.get("t0") or 0.0), float(m.get("t1") or 0.0)
        except (TypeError, ValueError):
            t0 = t1 = 0.0
        self.stats.finals += 1
        reason = m.get("empty_reason")
        if reason in ("decode_error", "overload_dropped"):   # the server could not transcribe this phrase: keep it
            saved = self._save_lost(conn_base + int(t0 * SR), conn_base + int(t1 * SR), "failed")
            self._emit("warn", message="a phrase could not be transcribed", saved=saved)
        with self._lock:
            self._resume = max(self._resume, conn_base + int(round(t1 * SR)))
            self.audio.trim(self._resume)
        delta, _ = self._committer.on_final(m.get("text") or "")
        if delta:
            self._type(delta)
        self._emit("caption", text="")
