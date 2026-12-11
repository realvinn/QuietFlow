"""macOS backend (same interface as winio). Uses pyobjc, which pynput already depends on, plus pynput for the global key
hook. macOS asks the user for three permissions, once, for whichever program runs SQF (Terminal, or SQF.app):
Microphone, Accessibility (to type) and Input Monitoring (to see the hotkey). None of them can be granted from code."""
from __future__ import annotations

import logging
import os
import plistlib
import shlex
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("sqf.macio")
IS_WIN = False

# CGEventFlags masks
_FLAGS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "win": 0x100000}       # win = Command
AGENT_LABEL = "io.github.realvinn.sqf"
LAUNCH_AGENT = Path.home() / "Library/LaunchAgents" / f"{AGENT_LABEL}.plist"


def _trusted() -> bool:
    """Accessibility permission (needed to post key events). True when it cannot be determined."""
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        return True


MAX_UNITS = 20                  # a keyboard event carries at most 20 UTF-16 units; macOS silently truncates the rest


def _chunks(text: str, batch: int = 16):
    """Pieces of `text` of at most `batch` characters AND MAX_UNITS UTF-16 units (an emoji is 2), never splitting a
    surrogate pair."""
    cur, units = [], 0
    for ch in text:
        u = 2 if ord(ch) > 0xFFFF else 1
        if cur and (len(cur) >= batch or units + u > MAX_UNITS):
            yield "".join(cur)
            cur, units = [], 0
        cur.append(ch)
        units += u
    if cur:
        yield "".join(cur)


def type_text(text: str, batch: int = 16, pause: float = 0.002) -> bool:
    """Type `text` at the caret as Unicode key events (no clipboard, any language). False when macOS would drop them
    because the program has no Accessibility permission."""
    if not text:
        return True
    if not _trusted():
        log.warning("typing refused: no Accessibility permission for this program")
        return False
    import Quartz
    for chunk in _chunks(text, batch):
        n = len(chunk.encode("utf-16-le")) // 2
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, n, chunk)
            Quartz.CGEventSetFlags(ev, 0)                  # a still-held modifier must not turn the text into shortcuts
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        if len(chunk) < len(text):
            time.sleep(pause)
    return True


def modifiers_down(names=("ctrl", "alt", "win")) -> set[str]:
    try:
        import Quartz
        flags = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateCombinedSessionState)
    except Exception:  # noqa: BLE001
        return set()
    return {n for n in names if flags & _FLAGS[n]}


def password_focused() -> bool:
    return False                # not detectable reliably (secure input is also on for Terminal's own setting)


def _foreground_point():
    """Centre of the frontmost application's frontmost window, in Tk coordinates (origin top-left of the primary
    display, y down; the same space Quartz window bounds use). None when it cannot be found."""
    try:
        import Quartz
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = app.processIdentifier()
        for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly
                                                   | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []:
            b = w.get("kCGWindowBounds")
            if w.get("kCGWindowOwnerPID") == pid and w.get("kCGWindowLayer") == 0 and b and b["Width"] > 50 and b["Height"] > 50:
                return b["X"] + b["Width"] / 2, b["Y"] + b["Height"] / 2
    except Exception:  # noqa: BLE001
        pass
    return None


def work_area_of_foreground(fallback=(0, 0, 1440, 900)):
    """(left, top, right, bottom) in Tk coordinates (origin top-left of the primary display), menu bar and Dock excluded,
    of the screen holding the frontmost window (else the one under the mouse, else the primary screen)."""
    try:
        from AppKit import NSEvent, NSScreen
        screens = NSScreen.screens()
        full_h = screens[0].frame().size.height

        def box(frame):                                    # NSScreen frames are bottom-left based
            return (frame.origin.x, full_h - (frame.origin.y + frame.size.height), frame.origin.x + frame.size.width,
                    full_h - frame.origin.y)

        def hit(pt):
            if pt:
                for sc in screens:
                    l, t, r, bt = box(sc.frame())
                    if l <= pt[0] < r and t <= pt[1] < bt:
                        return sc
            return None

        m = NSEvent.mouseLocation()                        # bottom-left based
        sc = hit(_foreground_point()) or hit((m.x, full_h - m.y)) or screens[0]
        return tuple(int(x) for x in box(sc.visibleFrame()))
    except Exception:  # noqa: BLE001
        return fallback


def no_activate(tk_window) -> None:
    """A floating window that can be clicked but never becomes the key window (so focus stays in your document)."""
    _set_agent_policy()
    try:
        tk_window.tk.call("::tk::unsupported::MacWindowStyle", "style", tk_window._w, "help", "noActivates")
    except Exception:  # noqa: BLE001
        pass


def _set_agent_policy() -> None:
    try:
        from AppKit import NSApp, NSApplicationActivationPolicyAccessory
        if NSApp is not None and NSApp.activationPolicy() != NSApplicationActivationPolicyAccessory:
            NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:  # noqa: BLE001
        pass


def prepare_process() -> None:
    """No Dock icon, no menu bar: SQF is a background utility. NSApplication must NOT be created here: Tk needs its own
    NSApplication subclass, and a plain one created first makes Tk abort ("-[NSApplication macOSVersion]: unrecognized
    selector"). So the activation policy is applied right after Tk() has made the application."""
    import tkinter
    if getattr(tkinter.Tk, "_sqf_agent", False):
        return
    orig = tkinter.Tk.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        _set_agent_policy()

    tkinter.Tk.__init__ = init
    tkinter.Tk._sqf_agent = True


