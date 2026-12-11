"""Screenshot capture for screen-context questions.

Uses Pillow's ImageGrab (already a dependency) so we add no new packages.
Downscales + JPEG-compresses so the payload stays under provider limits
(Groq rejects base64 image requests over 4 MB). Safe to import off-Windows;
capture() just returns None there.
"""
import base64
import io
import sys

# Keep the cap comfortably under Groq's 4 MB base64 ceiling.
_MAX_BYTES = 3_200_000
_MAX_EDGE = 1920  # px on the longest side; plenty for reading screen text

# Screen rect (left, top, right, bottom) of the most recent capture, so answer
# highlights given as % of the screenshot can be mapped back to real pixels.
# One capture happens per ask (serialized by the app), so a module global is safe.
_LAST_RECT: tuple[int, int, int, int] | None = None


def last_capture_rect() -> tuple[int, int, int, int] | None:
    return _LAST_RECT


def _virtual_screen_rect():
    """Rect of the full multi-monitor desktop (Windows), or None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        gsm = ctypes.windll.user32.GetSystemMetrics
        x, y = gsm(76), gsm(77)          # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN
        w, h = gsm(78), gsm(79)          # SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
        if w > 0 and h > 0:
            return (x, y, x + w, y + h)
    except Exception:
        pass
    return None


def _active_monitor_bbox():
    """(left, top, right, bottom) of the monitor holding the foreground window, or
    None to fall back to the primary screen. Keeps a second display's content (a
    password manager, banking, another chat) out of the screenshot we send off-box."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 2)  # NEAREST

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return None
        r = mi.rcMonitor
        if r.right <= r.left or r.bottom <= r.top:
            return None
        return (r.left, r.top, r.right, r.bottom)
    except Exception:
        return None


def capture_jpeg(max_edge: int = _MAX_EDGE, quality: int = 80,
                 all_screens: bool = False) -> bytes | None:
    """Return downscaled JPEG bytes of the screen, or None on failure. Captures only
    the active monitor by default; pass all_screens=True to grab every display."""
    try:
        from PIL import ImageGrab
    except Exception:
        return None
    global _LAST_RECT
    rect = None
    try:
        if all_screens:
            img = ImageGrab.grab(all_screens=True)
            rect = _virtual_screen_rect()
        else:
            bbox = _active_monitor_bbox()
            if bbox:
                # all_screens=True is REQUIRED even though we want one monitor.
                # Without it Pillow grabs the primary display only and then crops,
                # so a bbox belonging to any other monitor lands outside the
                # captured pixels and yields a pure-black image -- verified on a
                # two-monitor setup: bbox (2560,-394,3640,1526) came back with
                # extrema (0,0) on every channel. With it, bbox is interpreted in
                # virtual-desktop coordinates (negative origins included) and the
                # crop is correct. The privacy property is unchanged: we still send
                # exactly the active monitor, never the whole desktop.
                img = ImageGrab.grab(bbox=bbox, all_screens=True)
            else:
                img = ImageGrab.grab()
            rect = bbox
    except Exception:
        try:
            img = ImageGrab.grab()  # last-resort primary screen
            rect = None
        except Exception:
            return None
    if img is None:
        return None
    # Primary-screen grabs start at (0, 0); size read before any downscale.
    _LAST_RECT = rect or (0, 0, img.size[0], img.size[1])
    try:
        img = img.convert("RGB")
        w, h = img.size
        scale = min(1.0, max_edge / max(w, h)) if max(w, h) else 1.0
        if scale < 1.0:
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
        data = None
        for q in (quality, 65, 50, 40, 30):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=q)
            data = buf.getvalue()
            if len(data) <= _MAX_BYTES:
                return data
        return data  # best effort even if still large
    except Exception:
        return None


def capture_base64(max_edge: int = _MAX_EDGE, quality: int = 80,
                   all_screens: bool = False) -> str | None:
    data = capture_jpeg(max_edge, quality, all_screens)
    return base64.b64encode(data).decode("ascii") if data else None


def available() -> bool:
    """True if screenshots are possible here (Pillow present, on a desktop OS)."""
    if sys.platform not in ("win32", "darwin"):
        return False
    try:
        from PIL import ImageGrab  # noqa: F401
        return True
    except Exception:
        return False
