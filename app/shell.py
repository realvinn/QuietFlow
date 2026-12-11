"""Native (Tauri) status pill — a drop-in replacement for the Tk overlay.

`NativeOverlay` implements exactly the surface `main.py` already calls on
`ui.Overlay` (`show_listening`, `show_transcribing`, `show_formatting`,
`show_processing`, `flash`, `hide`), so switching the UI is a one-line choice in
`main.py` rather than a rewrite of every call site. That is the whole migration
strategy: move one visible surface at a time, keep the engine untouched, and be
able to fall back instantly.

The Rust shell (`desktop/`) is a child process. We write one JSON object per line
to its stdin; it renders. If the binary is missing, unbuilt, or dies, every method
here becomes a no-op and `available()` reports False, so the caller falls back to
the Tk overlay and the app keeps working. Nothing about dictation depends on this.

Build the shell with:  cd desktop && npm install && npm run build
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

from .runtime import APP_ROOT

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# Where a built shell might live, best first. The release bundle wins over a dev
# build so a packaged install never accidentally runs a stale debug binary.
_CANDIDATES = (
    "desktop/src-tauri/target/release/QuietFlow.exe",
    "desktop/src-tauri/target/debug/QuietFlow.exe",
    "desktop/src-tauri/target/release/quietflow-desktop.exe",
    "desktop/src-tauri/target/debug/quietflow-desktop.exe",
    "desktop/src-tauri/target/release/QuietFlow",
    "desktop/src-tauri/target/debug/QuietFlow",
)


def find_shell(root: Path | None = None) -> Path | None:
    """Path to a built native shell, or None."""
    base = root or APP_ROOT
    for rel in _CANDIDATES:
        p = base / rel
        if p.exists() and p.is_file():
            return p
    return None


class NativeOverlay:
    """Talks to the Tauri shell. Mirrors ui.Overlay's public surface."""

    def __init__(self, exe: Path | None = None, position: str = "bottom-center"):
        self.position = position
        self.exe = exe or find_shell()
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._dead = False

    # ---------------------------------------------------------------- lifecycle
    def available(self) -> bool:
        return self.exe is not None and not self._dead

    def start(self) -> bool:
        """Spawn the shell. False means "fall back to Tk"."""
        if not self.available():
            return False
        try:
            self.proc = subprocess.Popen(
                [str(self.exe)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(self.exe.parent),
                creationflags=_NO_WINDOW,
            )
        except Exception as e:
            print(f"[shell] could not start the native shell ({e}); using Tk", file=sys.stderr)
            self._dead = True
            return False
        return True

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()      # EOF: the shell exits on its own
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # ------------------------------------------------------------------ sending
    def _send(self, **payload) -> None:
        """One JSON line to the shell. Never raises, never blocks the caller long.

        A broken pipe means the shell died; we mark ourselves dead rather than
        raising into the dictation path, which must not care about the UI.
        """
        payload.setdefault("position", self.position)
        with self._lock:
            proc = self.proc
            if proc is None or proc.stdin is None or self._dead:
                return
            try:
                proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
                proc.stdin.flush()
            except Exception:
                self._dead = True

    # ------------------------------------- the ui.Overlay surface, exactly ----
    def show_listening(self, locked: bool = False) -> None:
        self._send(state="recording",
                   label="Listening (locked)" if locked else "Listening")

    def show_transcribing(self) -> None:
        self._send(state="processing", label="Transcribing")

    def show_formatting(self) -> None:
        self._send(state="processing", label="Formatting")

    def show_processing(self) -> None:
        self._send(state="processing", label="Working")

    def flash(self, message: str, ok: bool = True, ms: int = 1100) -> None:
        self._send(state="done" if ok else "error", label=str(message)[:80],
                   ok=bool(ok), ms=int(ms))

    def hide(self) -> None:
        self._send(state="hidden")

    # ---------------------------------------------------- extras the Tk one lacks
    def level(self, value: float) -> None:
        """Live mic level, 0..1. Tk had no equivalent; the native meter uses it."""
        self._send(state="recording", level=float(value), levelOnly=True)


def make_overlay(root, cfg: dict):
    """Return the overlay the config asks for, falling back to Tk.

    `ui_shell`:  "auto" (native when built, else Tk) | "tk" | "native"
    """
    from .ui import Overlay

    position = cfg.get("overlay_position", "bottom-center")
    choice = str(cfg.get("ui_shell", "auto")).lower()
    if choice == "tk":
        return Overlay(root, position)

    native = NativeOverlay(position=position)
    if native.available() and native.start():
        print(f"[shell] native overlay: {native.exe}")
        return native
    if choice == "native":
        print("[shell] native shell requested but not built "
              "(cd desktop && npm install && npm run build); using Tk", file=sys.stderr)
    return Overlay(root, position)
