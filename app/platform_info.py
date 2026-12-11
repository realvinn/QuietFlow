"""Tiny OS-detection helpers shared by the launcher and per-OS backends.

QuietFlow runs on Windows today; macOS/Linux backends are a planned follow-up.
This module is the single place that answers "what OS is this" so that logic
(autostart, install, window detection) can branch cleanly later.
"""
import sys

# Official Windows installer used when offering a full Python install.
WIN_PY_VERSION = "3.12.7"
WIN_PY_INSTALLER = f"https://www.python.org/ftp/python/{WIN_PY_VERSION}/python-{WIN_PY_VERSION}-amd64.exe"


def os_name() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def is_windows() -> bool:
    return os_name() == "windows"


def is_macos() -> bool:
    return os_name() == "macos"


def is_linux() -> bool:
    return os_name() == "linux"


def python_install_hint() -> str:
    """Human guidance for installing Python, per OS."""
    return {
        "windows": "Download Python from python.org (tick 'Add to PATH').",
        "macos": "Install with Homebrew: brew install python  (or python.org).",
        "linux": "Install via your package manager, e.g. sudo apt install python3 python3-venv.",
    }.get(os_name(), "Install Python 3.10+ from python.org.")
