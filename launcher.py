"""QuietFlow launcher — compiled to QuietFlow.exe (PyInstaller, one-file).

This is the piece that makes "it stopped working" stop happening. On every
start it:

  1. Pulls the latest source (best effort, fast-forward only).
  2. Finds a usable Python — the py launcher, PATH, or the usual install dirs —
     and rebuilds/repairs `.venv` if it's missing or broken (exactly the failure
     mode of a moved or upgraded interpreter). If no Python exists at all, it
     downloads the official embeddable Python as a private fallback.
  3. Runs `main.py` with that interpreter and waits.
  4. If the app asks to restart for an update (exit code 42), it pulls again and
     relaunches. Any other exit code ends the launcher.

Stdlib only — it must run before any dependency exists.
"""
import glob
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

RESTART_EXIT_CODE = 42
EMBED_VERSION = "3.12.7"
EMBED_URL = f"https://www.python.org/ftp/python/{EMBED_VERSION}/python-{EMBED_VERSION}-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
OFFICIAL_INSTALLER = f"https://www.python.org/ftp/python/{EMBED_VERSION}/python-{EMBED_VERSION}-amd64.exe"

# Packages whose import proves the environment is actually usable.
PROBE = "import sounddevice,onnxruntime,keyboard,pystray,requests,numpy,PIL,pyperclip,dotenv,psutil"

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW — keep child consoles from flashing


def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE = base_dir()
LOG = BASE / "launcher.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def msgbox(text: str, title: str = "QuietFlow") -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)  # MB_ICONERROR
    except Exception:
        log(f"[dialog] {title}: {text}")


