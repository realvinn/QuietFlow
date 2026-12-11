"""SQF application: hotkeys -> microphone -> session -> typist, with the pill as the only UI.

Threads: the `keyboard` hook, each session's network threads and the typist never touch Tk; they put tuples on
`self.q`, which `_pump` drains on the Tk main thread every 50 ms (QuietFlow's pattern, kept on purpose).
"""
from __future__ import annotations

import logging
import os
import queue
import sys
import time
import tkinter as tk
from pathlib import Path

from . import __version__, osio
from . import config as cfgmod
from .audio import AudioLog, Mic, MicError, WavMic
from .hotkeys import ALL_MODIFIERS, HotkeyEngine
from .pill import Pill
from .session import Session
from .typist import Typist

log = logging.getLogger("sqf.app")
NAMES = {"stream": "Stream", "chunk": "Chunk"}


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    launcher = Path(__file__).resolve().parent.parent / "sqf.pyw"
    return f'"{pyw if pyw.exists() else sys.executable}" "{launcher}"'


class App:
    def __init__(self, cfg: dict, endpoints: cfgmod.EndpointList, key: str):
        self.cfg, self.endpoints, self.key = cfg, endpoints, key
        self.q: queue.Queue = queue.Queue()
        self.cur = None                 # the session being dictated into: {mic, audio, session, t0}
        self.finishing: set = set()     # sessions that were stopped and are still waiting for their last words
        self._last_watch = 0.0
        self.root = self.pill = self.typist = self.dictate = self.switch = None

    # ------------------------------------------------------------------ setup
    def gesture(self, mode: str | None = None) -> str:
        return self.cfg["gesture_" + (mode or self.cfg["mode"])]

    def run(self) -> int:
        osio.prepare_process()
        if not self.endpoints:                      # nothing to dictate to: explain once and exit (before any hook/window)
            log.warning("no endpoints configured")
            osio.message_box(cfgmod.no_server_message() + "\n\nThen start SQF again.")
            return 1
        if not osio.acquire_single_instance():
            osio.message_box("SQF is already running (look for the small pill at the bottom of the screen).")
            return 0
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("SQF")
        self.pill = Pill(self.root, self.cfg["pill_position"], self.cfg["pill"], on_click=self.toggle_mode, menu=self._menu)
        guard = osio.password_focused if self.cfg["skip_password_fields"] else None
        self.typist = Typist(guard_fn=guard, notify=lambda kind: self.q.put(("typist", kind)),
                             smart_space_s=self.cfg["smart_space_seconds"])
        self.typist.start()
        put = self.q.put
        self.dictate = HotkeyEngine(self.cfg["hotkey"], self.gesture(), lambda: put(("start",)), lambda: put(("stop",)),
                                    lambda: put(("cancel",)), self.cfg["double_tap_seconds"], self.cfg["tap_max_seconds"],
                                    exclude=ALL_MODIFIERS)
        self.switch = HotkeyEngine(self.cfg["mode_hotkey"], "toggle", lambda: put(("mode",)), lambda: put(("mode",)),
                                   lambda: None, 0, 0, exclude=ALL_MODIFIERS)
        try:
            self.dictate.start()
            self.switch.start()
        except Exception as e:  # noqa: BLE001
            log.exception("keyboard hook failed")
            osio.message_box(f"SQF could not listen for the hotkey: {e}")
            return 1
        self.pill.idle(self.cfg["mode"])
        if not self.key and not any(e.url.startswith("ws://") for e in self.endpoints.items):
            self.pill.flash("No API key yet: run  python -m sqf --set-key", ok=False, ms=8000)
        log.info("SQF %s ready: mode=%s hotkey=%s switch=%s endpoints=%s", __version__, self.cfg["mode"],
                 "+".join(self.cfg["hotkey"]), "+".join(self.cfg["mode_hotkey"]), [e.name for e in self.endpoints.items])
        self.root.after(50, self._pump)
        try:
            self.root.mainloop()
        finally:
            self._shutdown()
        return 0

    def _shutdown(self) -> None:
        for eng in (self.dictate, self.switch):
            try:
                eng.stop()
            except Exception:  # noqa: BLE001
                pass
        if self.cur:
            self.cur["mic"].stop()
            self.cur["session"].cancel()
        for s in list(self.finishing):
            s.cancel()
        if self.typist:
            self.typist.stop()

    # ------------------------------------------------------------------ the pump (Tk thread)
    def _pump(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                try:
                    self._handle(item)
                except Exception:  # noqa: BLE001
                    log.exception("handler failed for %s", item[0])
        except queue.Empty:
            pass
        now = time.monotonic()
        if now - self._last_watch > 1.0:
            self._last_watch = now
            if self.cur and self.cur["mic"].stalled(3.0):
                self.pill.status("No audio from the microphone", warn=True)
        self.root.after(50, self._pump)

    def _handle(self, item) -> None:
        kind = item[0]
        if kind == "start":
            self._begin()
        elif kind == "stop":
            self._end(cancel=False)
        elif kind == "cancel":
            self._end(cancel=True)
        elif kind == "mode":
            self.toggle_mode()
        elif kind == "typist":
            self._typist_note(item[1])
        elif kind == "ev":
            self._session_event(item[1], item[2], item[3])
        elif kind == "quit":
            self.root.quit()

    # ------------------------------------------------------------------ dictation
    def _hint(self) -> str:
        if self.dictate.locked or self.dictate.mode == "toggle":
            return "tap to stop · Esc cancels"
        return "release to insert · Esc cancels"

    def _begin(self) -> None:
        if self.cur:
            return
        if not self.endpoints:
            self.pill.flash("No server set: run  python -m sqf --set-server URL", ok=False, ms=8000)
            self.dictate.reset()
            return
        audio = AudioLog()
        test_wav = os.environ.get("SQF_TEST_WAV")                    # test hook: play a WAV instead of the microphone
        mic = WavMic(audio, test_wav) if test_wav else Mic(audio, self.cfg["input_device"])
        try:
            mic.start()
        except MicError as e:
            log.warning("microphone: %s", e)
            self.pill.flash(str(e)[:90], ok=False, ms=6000)
            self.dictate.reset()
            return
        holder = {}

        def on_event(kind, data):
            self.q.put(("ev", holder.get("s"), kind, data))

        sess = Session(self.endpoints, self.key, self.cfg["mode"], audio, self.typist.push, on_event,
                       agreement=self.cfg["agreement"], holdback=self.cfg["holdback"], grace_s=self.cfg["finish_grace_seconds"])
        holder["s"] = sess
        self.cur = {"mic": mic, "audio": audio, "session": sess, "t0": time.monotonic()}
        sess.start()
        self.pill.listening(self.cfg["mode"], self._hint(), self.dictate.locked)
        log.info("dictation started (%s)", self.cfg["mode"])

    def _end(self, cancel: bool) -> None:
        if not self.cur:
            return
        cur, self.cur = self.cur, None
        cur["mic"].stop()                                   # keeps the tail of the last word, then closes the audio log
        sess = cur["session"]
        if cancel:
            sess.cancel()
            self.typist.cancel_pending()
            for s in list(self.finishing):
                s.cancel()
            self.finishing.clear()
            if time.monotonic() - cur["t0"] > 0.6:          # a quick tap (half of a double-tap) is not worth a message
                self.pill.flash("Cancelled", ok=False, ms=900)
            self.pill.idle(self.cfg["mode"])
            log.info("dictation cancelled")
        else:
            self.finishing.add(sess)
            sess.finish()
            self.pill.finishing()
            log.info("dictation stopped after %.1fs", time.monotonic() - cur["t0"])

    def _session_event(self, sess, kind: str, data: dict) -> None:
        current = bool(self.cur) and self.cur["session"] is sess
        if kind == "connected":
            if current:
                self.pill.set_endpoint(data["endpoint"])
                self.pill.clear_status()
        elif kind == "caption":
            if current:
                self.pill.caption(data["text"])
        elif kind == "reconnecting":
            if current:
                self.pill.status(f"Reconnecting… {data['buffered_s']:.0f}s of speech kept", warn=True)
        elif kind == "no_server":
            self.pill.flash("No server set: run  python -m sqf --set-server URL", ok=False, ms=8000)
            self._session_over(sess)
        elif kind == "auth_failed":
            self.pill.flash("API key missing or rejected (run: python -m sqf --set-key)", ok=False, ms=8000)
            self._session_over(sess)
        elif kind == "warn":
            self.pill.flash(data.get("message", "warning"), ok=False, ms=4000)
        elif kind == "giveup":
            self.pill.flash(f"No connection: {data['lost_s']:.0f}s of speech saved to the lost folder", ok=False, ms=8000)
        elif kind == "done":
            self._session_over(sess)

    def _session_over(self, sess) -> None:
        self.finishing.discard(sess)
        if self.cur and self.cur["session"] is sess:        # it ended by itself while the user was still talking
            self.cur["mic"].stop()
            self.cur = None
            self.dictate.reset()
        if not self.cur and not self.finishing:
            self.pill.idle(self.cfg["mode"])

    def _typist_note(self, kind: str) -> None:
        if kind == "blocked":
            self.pill.flash("Windows blocked typing (is that window running as administrator?)", ok=False, ms=6000)
        elif kind == "password":
            self.pill.flash("Skipped a password field", ok=False, ms=2500)

    # ------------------------------------------------------------------ mode, menu
    def toggle_mode(self) -> None:
        if self.cur or self.finishing:
            self.pill.flash("Finish dictating first", ok=False, ms=1200)
            return
        new = "chunk" if self.cfg["mode"] == "stream" else "stream"
        self.cfg["mode"] = new
        self.dictate.set_mode(self.gesture(new))
        try:
            cfgmod.save(self.cfg)
        except OSError as e:
            log.warning("could not save the mode: %s", e)
        self.pill.idle(new)
        how = "tap to start, tap to stop" if self.gesture(new) == "toggle" else "hold to talk"
        self.pill.flash(f"{NAMES[new]} mode: {how}", ok=True, ms=2200)
        log.info("mode -> %s", new)

    def _menu(self):
        other = "Chunk" if self.cfg["mode"] == "stream" else "Stream"
        auto = osio.autostart_enabled()
        return [(f"Switch to {other} mode", self.toggle_mode),
                (("✓ " if auto else "    ") + "Start at login", self._toggle_autostart),
                ("Open config file", self._open_config),
                ("Open log file", lambda: self._open(cfgmod.home_dir() / "sqf.log")),
                None,
                ("Quit SQF", lambda: self.q.put(("quit",)))]

    def _toggle_autostart(self) -> None:
        on = not osio.autostart_enabled()
        ok = osio.set_autostart(autostart_command() if on else None)
        self.pill.flash((("Will start at login" if on else "Will not start at login")) if ok else "Could not change autostart",
                        ok=ok, ms=2000)

    def _open_config(self) -> None:
        path = cfgmod.config_path()
        if not path.exists():
            cfgmod.save(self.cfg)
        self._open(path)

    @staticmethod
    def _open(path) -> None:
        try:
            osio.open_path(path)
        except OSError:
            pass
