"""System tray icon. Menu actions are forwarded to the tk main thread via a queue."""
import os

import pystray
from PIL import Image, ImageDraw

STRENGTH_ORDER = ["verbatim", "light", "standard", "concise", "polished"]


def _make_icon(active: bool = True) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (40, 167, 226, 255) if active else (120, 120, 124, 255)
    d.rounded_rectangle([22, 8, 42, 38], radius=10, fill=body)
    d.arc([14, 18, 50, 50], start=0, end=180, fill=body, width=5)
    d.rectangle([30, 48, 34, 56], fill=body)
    d.rectangle([22, 56, 42, 60], fill=body)
    return img


class Tray:
    def __init__(self, command_queue, config_path, status_getter,
                 version_text="", autostart_getter=None,
                 strength_getter=None, vision_getter=None, offline_getter=None,
                 pending_getter=None):
        self.q = command_queue
        self.config_path = config_path
        self.status_getter = status_getter
        self.version_text = version_text
        self.autostart_getter = autostart_getter or (lambda: False)
        self.strength_getter = strength_getter or (lambda: "standard")
        self.vision_getter = vision_getter or (lambda: False)
        self.offline_getter = offline_getter or (lambda: False)
        self.pending_getter = pending_getter or (lambda: 0)
        self.icon = pystray.Icon(
            "QuietFlow", _make_icon(True), "QuietFlow — hold Ctrl+Win to dictate",
            menu=pystray.Menu(
                pystray.MenuItem(self._pause_label, self._toggle_pause),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("History", lambda: self.q.put("history")),
                pystray.MenuItem("Dictionary", lambda: self.q.put("dictionary")),
                pystray.MenuItem("Corrections", lambda: self.q.put("corrections")),
                pystray.MenuItem("Performance", lambda: self.q.put("stats")),
                pystray.MenuItem("Usage stats", lambda: self.q.put("usage_stats")),
                pystray.MenuItem("Snippets", lambda: self.q.put("snippets")),
                pystray.MenuItem("Calibrate mic", lambda: self.q.put("calibrate")),
                pystray.MenuItem("Cleanup strength", self._strength_menu()),
                pystray.MenuItem("Screenshot questions (vision)", self._toggle_vision,
                                 checked=lambda _i: self.vision_getter()),
                pystray.MenuItem("Offline mode (local only)", self._toggle_offline,
                                 checked=lambda _i: self.offline_getter()),
                pystray.MenuItem(self._pending_label, lambda: self.q.put("retry_pending"),
                                 visible=lambda _i: self.pending_getter() > 0),
                pystray.MenuItem("Settings…", lambda: self.q.put("settings")),
                pystray.MenuItem("Shortcuts & tips…", lambda: self.q.put("shortcuts")),
                pystray.MenuItem("Setup wizard…", lambda: self.q.put("run_wizard")),
                pystray.MenuItem("Edit config.json", self._open_config),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Start with Windows", self._toggle_autostart,
                                 checked=lambda _i: self.autostart_getter()),
                pystray.MenuItem("Check for updates", lambda: self.q.put("check_update"),
                                 enabled=lambda _i: not self.offline_getter()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(self._model_label, None, enabled=False),
                pystray.MenuItem(self._version_label, None, enabled=False),
                pystray.MenuItem("Quit", lambda: self.q.put("quit")),
            ),
        )

    def _strength_menu(self):
        def item(level):
            return pystray.MenuItem(
                level.capitalize(),
                (lambda lv: lambda _i=None: self.q.put(("set_strength", lv)))(level),
                checked=(lambda lv: lambda _i: self.strength_getter() == lv)(level),
                radio=True)
        return pystray.Menu(*[item(lv) for lv in STRENGTH_ORDER])

    def _pause_label(self, _item=None):
        paused, _ = self.status_getter()
        return "Resume dictation" if paused else "Pause dictation"

    def _pending_label(self, _item=None):
        n = self.pending_getter()
        return f"Recover {n} pending dictation{'' if n == 1 else 's'}"

    def _model_label(self, _item=None):
        _, model = self.status_getter()
        return f"Model: {model}"

    def _version_label(self, _item=None):
        return f"QuietFlow v{self.version_text}" if self.version_text else "QuietFlow"

    def _toggle_pause(self, _icon=None, _item=None):
        self.q.put("toggle_pause")

    def _toggle_autostart(self, _icon=None, _item=None):
        self.q.put("toggle_autostart")

    def _toggle_vision(self, _icon=None, _item=None):
        self.q.put("toggle_vision")

    def _toggle_offline(self, _icon=None, _item=None):
        self.q.put("toggle_offline")

    def set_autostart(self, _enabled=None):
        """Refresh the menu so check marks / radio dots reflect current state."""
        try:
            self.icon.update_menu()
        except Exception:
            pass

    # alias
    refresh = set_autostart

    def _open_config(self, _icon=None, _item=None):
        try:
            os.startfile(self.config_path)
        except Exception:
            self.q.put(("toast", (f"Open {self.config_path} manually", False)))

    def set_paused(self, paused: bool):
        self.icon.icon = _make_icon(not paused)
        self.icon.title = ("QuietFlow — paused" if paused
                           else "QuietFlow — hold Ctrl+Win to dictate")

    def run_detached(self):
        self.icon.run_detached()

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass
