"""Guarantee only one QuietFlow runs at a time.

Two instances is not a harmless duplicate: both register the SAME global hotkey,
so Ctrl+Win starts two recordings, two clipboard writes race to paste into the
same cursor, and two tray icons appear with no way to tell which is which. It is
easy to end up here -- launch from run.bat, forget, then have the autostart entry
fire at the next login, or double-click QuietFlow.exe while a source copy runs.

Windows gets a named mutex, which is the OS's own answer to this and is released
automatically even if the process is killed. Everywhere else falls back to a PID
lockfile validated against the live process table, so a stale lock from a crash
never blocks startup forever.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

MUTEX_NAME = "Global\\QuietFlow-SingleInstance-v1"

_handle = None      # module-level: the mutex must outlive this function's frame
_lock_path: Path | None = None


def acquire(data_dir: Path | None = None, name: str | None = None) -> bool:
    """True if we are the only instance. False means another one already runs.

    Idempotent: calling this again from the process that already holds the guard
    returns True. CreateMutexW reports ERROR_ALREADY_EXISTS even when the caller
    is the existing owner, so without this a second call would report "another
    instance is running" and the app would refuse to start against itself.

    `name` overrides the mutex name so tests can take a private guard instead of
    colliding with a real running QuietFlow.

    Never raises: if the guard itself cannot work we return True, because failing
    open (a possible duplicate) is far better than failing closed (an app that
    refuses to start).
    """
    global _handle, _lock_path
    if sys.platform == "win32":
        if _handle and name is None:
            return True                      # we already own it
        return _acquire_mutex(name or MUTEX_NAME)
    if data_dir is None:
        return True
    return _acquire_lockfile(data_dir)


def _acquire_mutex(mutex_name: str) -> bool:
    global _handle
    try:
        import ctypes
        from ctypes import wintypes
        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [wintypes.LPCVOID, wintypes.BOOL,
                                          wintypes.LPCWSTR]
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        if not handle:
            return True                      # cannot tell -> allow startup
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)     # someone else owns it; don't leak
            return False
        _handle = handle
        return True
    except Exception:
        return True


def _acquire_lockfile(data_dir: Path) -> bool:
    global _lock_path
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "quietflow.lock"
        if path.exists():
            try:
                pid = int(path.read_text(encoding="utf-8").strip() or 0)
            except Exception:
                pid = 0
            if pid and pid != os.getpid() and _pid_alive(pid):
                return False
            # Stale lock from a crash or a reused PID: take it over.
        path.write_text(str(os.getpid()), encoding="utf-8")
        _lock_path = path
        return True
    except Exception:
        return True


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        try:
            os.kill(pid, 0)          # POSIX: signal 0 only checks existence
            return True
        except OSError:
            return False
        except Exception:
            return True              # unsure -> assume alive, do not double-start


def release() -> None:
    """Drop the guard. Optional on Windows (the OS reclaims the mutex on exit)."""
    global _handle, _lock_path
    if _handle:
        try:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(_handle)
        except Exception:
            pass
        _handle = None
    if _lock_path is not None:
        try:
            if _lock_path.exists() and _lock_path.read_text(
                    encoding="utf-8").strip() == str(os.getpid()):
                _lock_path.unlink()
        except Exception:
            pass
        _lock_path = None
