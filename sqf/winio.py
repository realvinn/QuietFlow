"""Windows-only plumbing, all through ctypes (no extra packages): typing, key state, focus guards, single instance,
autostart and DPI. Importing this on another OS is harmless; the functions just report "unsupported"."""
from __future__ import annotations

import ctypes
import logging
import sys
import time
from ctypes import wintypes

log = logging.getLogger("sqf.winio")
IS_WIN = sys.platform == "win32"

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
ES_PASSWORD = 0x20
GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = 0x08000000, 0x00000080
ERROR_ALREADY_EXISTS = 183

if IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t                       # pointer-sized, so INPUT is 40 bytes on x64 / 28 on x86

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _InputUnion(ctypes.Union):                  # MOUSEINPUT must be in the union or sizeof(INPUT) is wrong
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                    ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                    ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(GUITHREADINFO))
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.GetParent.argtypes = (wintypes.HWND,)
    user32.GetParent.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE

_VK = {"ctrl": (0x11,), "alt": (0x12,), "shift": (0x10,), "win": (0x5B, 0x5C)}


def _units(text: str) -> list[int]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return [int.from_bytes(raw[i: i + 2], "little") for i in range(0, len(raw), 2)]


def _key(unit: int, flags: int):
    i = INPUT()
    i.type = INPUT_KEYBOARD
    i.ki = KEYBDINPUT(0, unit, flags, 0, 0)
    return i


def type_text(text: str, batch: int = 24, pause: float = 0.001) -> bool:
    """Type `text` at the caret as Unicode keystrokes (no clipboard, any language, emoji). False if Windows refused the
    input, e.g. the focused window runs as administrator and SQF does not. Needs the caller to have handled newlines."""
    if not IS_WIN or not text:
        return IS_WIN
    units = _units(text)
    for i in range(0, len(units), batch):
        part = units[i: i + batch]
        events = (INPUT * (2 * len(part)))()
        for j, u in enumerate(part):
            events[2 * j] = _key(u, KEYEVENTF_UNICODE)
            events[2 * j + 1] = _key(u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        if user32.SendInput(len(events), events, ctypes.sizeof(INPUT)) != len(events):
            log.warning("SendInput refused (error %s): the focused window is probably elevated", ctypes.get_last_error())
            return False
        if len(units) > batch:
            time.sleep(pause)
    return True


def modifiers_down(names=("ctrl", "alt", "win")) -> set[str]:
    """Which of these modifiers are physically down right now (injected keys count too)."""
    if not IS_WIN:
        return set()
    return {n for n in names if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in _VK[n])}


def foreground_window() -> int:
    return int(user32.GetForegroundWindow() or 0) if IS_WIN else 0


def password_focused() -> bool:
    """True only when the focused control is a native EDIT with ES_PASSWORD. Conservative: browsers are not detectable
    without UI Automation, so this never blocks anything it is unsure about."""
    if not IS_WIN:
        return False
    try:
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if not user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
            return False
        hwnd = gti.hwndFocus or gti.hwndActive
        if not hwnd:
            return False
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, buf, 64)
        if buf.value.lower() != "edit":
            return False
        return bool(user32.GetWindowLongW(hwnd, GWL_STYLE) & ES_PASSWORD)
    except Exception:  # noqa: BLE001
        return False


def work_area_of_foreground(fallback=(0, 0, 1920, 1080)):
    """(left, top, right, bottom) of the usable area (taskbar excluded) of the monitor the user is working on."""
    if not IS_WIN:
        return fallback
    try:
        hmon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 2)      # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            if r.right > r.left and r.bottom > r.top:
                return (r.left, r.top, r.right, r.bottom)
    except Exception:  # noqa: BLE001
        pass
    return fallback


def no_activate(tk_window) -> None:
    """Make a Tk window click-able but never focus-stealing, and hide it from the taskbar and Alt-Tab. Clicking a pill
    that took focus would send the next dictation nowhere."""
    if not IS_WIN:
        return
    try:
        hwnd = user32.GetParent(tk_window.winfo_id()) or tk_window.winfo_id()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
    except Exception:  # noqa: BLE001
        pass


def set_dpi_aware() -> None:
    """Per-monitor DPI awareness, set BEFORE Tk starts, so the pill is sharp and placed in real pixels."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


_mutex = None


def acquire_single_instance(name: str = "Local\\SQF-SingleInstance-v1") -> bool:
    """False if another SQF already runs in this login session (two would both grab the same hotkey)."""
    global _mutex
    if not IS_WIN:
        return True
    h = kernel32.CreateMutexW(None, False, name)
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    if not h:
        return True                                    # the guard itself failed: better a duplicate than no app
    _mutex = h                                         # keep the handle alive for the life of the process
    return not already


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_enabled() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            winreg.QueryValueEx(k, "SQF")
            return True
    except OSError:
        return False


def set_autostart(command: str | None) -> bool:
    """Start SQF at login (command) or stop doing so (None). Per-user Run key: no admin, no scheduled task."""
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_WRITE) as k:
            if command:
                winreg.SetValueEx(k, "SQF", 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(k, "SQF")
                except FileNotFoundError:
                    pass
        return True
    except OSError as e:
        log.warning("autostart change failed: %s", e)
        return False


# ---- the interface osio.py exposes (the macOS backend, macio.py, provides the same names) ----
def prepare_process() -> None:
    set_dpi_aware()


def hook_keys(callback):
    """Call callback(event) for every key press/release (event.name, event.event_type 'down'/'up'). Returns an unhook()."""
    import keyboard
    handle = keyboard.hook(callback)
    return lambda: keyboard.unhook(handle)


def message_box(text: str, title: str = "SQF") -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    except Exception:  # noqa: BLE001
        print(text)


def open_path(path) -> None:
    import os
    try:
        os.startfile(str(path))  # noqa: S606
    except OSError:
        pass


def permission_report() -> list[str]:
    return []
