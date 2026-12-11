"""Detect the foreground window and classify it into a dictation context.

Pure ctypes (stdlib only), safe to import anywhere — off-Windows everything
no-ops and you get ("", None) / "generic". This is the single source of truth
for "what app am I typing into"; insert.py and intents.py both build on it.

Contexts: mail | terminal | code | browser | generic
"""
from __future__ import annotations

import os
import sys
from typing import NamedTuple, Optional

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_QUERY_INFORMATION = 0x0400   # denied by a higher-integrity process


class WindowInfo(NamedTuple):
    title: str
    exe: Optional[str]  # process basename, lowercased, e.g. "chrome.exe"


# ----- exe -> context buckets (lowercase basenames) ------------------------
_MAIL_EXES = {"outlook.exe", "hxoutlook.exe", "hxmail.exe", "thunderbird.exe", "em_exec.exe"}

TERMINAL_PROCESSES = {
    "cmd.exe", "conhost.exe", "openconsole.exe", "windowsterminal.exe", "wt.exe",
    "powershell.exe", "powershell_ise.exe", "pwsh.exe",
    "wsl.exe", "wslhost.exe", "ubuntu.exe", "debian.exe", "kali.exe", "bash.exe",
    "alacritty.exe", "wezterm-gui.exe", "wezterm.exe", "mintty.exe", "putty.exe",
    "kitty.exe", "hyper.exe", "conemu.exe", "conemu64.exe", "tabby.exe", "warp.exe",
}

_CODE_EXES = {
    "code.exe", "code - insiders.exe", "cursor.exe", "windsurf.exe", "devenv.exe",
    "pycharm64.exe", "pycharm.exe", "idea64.exe", "webstorm64.exe", "rider64.exe",
    "goland64.exe", "clion64.exe", "sublime_text.exe", "notepad++.exe", "atom.exe",
    "antigravity.exe",
}

_BROWSER_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "arc.exe", "comet.exe",
    "opera.exe", "opera_gx.exe", "vivaldi.exe", "iexplore.exe",
}

# Title substrings (lowercased) meaning a browser tab is actually webmail.
_WEBMAIL_TITLE_MARKERS = (
    " - gmail", "gmail -", "mail - ", " - outlook", "outlook.com", "mail.google",
    "proton mail", "protonmail", "fastmail", "yahoo mail", "zoho mail",
    "icloud mail", "tutanota",
)


def _exe_for_pid(pid: int) -> Optional[str]:
    if not pid:
        return None
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return (os.path.basename(buf.value) or "").lower() or None
    finally:
        _kernel32.CloseHandle(handle)


def self_is_elevated() -> bool:
    """True when QuietFlow itself is running as administrator."""
    if not _IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def foreground_blocks_input() -> bool:
    """True when Windows will silently DISCARD synthetic input to the focused window.

    Windows UIPI forbids a medium-integrity process from injecting keystrokes into
    a higher-integrity (elevated) window. There is no error and no exception: the
    clipboard copy succeeds, `keyboard.send("ctrl+v")` returns cleanly, and the
    text simply never arrives. From the user's side the hotkey "does nothing in
    that one app" while working everywhere else.

    Detected by access rights rather than by reading the token, which is itself
    blocked. Every same-user process at OUR integrity level grants
    PROCESS_QUERY_INFORMATION; one running higher denies it while still allowing
    PROCESS_QUERY_LIMITED_INFORMATION. If we are already elevated, nothing is
    above us that we care about, so this is always False.
    """
    if not _IS_WINDOWS or self_is_elevated():
        return False
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        limited = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not limited:
            return False              # not even visible to us; not our case
        _kernel32.CloseHandle(limited)
        full = _kernel32.OpenProcess(_PROCESS_QUERY_INFORMATION, False, pid.value)
        if full:
            _kernel32.CloseHandle(full)
            return False              # same integrity: input will be delivered
        return True
    except Exception:
        return False                  # never block a dictation on a failed probe


def get_active_window() -> WindowInfo:
    """(title, exe_basename) of the foreground window. Never raises."""
    if not _IS_WINDOWS:
        return WindowInfo("", None)
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return WindowInfo("", None)
        length = _user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            if _user32.GetWindowTextW(hwnd, buf, length + 1) > 0:
                title = buf.value
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return WindowInfo(title, _exe_for_pid(pid.value))
    except Exception:
        return WindowInfo("", None)


def classify_window(info: WindowInfo) -> str:
    """mail | terminal | code | browser | generic."""
    exe = (info.exe or "").lower()
    title = (info.title or "").lower()

    if exe in _BROWSER_EXES:
        if any(m in title for m in _WEBMAIL_TITLE_MARKERS):
            return "mail"
        return "browser"
    if exe in _MAIL_EXES:
        return "mail"
    if exe in TERMINAL_PROCESSES:
        return "terminal"
    if exe in _CODE_EXES:
        return "code"
    # Unknown exe: last-resort title hints
    if any(m in title for m in _WEBMAIL_TITLE_MARKERS):
        return "mail"
    if any(k in title for k in ("wsl", "ubuntu@", "powershell", "command prompt")):
        return "terminal"
    return "generic"


def get_active_context() -> str:
    return classify_window(get_active_window())


# ----- back-compat helper used by insert.py --------------------------------
def is_terminal_focused() -> bool:
    info = get_active_window()
    return (info.exe or "") in TERMINAL_PROCESSES or classify_window(info) == "terminal"
