"""Global hotkey engine, taken from QuietFlow (same behaviour, trimmed) so the keys feel the same.

hold    hold the combo to talk, release to finish. DOUBLE-TAP it to lock hands-free; press it again (or Esc) to finish.
        A single quick tap is discarded.
toggle  each press of the combo starts / stops.
Esc always cancels. `exclude` stops two engines on overlapping modifiers (Ctrl+Win, Alt+Win) firing each other: an
engine does not fire while any of its excluded keys is also held.
"""
from __future__ import annotations

import time

_ALIASES = {
    "left ctrl": "ctrl", "right ctrl": "ctrl",
    "left shift": "shift", "right shift": "shift",
    "left alt": "alt", "right alt": "alt", "alt gr": "alt",
    "left windows": "windows", "right windows": "windows",
    "win": "windows", "cmd": "windows", "command": "windows", "meta": "windows",
    "left cmd": "windows", "right cmd": "windows", "left meta": "windows", "right meta": "windows",
    "option": "alt", "left option": "alt", "right option": "alt",
}
ALL_MODIFIERS = {"ctrl", "alt", "shift", "windows"}


def canon(name) -> str:
    if not name:
        return ""
    n = str(name).lower()
    return _ALIASES.get(n, n)


class HotkeyEngine:
    def __init__(self, combo, mode, on_start, on_stop, on_cancel, double_tap_seconds: float = 0.4,
                 tap_max_seconds: float = 0.35, exclude=None, clock=time.time):
        self.combo = {canon(k) for k in combo}
        self.exclude = {canon(k) for k in (exclude or [])} - self.combo
        self.mode = mode                           # "hold" | "toggle"
        self.on_start, self.on_stop, self.on_cancel = on_start, on_stop, on_cancel
        self.double_tap_seconds = float(double_tap_seconds)
        self.tap_max_seconds = float(tap_max_seconds)
        self._clock = clock
        self.active = False
        self.locked = False                        # hands-free lock (hold mode, after a double-tap)
        self._down: set[str] = set()
        self._combo_down_at = 0.0
        self._last_tap_at = 0.0
        self._hook = None

    def start(self) -> None:
        from . import osio
        self._hook = osio.hook_keys(self._event)

    def stop(self) -> None:
        if self._hook is not None:
            self._hook()
            self._hook = None

    def reset(self) -> None:
        """Forget a half-finished gesture (the app ended the session by itself, e.g. no microphone)."""
        self.active = False
        self.locked = False

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.reset()

    # ---- internals ----
    def _fire_ok(self, downset) -> bool:
        """The combo is fully held AND no excluded key is."""
        return self.combo <= downset and not (self.exclude & downset)

    def _combo_pressed(self) -> None:
        now = self._clock()
        if self.mode == "toggle":
            if self.active:
                self.active = False
                self.locked = False
                self.on_stop()
            else:
                self.active = True
                self.on_start()
            return
        if self.active and self.locked:
            self.active = False
            self.locked = False
            self.on_stop()
            return
        if self.active:
            return
        if self.double_tap_seconds > 0 and (now - self._last_tap_at) <= self.double_tap_seconds:
            self._last_tap_at = 0.0
            self.active = True
            self.locked = True
            self.on_start()
        else:
            self.active = True
            self.locked = False
            self._combo_down_at = now
            self.on_start()

    def _combo_released(self) -> None:
        if self.mode != "hold" or not self.active or self.locked:
            return
        now = self._clock()
        if self.double_tap_seconds > 0 and now - self._combo_down_at <= self.tap_max_seconds:
            self.active = False
            self._last_tap_at = now
            self.on_cancel()                       # too short to be speech: a tap, which may be half of a double-tap
        else:
            self.active = False
            self.on_stop()

    def _event(self, e) -> None:
        name = canon(getattr(e, "name", None))
        if not name:
            return
        if e.event_type == "down":
            if name == "esc" and self.active:
                self.active = False
                self.locked = False
                self.on_cancel()
                return
            if name in self.combo:
                before = self._fire_ok(self._down)
                self._down.add(name)
                if self._fire_ok(self._down) and not before:
                    self._combo_pressed()
            else:
                self._down.add(name)
        else:                                      # up
            was_ok = self._fire_ok(self._down)
            self._down.discard(name)
            if not (self.combo <= self._down):
                self._combo_released()
            elif not was_ok and self._fire_ok(self._down) and not self.active:
                # An EXCLUDED key was released while the combo stayed held (hold Alt, press Ctrl+Win, release Alt): the
                # combo only just became valid, and firing is wired to a combo key going DOWN, so without this the
                # user would be holding the combo with nothing happening.
                self._combo_pressed()