def run(args, timeout=900, capture=True):
    """Run a child process quietly. Returns (returncode, output)."""
    try:
        p = subprocess.run(
            [str(a) for a in args],
            cwd=str(BASE),
            capture_output=capture,
            text=True,
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
        out = ((p.stdout or "") + (p.stderr or "")).strip() if capture else ""
        return p.returncode, out
    except FileNotFoundError:
        return 127, "not found"
    except Exception as e:
        return 1, str(e)


# ---------------------------------------------------------------- git -------
def _offline_requested() -> bool:
    """True when the user wants zero network calls at launch.

    Checked before any dependency is imported, so the frozen .exe honours
    offline mode too (the in-app updater can't — it runs later). Escape hatches,
    in order:
      1. env var QUIETFLOW_OFFLINE or QUIETFLOW_NO_PULL (any non-empty value)
      2. config.json with offline_mode on and offline_cloud_fallback off
    """
    if os.environ.get("QUIETFLOW_OFFLINE") or os.environ.get("QUIETFLOW_NO_PULL"):
        return True
    try:
        import json
        with open(BASE / "config.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return bool(cfg.get("offline_mode")) and not bool(cfg.get("offline_cloud_fallback"))
    except Exception:
        return False


def git_pull() -> None:
    if _offline_requested():
        log("[git] offline mode — skipping pull (no network)")
        return
    if not (BASE / ".git").exists() or shutil.which("git") is None:
        return
    code, out = run(["git", "-C", str(BASE), "pull", "--ff-only", "origin", "main"], timeout=120)
    log(f"[git] pull -> {code} {out.splitlines()[-1] if out else ''}")


# ------------------------------------------------------------ python find ---
def _python_ok(exe) -> bool:
    """True if exe is Python >= 3.10 and can build venvs."""
    code, _ = run([exe, "-c", "import sys,venv; assert sys.version_info[:2] >= (3, 10)"], timeout=30)
    return code == 0


def _resolve(exe_args) -> str | None:
    code, out = run([*exe_args, "-c", "import sys; print(sys.executable)"], timeout=30)
    if code == 0 and out.strip():
        return out.strip().splitlines()[-1]
    return None


def find_system_python() -> str | None:
    """Search the py launcher, PATH, env, then the common install locations."""
    seen = set()

    def consider(path):
        if not path:
            return None
        path = str(path)
        if path in seen:
            return None
        seen.add(path)
        if os.path.exists(path) and _python_ok(path):
            return path
        return None

    # 1) The Windows py launcher (handles multiple installs cleanly)
    for ver in ("-3.12", "-3.11", "-3.10", "-3"):
        resolved = _resolve(["py", ver])
        hit = consider(resolved)
        if hit:
            log(f"[python] found via 'py {ver}': {hit}")
            return hit

    # 2) PATH and the PYTHON env var
    for name in ("python", "python3"):
        w = shutil.which(name)
        hit = consider(w)
        if hit:
            log(f"[python] found on PATH: {hit}")
            return hit
    hit = consider(os.environ.get("PYTHON"))
    if hit:
        return hit

    # 3) Common install directories
    local = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    patterns = [
        os.path.join(local, "Programs", "Python", "Python3*", "python.exe"),
        r"C:\Python3*\python.exe",
        os.path.join(pf, "Python3*", "python.exe"),
        os.path.join(pfx86, "Python3*", "python.exe"),
    ]
    for pat in patterns:
        for cand in sorted(glob.glob(pat), reverse=True):  # newest-looking first
            hit = consider(cand)
            if hit:
                log(f"[python] found in install dir: {hit}")
                return hit
    return None


# ------------------------------------------------------------ venv repair ---
def venv_python(venv: Path) -> Path:
    return venv / "Scripts" / "python.exe"


def venv_pythonw(venv: Path) -> Path:
    w = venv / "Scripts" / "pythonw.exe"
    return w if w.exists() else venv_python(venv)


def venv_healthy(venv: Path) -> bool:
    vpy = venv_python(venv)
    if not vpy.exists():
        return False
    code, _ = run([vpy, "-c", PROBE], timeout=60)
    return code == 0


def build_venv(base_python: str, venv: Path) -> bool:
    if venv.exists():
        log("[venv] removing broken/stale .venv")
        shutil.rmtree(venv, ignore_errors=True)
    log(f"[venv] creating with {base_python}")
    if run([base_python, "-m", "venv", str(venv)], timeout=180)[0] != 0:
        return False
    vpy = venv_python(venv)
    run([vpy, "-m", "pip", "install", "--upgrade", "pip"], timeout=300)
    log("[venv] installing requirements (first run can take a few minutes)…")
    code, out = run([vpy, "-m", "pip", "install", "-r", str(BASE / "requirements.txt")], timeout=1800)
    if code != 0:
        log(f"[venv] pip install failed: {out[-400:]}")
        return False
    return venv_healthy(venv)


# ------------------------------------------------ embeddable python (last) ---
def ensure_embeddable(base: Path) -> Path | None:
    """No Python anywhere? Download a private embeddable interpreter."""
    target = base / ".python"
    pyw = target / "pythonw.exe"
    if pyw.exists():
        code, _ = run([target / "python.exe", "-c", PROBE], timeout=60)
        if code == 0:
            return pyw
    try:
        log("[embed] no system Python — downloading embeddable Python")
        target.mkdir(exist_ok=True)
        zip_path = target / "python-embed.zip"
        urllib.request.urlretrieve(EMBED_URL, zip_path)
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(target)
        zip_path.unlink(missing_ok=True)
        # Enable site-packages so pip-installed deps import.
        for pth in target.glob("python*._pth"):
            txt = pth.read_text()
            txt = txt.replace("#import site", "import site")
            if "Lib\\site-packages" not in txt:
                txt += "\nLib\\site-packages\n"
            pth.write_text(txt)
        get_pip = target / "get-pip.py"
        urllib.request.urlretrieve(GET_PIP_URL, get_pip)
        if run([target / "python.exe", str(get_pip)], timeout=300)[0] != 0:
            return None
        log("[embed] installing requirements…")
        if run([target / "python.exe", "-m", "pip", "install", "-r", str(base / "requirements.txt")], timeout=1800)[0] != 0:
            return None
        code, _ = run([target / "python.exe", "-c", PROBE], timeout=60)
        return pyw if (code == 0 and pyw.exists()) else (target / "python.exe")
    except Exception as e:
        log(f"[embed] failed: {e}")
        return None


def offer_full_install() -> bool:
    """Ask the user, then download + run the official Python installer (Windows)."""
    try:
        import ctypes
        # MB_YESNO | MB_ICONQUESTION = 0x24 ; IDYES = 6
        r = ctypes.windll.user32.MessageBoxW(
            0,
            "QuietFlow needs Python and couldn't set it up automatically.\n\n"
            "Download and install the official Python now? (about 30 MB)",
            "QuietFlow", 0x24)
        if r != 6:
            return False
    except Exception:
        return False
    try:
        log("[install] downloading official Python installer")
        dest = BASE / "python-installer.exe"
        urllib.request.urlretrieve(OFFICIAL_INSTALLER, dest)
        log("[install] running installer (per-user, add to PATH)")
        code, _ = run([str(dest), "/passive", "InstallAllUsers=0",
                       "PrependPath=1", "Include_test=0"], timeout=1800)
        try:
            dest.unlink()
        except Exception:
            pass
        return code in (0, 3010)  # 3010 = success, reboot pending
    except Exception as e:
        log(f"[install] failed: {e}")
        return False


def ensure_python() -> Path | None:
    venv = BASE / ".venv"
    if venv_healthy(venv):
        log("[python] .venv is healthy")
        return venv_pythonw(venv)

    log("[python] .venv missing or broken — repairing")
    base_python = find_system_python()
    if base_python and build_venv(base_python, venv):
        log("[python] .venv rebuilt OK")
        return venv_pythonw(venv)

    emb = ensure_embeddable(BASE)
    if emb:
        log("[python] using embeddable Python")
        return emb

    log("[python] silent setup failed — offering the official installer")
    if offer_full_install():
        base_python = find_system_python()
        if base_python and build_venv(base_python, venv):
            log("[python] installed official Python and built .venv")
            return venv_pythonw(venv)
    return None


# ------------------------------------------------------------------ main ----
def _materialize_env(env: dict) -> None:
    """If a .env was baked into the exe (`setup.bat build` --add-data), expose it:
    write it beside the app when missing, and inject its keys into the child
    process environment so the app runs with the embedded key, no setup."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    bundled = Path(meipass) / ".env"
    if not bundled.exists():
        return
    try:
        target = BASE / ".env"
        if not target.exists():
            shutil.copyfile(bundled, target)
            log("[env] wrote bundled .env beside the app")
        for line in bundled.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in env:  # a real environment value always wins
                env[k] = v
    except Exception as e:
        log(f"[env] could not apply bundled .env: {e}")


def main() -> int:
    log(f"=== QuietFlow launcher (base={BASE}) ===")
    git_pull()
    py = ensure_python()
    if py is None:
        msgbox(
            "QuietFlow couldn't find or set up Python.\n\n"
            "Install Python 3.10+ from https://python.org (tick \"Add to PATH\"), "
            "then start QuietFlow again.\n\n"
            f"Details: {LOG}"
        )
        return 1

    env = dict(os.environ)
    env["QUIETFLOW_LAUNCHER"] = "1"
    env["QUIETFLOW_EXE"] = sys.executable if getattr(sys, "frozen", False) else ""
    _materialize_env(env)

    while True:
        log(f"[run] {py} main.py")
        try:
            proc = subprocess.Popen([str(py), "main.py"], cwd=str(BASE), env=env)
        except Exception as e:
            msgbox(f"QuietFlow failed to start:\n{e}\n\nDetails: {LOG}")
            return 1
        code = proc.wait()
        log(f"[run] app exited with {code}")
        if code == RESTART_EXIT_CODE:
            log("[run] restart requested — pulling update")
            git_pull()
            continue
        return code


if __name__ == "__main__":
    sys.exit(main())