_lock_fd = None


def acquire_single_instance(name: str = "sqf.lock") -> bool:
    global _lock_fd
    import fcntl
    d = Path.home() / "Library/Application Support/SQF"
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(d / name), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _lock_fd = fd                                          # held until the process exits
    return True


def _legacy_agents() -> list[Path]:
    """SQF LaunchAgents written by older versions under a different label (`<something>.sqf`). Recognised by what is in
    them, not by name: the file is `<Label>.plist`, the label ends in `.sqf`, and the program it starts is SQF
    (sqf.pyw, or an executable named SQF). Anything else in the folder is left alone."""
    found = []
    try:
        candidates = sorted(LAUNCH_AGENT.parent.glob("*.sqf.plist"))
    except OSError:
        return found
    for p in candidates:
        if p.name == LAUNCH_AGENT.name:
            continue
        try:
            with open(p, "rb") as f:
                data = plistlib.load(f)
        except Exception:  # noqa: BLE001 - unreadable or not a plist: not ours to touch
            continue
        if not isinstance(data, dict):
            continue
        args = data.get("ProgramArguments")
        if (data.get("Label") == p.name[: -len(".plist")] and isinstance(args, list)
                and any(isinstance(a, str) and Path(a).name.lower().startswith("sqf") for a in args)):
            found.append(p)
    return found


def _remove_legacy_agents() -> None:
    for p in _legacy_agents():
        try:
            p.unlink()
            log.info("removed the old autostart entry %s", p.name)
        except OSError as e:
            log.warning("could not remove the old autostart entry %s: %s", p.name, e)


def autostart_enabled() -> bool:
    return LAUNCH_AGENT.exists() or bool(_legacy_agents())


def set_autostart(command: str | None) -> bool:
    """Start SQF at login via a per-user LaunchAgent (no admin). Takes effect at the next login. Either way an entry left
    by an older version under its old label is removed, so an existing install moves to the current label."""
    try:
        if command:
            data = {"Label": AGENT_LABEL, "ProgramArguments": shlex.split(command), "RunAtLoad": True,
                    "ProcessType": "Interactive"}               # built first: a bad command must not leave a broken file
            LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
            tmp = LAUNCH_AGENT.with_name(LAUNCH_AGENT.name + ".tmp")
            with open(tmp, "wb") as f:
                plistlib.dump(data, f)
            os.replace(tmp, LAUNCH_AGENT)
        elif LAUNCH_AGENT.exists():
            LAUNCH_AGENT.unlink()
        _remove_legacy_agents()
        return True
    except (OSError, ValueError) as e:
        log.warning("autostart change failed: %s", e)
        return False


class _Ev:
    __slots__ = ("name", "event_type")

    def __init__(self, name: str, event_type: str):
        self.name, self.event_type = name, event_type


def _key_name(key) -> str:
    """pynput key -> the names HotkeyEngine uses ('ctrl', 'alt' = Option, 'windows' = Command, 'shift', 'esc', 'a' ...)."""
    name = getattr(key, "name", None)
    if name:                                               # Key.ctrl_l, Key.cmd_r, Key.alt_gr, Key.esc ...
        base = name.rsplit("_", 1)[0] if name.endswith(("_l", "_r")) else name
        return {"cmd": "windows", "alt_gr": "alt"}.get(base, base)
    ch = getattr(key, "char", None)
    return ch.lower() if ch else ""


def _warm_pyobjc() -> None:
    """pynput's listener thread calls HIServices.AXIsProcessTrusted(); pyobjc resolves such names lazily and NOT thread-safely,
    so two listeners starting together (the dictate and the mode hotkey) can make one die with KeyError('AXIsProcessTrusted'),
    which leaves that hotkey silently dead. Resolving the name here, on the calling thread, avoids the race."""
    try:
        import HIServices
        HIServices.AXIsProcessTrusted
    except Exception:  # noqa: BLE001
        pass


def hook_keys(callback):
    """Global key hook through pynput (needs Input Monitoring). Returns an unhook()."""
    from pynput import keyboard as kb
    _warm_pyobjc()

    def on(kind):
        def handler(key):
            try:
                name = _key_name(key)
                if name:
                    callback(_Ev(name, kind))
            except Exception:  # noqa: BLE001
                log.exception("key handler failed")
        return handler

    listener = kb.Listener(on_press=on("down"), on_release=on("up"))
    listener.start()
    return listener.stop


def message_box(text: str, title: str = "SQF") -> None:
    safe = text.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.run(["osascript", "-e", f'display dialog "{safe}" with title "{title}" buttons {{"OK"}} default button 1'],
                       timeout=60, check=False)
    except Exception:  # noqa: BLE001
        print(text)


def open_path(path) -> None:
    try:
        subprocess.run(["open", str(path)], check=False)
    except OSError:
        pass


def permission_report() -> list[str]:
    out = []
    try:
        import Quartz
        out.append("Accessibility (typing): " + ("granted" if _trusted() else "NOT granted: System Settings > Privacy & Security > Accessibility"))
        listen = getattr(Quartz, "CGPreflightListenEventAccess", None)
        if listen:
            out.append("Input Monitoring (hotkey): " + ("granted" if listen() else "NOT granted: System Settings > Privacy & Security > Input Monitoring"))
    except Exception as e:  # noqa: BLE001
        out.append(f"permissions: could not check ({type(e).__name__})")
    return out
