"""Puts dictated text into whatever has focus, in order, without ever fighting the user's keyboard.

A single worker thread drains a queue, so text from a session can never interleave or reorder. Before typing it
  * waits while Ctrl, Alt or Win are physically down (a character typed under a held modifier becomes a shortcut:
    Ctrl+A, Win+L ...), and types the moment they are released. In stream mode with a tap gesture no key is held while
    you talk, so text is live; with hold-to-talk it appears when you let go. The pill shows the live words meanwhile.
  * skips a native password field,
  * flattens newlines and control characters to spaces (an Enter in a chat box would SEND the message).
`cancel_pending()` (Esc) drops everything not yet typed. Text already typed is never touched.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time

from . import osio

log = logging.getLogger("sqf.typist")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def sanitize(text: str) -> str:
    """Newlines, tabs and other control characters become one space; everything else is kept exactly."""
    return _CONTROL.sub(" ", text)


class Typist(threading.Thread):
    def __init__(self, type_fn=osio.type_text, mods_fn=osio.modifiers_down, guard_fn=None, notify=None,
                 smart_space_s: float = 20.0, clock=time.monotonic):
        super().__init__(name="sqf-typist", daemon=True)
        self.type_fn, self.mods_fn, self.guard_fn = type_fn, mods_fn, guard_fn
        self.notify = notify or (lambda kind: None)
        self.smart_space_s = float(smart_space_s)
        self._clock = clock
        self._q: queue.Queue = queue.Queue()
        self._epoch = 0
        self._last_end = None
        self._last_char = ""
        self.typed_chars = 0

    def push(self, text: str, first: bool = False) -> None:
        """Queue text. `first` marks the first insertion of a dictation (it may get a leading space)."""
        self._q.put((self._epoch, text, first))

    def cancel_pending(self) -> None:
        self._epoch += 1
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def stop(self) -> None:
        self._q.put(None)

    def idle(self) -> bool:
        return self._q.empty()

    def run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            epoch, text, first = item
            if epoch != self._epoch:
                continue
            try:
                self._insert(epoch, text, first)
            except Exception:  # noqa: BLE001
                log.exception("typing failed")

    def _insert(self, epoch: int, text: str, first: bool) -> None:
        waited = False
        while self.mods_fn():
            if epoch != self._epoch:
                return
            if not waited:
                waited = True
                self.notify("waiting")
            time.sleep(0.025)
        if waited:
            self.notify("typing")
        if epoch != self._epoch:
            return
        if self.guard_fn and self.guard_fn():
            self.notify("password")
            return
        text = sanitize(text)
        if not text:
            return
        if (first and self._last_end is not None and self._clock() - self._last_end <= self.smart_space_s
                and not text[0].isspace() and self._last_char and not self._last_char.isspace()):
            text = " " + text                        # a new dictation right after the last one: keep the words apart
        if not self.type_fn(text):
            self.notify("blocked")
            return
        self.typed_chars += len(text)
        self._last_end, self._last_char = self._clock(), text[-1]
