"""QuietFlow installer brain — shared by setup.sh (mac/Linux) and setup.bat
(Windows). The shell/batch wrappers only bootstrap Python + the venv and install
requirements; everything that benefits from real logic lives here so it is
identical across OSes and unit-testable.

Subcommands (via `python -m app.install <cmd>`):
  detect      print host survey + recommendation (no changes)
  configure   interactive, minimal setup: online vs offline, engine/model, keys
  selfcheck   prove the configured mode can actually run; exit non-zero if not

Design rules: verify a mode can run BEFORE downloading anything; install missing
prerequisites or print exact instructions; be idempotent and re-runnable; never
delete the user's data or keys. Pure-ish — the network/file effects are isolated
in small functions so the decision logic can be tested.
"""
from __future__ import annotations

import os
import shutil
import sys

from app import config as cfgmod
from app import hardware, local_stt, paths, platform_info

ENGINES = ("faster-whisper", "onnx", "whispercpp")


# --------------------------- tiny IO helpers --------------------------------
def _ask(prompt: str, default: str = "") -> str:
    try:
        return input(prompt).strip() or default
    except (EOFError, KeyboardInterrupt):
        print()
        return default


def _ask_yn(prompt: str, default: bool) -> bool:
    d = "Y/n" if default else "y/N"
    a = _ask(f"{prompt} [{d}] ", "y" if default else "n").lower()
    return a in ("y", "yes") if a else default


def _say(msg: str = "") -> None:
    print(msg, flush=True)


# --------------------------- host detection ---------------------------------
def disk_free_gb(path=None) -> float | None:
    try:
        total, used, free = shutil.disk_usage(str(path or paths.APP_DIR))
        return round(free / 1e9, 1)
    except Exception:
        return None


