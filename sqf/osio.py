"""Picks the platform backend: winio (Windows) or macio (macOS). Everything outside these two files is shared."""
from __future__ import annotations

import sys

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

if IS_MAC:
    from . import macio as _b
else:
    from . import winio as _b

type_text = _b.type_text                              # (text) -> bool: type at the caret as Unicode
modifiers_down = _b.modifiers_down                    # () -> {"ctrl","alt","win"} physically held ("win" = Cmd on a Mac)
password_focused = _b.password_focused
work_area_of_foreground = _b.work_area_of_foreground  # (fallback) -> (left, top, right, bottom)
no_activate = _b.no_activate                          # (tk window): clickable but never takes focus
prepare_process = _b.prepare_process                  # before Tk: DPI awareness / agent-app activation policy
acquire_single_instance = _b.acquire_single_instance
autostart_enabled = _b.autostart_enabled
set_autostart = _b.set_autostart                      # (command | None)
hook_keys = _b.hook_keys                              # (callback) -> unhook
message_box = _b.message_box
open_path = _b.open_path
permission_report = _b.permission_report              # lines for --selftest about OS permissions
