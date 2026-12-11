"""Runtime context helpers shared by the updater, autostart, and main loop.

QuietFlow runs in one of two ways:

  * From source  — `pythonw main.py`, usually inside `.venv` (dev / run.bat).
  * Under the launcher — `QuietFlow.exe` (a frozen bootstrapper) finds/repairs
    Python and then runs this same `main.py` from the working copy.

Either way the *app code* executes from the on-disk checkout, so `__file__`
resolution gives us the real repo root. The launcher advertises itself through
the QUIETFLOW_LAUNCHER / QUIETFLOW_EXE environment variables so the updater can
restart cleanly instead of self-respawning.
"""
import os
import sys
from pathlib import Path

# Exit code main.py returns to ask the launcher to pull + relaunch.
RESTART_EXIT_CODE = 42

# Repo root = the folder that holds main.py and the app/ package.
APP_ROOT = Path(__file__).resolve().parent.parent


def under_launcher() -> bool:
    """True when QuietFlow.exe started us and is watching for the restart code."""
    return os.environ.get("QUIETFLOW_LAUNCHER") == "1"


def launcher_exe() -> Path | None:
    """Path to QuietFlow.exe, if we were started by it or one sits in the root."""
    env = os.environ.get("QUIETFLOW_EXE")
    if env and Path(env).exists():
        return Path(env)
    candidate = APP_ROOT / "QuietFlow.exe"
    return candidate if candidate.exists() else None


def pythonw() -> str:
    """The windowed interpreter to relaunch the app from source with.

    sys.executable already points at the venv's pythonw.exe when QuietFlow is
    running, so we just prefer the pythonw sibling if we somehow got python.exe.
    """
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        w = exe.with_name("pythonw.exe")
        if w.exists():
            return str(w)
    return sys.executable


def relaunch_command() -> list[str]:
    """Argv that starts a fresh QuietFlow, used for source-mode self-restart."""
    exe = launcher_exe()
    if exe is not None:
        return [str(exe)]
    return [pythonw(), str(APP_ROOT / "main.py")]