def check_ollama(url: str) -> tuple[bool, list[str]]:
    """(reachable, model tags). Never raises."""
    try:
        import requests
        r = requests.get(f"{url.rstrip('/')}/api/tags", timeout=4)
        return True, [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:
        return False, []


def check_groq(api_key: str, timeout: float = 5.0) -> tuple[bool, str]:
    """Best-effort reachability + key check for the Groq cloud API. Never raises.

    Mirrors check_ollama(): a short-timeout, soft probe. verify_online() still
    gates purely on key *presence* so its signature/behaviour (and the tests
    that call it directly with a plain dict) are unaffected — this is used to
    add an extra, non-fatal line to the self-check output instead.
    """
    if not api_key:
        return False, "no key to test"
    try:
        import requests
        r = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
        if r.status_code == 200:
            return True, "Groq API reachable — key looks valid"
        if r.status_code in (401, 403):
            return False, (f"Groq responded HTTP {r.status_code} — key was rejected; "
                           "get a fresh one at https://console.groq.com/keys")
        return False, f"Groq responded HTTP {r.status_code}"
    except Exception as e:
        return False, f"Groq unreachable ({e.__class__.__name__}) — check your internet connection"


def detect(cfg: dict | None = None) -> dict:
    """One snapshot the installer + self-check both read. Never raises."""
    cfg = cfg or {}
    cfgmod.load_env()  # make a key in .env visible to the online/offline readiness check
    survey = hardware.survey()
    rec = hardware.recommend(survey)
    ollama_url = str(cfg.get("ollama_url", "http://localhost:11434"))
    ollama_up, ollama_models = check_ollama(ollama_url)
    return {
        "os": platform_info.os_name(),
        "python_version": "%d.%d.%d" % sys.version_info[:3],
        "python_ok": sys.version_info[:2] >= (3, 10),
        "survey": survey,
        "recommend": rec,
        "disk_free_gb": disk_free_gb(),
        "ollama_up": ollama_up,
        "ollama_models": ollama_models,
        "has_groq_key": bool(cfgmod.groq_api_key()),
        "installed_engine": local_stt.resolve_engine("auto"),
    }


# --------------------------- capability gates -------------------------------
def verify_online(info: dict) -> tuple[bool, str]:
    """Can the cloud mode run? The hard gate is a Groq key; network is a warning."""
    if not info.get("has_groq_key"):
        return False, ("No GROQ_API_KEY found. Get a free key at "
                       "https://console.groq.com/keys and add it to .env "
                       "(or paste it when prompted).")
    return True, "Groq key present — cloud STT ready."


def verify_offline(info: dict, min_ram_gb: float = 3.0,
                   min_disk_gb: float = 2.0) -> tuple[bool, str]:
    """Can on-device mode run on this box, before we download anything?"""
    ram = info["survey"].get("ram_gb")
    disk = info.get("disk_free_gb")
    if ram is not None and ram < min_ram_gb:
        return False, (f"Only {ram:g} GB RAM detected; on-device Whisper needs "
                       f"~{min_ram_gb:g} GB+. Use online mode instead.")
    if disk is not None and disk < min_disk_gb:
        return False, (f"Only {disk:g} GB free disk; the engine + model need "
                       f"~{min_disk_gb:g} GB. Free some space and re-run.")
    rec = info["recommend"]
    return True, (f"{rec['summary']}")


# --------------------------- configure flow ---------------------------------
def configure(noninteractive: bool = False) -> int:
    paths.ensure_dirs()
    cfgmod.ensure_config()
    cfg = cfgmod.load_config()
    info = detect(cfg)

    _say("\n=== QuietFlow setup ===")
    _say(f"Host: {info['os']} · Python {info['python_version']}"
         f"{'' if info['python_ok'] else '  (NEED 3.10+!)'}")
    if not info["python_ok"]:
        _say("Python 3.10+ is required. " + platform_info.python_install_hint())
        return 2
    _say(info["recommend"]["summary"])
    _say()

    # --- pick mode (the one essential question) ---
    has_key = info["has_groq_key"]
    default_offline = not has_key  # if no cloud key, offline is the natural default
    if noninteractive:
        offline = default_offline
    else:
        _say("How should QuietFlow transcribe your voice?")
        _say("  1) Online  — Groq Whisper (fast, needs a free API key + internet)")
        _say("  2) Offline — on-device Whisper (private, no internet, heavier)")
        pick = _ask(f"Choose 1 or 2 [{'2' if default_offline else '1'}]: ",
                    "2" if default_offline else "1")
        offline = pick.strip() == "2"

    if offline:
        rc = _configure_offline(cfg, info, noninteractive)
    else:
        rc = _configure_online(cfg, info, noninteractive)

    # Language — 'auto' detects per clip, but pinning one (e.g. 'en') is more
    # accurate on short dictations. Ask; keep whatever's set in non-interactive runs.
    if not noninteractive:
        cur = str(cfg.get("language", "auto"))
        lang = _ask(f"Spoken language — 'auto' or a code like en, es, fr [{cur}]: ", cur).lower()
        cfg["language"] = lang or "auto"

    cfg["setup_complete"] = True
    cfgmod.save_config(cfg)
    _say("\nSaved config.json. Run the self-check with:  python -m app.install selfcheck")
    return rc


def _configure_online(cfg: dict, info: dict, noninteractive: bool) -> int:
    ok, msg = verify_online(info)
    _say("\n[online] " + msg)
    if not ok and not noninteractive:
        key = _ask("Paste your Groq API key (or Enter to skip): ")
        if key:
            _write_env_key("GROQ_API_KEY", key)
            os.environ["GROQ_API_KEY"] = key
            cfgmod.load_env()
            info["has_groq_key"] = True
            ok = True
    cfg["offline_mode"] = False
    # Pick the formatting provider. Default to groq when a key is present so the
    # user isn't silently left on the ollama default with nothing pulled (the v1 trap).
    provider = "groq" if cfgmod.groq_api_key() else cfg.get("llm_provider", "ollama")
    if not noninteractive:
        choice = _ask(f"Formatting model provider — groq / ollama / openrouter "
                      f"[{provider}]: ", provider).lower()
        if choice in ("groq", "ollama", "openrouter"):
            provider = choice
    cfg["llm_provider"] = provider
    if provider == "ollama" and not info["ollama_up"]:
        _say("  Note: Ollama isn't running — formatting will fall back to a light "
             "cleanup until you start it (https://ollama.com).")
    return 0 if ok else 1


def _configure_offline(cfg: dict, info: dict, noninteractive: bool) -> int:
    ok, msg = verify_offline(info)
    _say("\n[offline] " + msg)
    if not ok:
        _say("  Cannot run offline mode on this machine. Re-run and choose Online.")
        return 1

    rec = info["recommend"]
    engine = rec["engine"]
    size = rec["recommended_size"]
    if not noninteractive:
        e = _ask(f"Engine — faster-whisper / onnx [{engine}]: ", engine).lower()
        if e in ("faster-whisper", "onnx", "whispercpp"):
            engine = e
        s = _ask(f"Model size {rec['sizes']} [{size}]: ", size).lower()
        if s in ("tiny", "base", "small", "medium"):
            size = s

    cfg["offline_mode"] = True
    cfg["local_stt_engine"] = engine
    cfg["local_stt_model"] = size
    cfg["llm_provider"] = "ollama"

    if local_stt.resolve_engine(engine):
        _say(f"  Engine '{engine}' already installed.")
    else:
        _say(f"\nInstalling {engine} into the environment (one-time)...")
        try:
            done, m = local_stt.install(engine)
        except Exception as e:  # pragma: no cover - defensive
            done, m = False, str(e)
        _say("  " + str(m))
        if not done:
            _say("  Engine not installed yet — you can retry from Settings ▸ Install engine.")

    # Local LLM (Ollama) — detect, don't assume.
    if info["ollama_up"]:
        tags = ", ".join(info["ollama_models"]) or "(no models pulled yet)"
        _say(f"  Ollama is running. Installed models: {tags}")
        if not info["ollama_models"]:
            _say("  Pull a small formatting model, e.g.:  ollama pull gemma3:4b")
    else:
        _say("  Local formatting needs Ollama (optional):")
        _say("    1) Install:  https://ollama.com")
        _say("    2) Pull:     ollama pull gemma3:4b")
    _say("  The Whisper model downloads on first dictation into ./models, then runs offline.")
    return 0


def _write_env_key(name: str, value: str) -> None:
    """Add/replace a KEY=value line in .env. Never raises.

    Delegates to secrets.write_local_keys, which is now the single .env writer.
    This used to be one of FOUR near-identical implementations, and like the
    others it read the file as strict UTF-8: one non-UTF-8 byte made the read
    raise, the except swallowed it, and the user was told to set the key by hand
    while the file was left untouched. It also never restricted permissions on
    the secrets file it created -- and this is the installer, so it is usually
    the code that creates that file in the first place.
    """
    try:
        from . import secrets as _secrets
        if not _secrets.write_local_keys({name: value}):
            _say(f"  Could not write .env; set {name} manually.")
    except Exception as e:
        _say(f"  Could not write .env ({e}); set {name} manually.")


# --------------------------- self-check -------------------------------------
# Modules whose import proves the GUI/audio/hotkey app can actually start. We
# import them for real so "Install OK" never overstates readiness (e.g. pip can
# install sounddevice, but it won't import without the PortAudio system lib).
_RUNTIME_IMPORTS = ("tkinter", "numpy", "requests", "dotenv", "onnxruntime",
                    "sounddevice", "pystray", "PIL", "pyperclip", "keyboard")

# System libraries pip cannot provide — shown when their Python module won't import.
_SYSDEP_HINT = {
    "tkinter": "system Tk — Linux: apt install python3-tk · macOS: brew install python-tk",
    "sounddevice": "PortAudio — Linux: apt install libportaudio2 · macOS: brew install portaudio",
}


def _runtime_import_report() -> tuple[bool, str]:
    """Import every module main.py needs; report which (if any) are missing."""
    missing = [m for m in _RUNTIME_IMPORTS if not _imports_ok((m,))[0]]
    if not missing:
        return True, "all GUI/audio/hotkey imports present"
    parts = [f"{m} [{_SYSDEP_HINT[m]}]" if m in _SYSDEP_HINT else m for m in missing]
    return False, "missing: " + ", ".join(parts)


def selfcheck(cfg: dict | None = None) -> int:
    """Prove the configured mode can run. Returns 0 on pass, 1 on hard failure."""
    paths.ensure_dirs()
    cfg = cfg or cfgmod.load_config()
    info = detect(cfg)
    checks: list[tuple[str, bool, str]] = []

    checks.append(("Python 3.10+", info["python_ok"], info["python_version"]))

    # Honest readiness: import the actual runtime stack, not just requests+numpy.
    run_ok, run_msg = _runtime_import_report()
    checks.append(("App runtime imports", run_ok, run_msg))

    vad_ok = (paths.APP_DIR / "app" / "silero_vad.onnx").exists()
    checks.append(("VAD model present", vad_ok, "app/silero_vad.onnx"))

    if cfg.get("offline_mode"):
        eng = local_stt.resolve_engine(cfg.get("local_stt_engine", "auto"))
        checks.append(("Local STT engine installed", bool(eng), str(eng)))
        checks.append(("Offline LLM (Ollama) reachable", info["ollama_up"],
                       "optional — light cleanup used if absent"))
    else:
        ok, msg = verify_online(info)
        checks.append(("Groq API key", ok, msg))
        if ok:
            # Soft probe only: a revoked key or an offline machine must not
            # turn "Install OK" into a hard failure, so this always folds in
            # the "optional" marker the hard_fail scan below looks for.
            reach_ok, reach_msg = check_groq(cfgmod.groq_api_key())
            detail = reach_msg if reach_ok else f"{reach_msg} — optional, will retry at runtime"
            checks.append(("Groq API reachable", reach_ok, detail))

    _say("\n=== QuietFlow self-check ===")
    hard_fail = False
    for name, ok, detail in checks:
        mark = "OK  " if ok else "FAIL"
        _say(f"  [{mark}] {name}: {detail}")
        # Ollama is explicitly optional; everything else marked failing is hard.
        if not ok and "optional" not in detail.lower():
            hard_fail = True
    if hard_fail:
        _say("  Tip: re-run the installer — on macOS/Linux it installs the Tk / "
             "PortAudio system libraries the imports above need.")
    _say("=== %s ===\n" % ("PASS" if not hard_fail else "ISSUES FOUND"))
    return 1 if hard_fail else 0


def _imports_ok(mods) -> tuple[bool, str]:
    missing = []
    for m in mods:
        try:
            __import__(m)
        except Exception:
            missing.append(m)
    return (not missing, "all present" if not missing else "missing: " + ", ".join(missing))


# --------------------------- entrypoint -------------------------------------
def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    noninteractive = "--yes" in argv or "-y" in argv
    cmd = next((a for a in argv if not a.startswith("-")), "detect")
    if cmd == "configure":
        return configure(noninteractive=noninteractive)
    if cmd == "selfcheck":
        return selfcheck()
    # default: detect
    info = detect()
    _say(f"OS: {info['os']} · Python {info['python_version']} "
         f"(ok={info['python_ok']})")
    _say(info["recommend"]["summary"])
    _say(f"Disk free: {info['disk_free_gb']} GB · Ollama up: {info['ollama_up']} "
         f"· Local engine: {info['installed_engine']} · Groq key: {info['has_groq_key']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
