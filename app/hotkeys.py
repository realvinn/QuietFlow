"""Global hotkey engine.

Hold mode (default):
  - Hold the combo to talk; release to insert.
  - DOUBLE-TAP the combo to lock recording hands-free; press the combo
    again (or Esc) to finish. A single quick tap is discarded.
Toggle mode: each combo press starts/stops.
Esc always cancels. `paused` mutes everything.

`exclude` lets several engines coexist without stepping on each other: an
engine won't fire if any of its excluded keys are also held. E.g. the dictation
combo ctrl+windows excludes {alt, shift} so ctrl+alt / shift+windows (the Ask
hotkeys) never also trigger dictation.
"""
import time

import keyboard

_ALIASES = {
    "left ctrl": "ctrl", "right ctrl": "ctrl",
    "left shift": "shift", "right shift": "shift",
    "left alt": "alt", "right alt": "alt", "alt gr": "alt",
    "left windows": "windows", "right windows": "windows",
    # macOS equivalents: "windows" in a config combo means the OS key, so the same
    # ["alt", "windows"] binding is Alt+Win on Windows and Option+Cmd on a Mac.
    "cmd": "windows", "command": "windows", "meta": "windows",
    "left cmd": "windows", "right cmd": "windows",
    "left command": "windows", "right command": "windows",
    "left meta": "windows", "right meta": "windows",
    "option": "alt", "left option": "alt", "right option": "alt",
}


def _canon(name: str | None) -> str:
    if not name:
        return ""
    n = name.lower()
    return _ALIASES.get(n, n)


class HotkeyEngine:
    def __init__(self, combo, mode, on_start, on_stop, on_cancel,
                 double_tap_seconds: float = 0.4, tap_max_seconds: float = 0.35,
                 exclude=None, on_paused=None):
        self.combo = {_canon(k) for k in combo}
        self.exclude = {_canon(k) for k in (exclude or [])} - self.combo
        self.mode = mode  # "hold" | "toggle"
        self.on_start = on_start
        self.on_stop = on_stop
        self.on_cancel = on_cancel
        self.on_paused = on_paused  # fired when the combo is pressed while paused
        self.double_tap_seconds = float(double_tap_seconds)
        self.tap_max_seconds = float(tap_max_seconds)

        self.active = False
        self.locked = False
        self.paused = False
        # Every key seen down at any point during the current/last activation. Lets
        # the app detect a modifier held alongside the combo (e.g. Ask+Shift = new
        # chat) without a release-order race at stop time.
        self.held_keys: set[str] = set()
        self._down: set[str] = set()
        self._combo_down_at = 0.0
        self._last_tap_at = 0.0
        self._hook = None

    def start(self):
        self._hook = keyboard.hook(self._event)

    def stop(self):
        if self._hook is not None:
            keyboard.unhook(self._hook)
            self._hook = None

    def reset(self):
        self.active = False
        self.locked = False

    # ---- internals ----
    def _fire_ok(self, downset) -> bool:
        """combo fully held AND no excluded key held."""
        return self.combo <= downset and not (self.exclude & downset)

    def _combo_pressed(self):
        now = time.time()
        if self.mode == "toggle":
            if self.active:
                self.active = False
                self.locked = False
                self.on_stop()
            else:
                self.active = True
                self.held_keys = set(self._down)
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
            self.held_keys = set(self._down)
            self.on_start()
        else:
            self.active = True
            self.locked = False
            self._combo_down_at = now
            self.held_keys = set(self._down)
            self.on_start()

    def _combo_released(self):
        if self.mode != "hold" or not self.active or self.locked:
            return
        now = time.time()
        held = now - self._combo_down_at
        if self.double_tap_seconds > 0 and held <= self.tap_max_seconds:
            self.active = False
            self._last_tap_at = now
            self.on_cancel()
        else:
            self.active = False
            self.on_stop()

    def _event(self, e):
        name = _canon(getattr(e, "name", None))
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
                    if self.paused:
                        if self.on_paused:
                            self.on_paused()  # tell the user why nothing happened
                    else:
                        self._combo_pressed()
            else:
                self._down.add(name)
            if self.active:
                self.held_keys.add(name)
        else:  # up
            was_ok = self._fire_ok(self._down)
            self._down.discard(name)
            if not (self.combo <= self._down):
                self._combo_released()
            elif not was_ok and self._fire_ok(self._down) and not self.active:
                # An EXCLUDED key was released while the combo stayed held, so the
                # combo only just became valid. Firing is only wired to a combo key
                # going *down*, which meant this state was unreachable: hold Alt
                # (Alt-Tab), press Ctrl+Win, release Alt — you are now holding the
                # dictation combo and nothing happens, with no way to recover but
                # to release and press again.
                if self.paused:
                    if self.on_paused:
                        self.on_paused()
                else:
                    self._combo_pressed()
