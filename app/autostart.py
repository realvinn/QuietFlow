"""Start QuietFlow with Windows via the per-user Run key.

We use HKCU\\...\\Run rather than a Startup-folder shortcut: it needs no
pywin32, no .lnk authoring, survives the folder being moved (we rewrite the
value on every launch), and is trivially toggled from the tray. Pointed at
QuietFlow.exe when the launcher is present, otherwise at `pythonw main.py`.
"""
import subprocess
import sys

from .runtime import APP_ROOT, launcher_exe, pythonw

_APP_NAME = "QuietFlow"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _supported() -> bool:
    return sys.platform == "win32"


def _command() -> str:
    """Quoted command Windows runs at login."""
    exe = launcher_exe()
    if exe is not None:
        return f'"{exe}"'
    return f'"{pythonw()}" "{APP_ROOT / "main.py"}"'


def _open_key(write: bool):
    import winreg
    access = winreg.KEY_WRITE if write else winreg.KEY_READ
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, access)


def is_enabled() -> bool:
    if not _supported():
        return False
    import winreg
    try:
        with _open_key(write=False) as k:
            winreg.QueryValueEx(k, _APP_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def enable() -> bool:
    if not _supported():
        return False
    import winreg
    try:
        with _open_key(write=True) as k:
            winreg.SetValueEx(k, _APP_NAME, 0, winreg.REG_SZ, _command())
        return True
    except OSError as e:
        print(f"[autostart] could not enable: {e}")
        return False


def disable() -> bool:
    if not _supported():
        return False
    import winreg
    try:
        with _open_key(write=True) as k:
            winreg.DeleteValue(k, _APP_NAME)
        return True
    except FileNotFoundError:
        return True  # already gone
    except OSError as e:
        print(f"[autostart] could not disable: {e}")
        return False


def toggle() -> bool:
    """Flip the state. Returns the new state (True = will start with Windows)."""
    if is_enabled():
        disable()
        return False
    enable()
    return True


def sync_path_if_enabled() -> None:
    """Rewrite the stored command on launch so a moved folder keeps working."""
    if is_enabled():
        enable()


def reveal_in_explorer() -> None:
    """Open the Startup management UI so the user can see/confirm the entry."""
    if not _supported():
        return
    try:
        subprocess.Popen(["explorer.exe", "shell:startup"])
    except Exception:
        pass
