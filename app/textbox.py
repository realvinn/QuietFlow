"""Understand the focused text box before inserting.

Goal: never dictate into a password/secure field, and keep single-line fields
on one line. Best-effort and conservative — it only *acts* on high-confidence
signals (a confirmed password field), so a wrong guess never blocks normal
dictation.

Detection tiers (Windows):
  1. UI Automation via the optional `uiautomation` package (best — sees browser
     and Electron fields). Enable with: pip install uiautomation
  2. Win32 GetGUIThreadInfo + window class/style (covers native EDIT controls).
Off-Windows it returns "unknown" and the caller proceeds normally.

`classify()` is pure and unit-tested; `inspect()` wraps the OS calls.
"""
import sys

_IS_WIN = sys.platform == "win32"

_EDIT_CLASSES = {"edit", "textbox", "richedit", "richedit20w", "richedit20a", "richedit50w"}


def classify(control_type: str = "", is_password: bool = False,
             class_name: str = "", multiline=None) -> dict:
    """Pure: turn raw control signals into {editable, password, multiline, kind}."""
    ct = (control_type or "").lower()
    cls = (class_name or "").lower()

    if is_password or "password" in ct:
        return {"editable": True, "password": True, "multiline": False, "kind": "password"}

    is_doc = "document" in ct
    is_edit = ("edit" in ct or "text" in ct or cls in _EDIT_CLASSES
               or any(c in cls for c in _EDIT_CLASSES))
    editable = True if (is_doc or is_edit) else None

    if multiline is None:
        multiline = True if is_doc else None  # documents are multiline; edits unknown

    kind = "document" if is_doc else ("edit" if is_edit else "unknown")
    return {"editable": editable, "password": False, "multiline": multiline, "kind": kind}


def _via_uia() -> dict | None:
    import uiautomation as auto  # optional dependency
    ctrl = auto.GetFocusedControl()
    if not ctrl:
        return None
    ct = ""
    try:
        ct = ctrl.ControlTypeName or ""
    except Exception:
        pass
    cls = ""
    try:
        cls = ctrl.ClassName or ""
    except Exception:
        pass
    pw = False
    try:
        pw = bool(getattr(ctrl, "IsPassword", False))
    except Exception:
        pw = False
    return {"control_type": ct, "password": pw, "class": cls, "multiline": None}


def _via_win32() -> dict | None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                    ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                    ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                    ("rcCaret", wintypes.RECT)]

    user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG

    gti = GUITHREADINFO()
    gti.cbSize = ctypes.sizeof(GUITHREADINFO)
    if not user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
        return None
    hwnd = gti.hwndFocus or gti.hwndActive
    if not hwnd:
        return None
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    cls = buf.value or ""
    style = user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
    ES_PASSWORD, ES_MULTILINE = 0x20, 0x4
    is_edit = cls.lower() in _EDIT_CLASSES
    pw = is_edit and bool(style & ES_PASSWORD)
    multiline = bool(style & ES_MULTILINE) if is_edit else None
    return {"control_type": cls, "password": pw, "class": cls, "multiline": multiline}


def inspect() -> dict:
    """Best-effort snapshot of the focused control. Never raises."""
    base = {"editable": None, "password": False, "multiline": None, "kind": "unknown", "source": "none"}
    if not _IS_WIN:
        return base
    raw, src = None, "none"
    try:
        raw = _via_uia()
        if raw is not None:
            src = "uia"
    except Exception:
        raw = None
    if raw is None:
        try:
            raw = _via_win32()
            if raw is not None:
                src = "win32"
        except Exception:
            raw = None
    if raw is None:
        return base
    out = classify(raw.get("control_type", ""), raw.get("password", False),
                   raw.get("class", ""), raw.get("multiline"))
    out["source"] = src
    return out
