"""Config + env loading for QuietFlow."""
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = APP_DIR / "data"
CONFIG_PATH = APP_DIR / "config.json"
EXAMPLE_CONFIG_PATH = APP_DIR / "config.example.json"
ENV_PATH = APP_DIR / ".env"

DEFAULTS = {
    "hotkey": ["ctrl", "windows"],
    "hotkey_mode": "hold",            # "hold" or "toggle"
    "language": "auto",               # "auto" or ISO code like "en"
    "stt_model": "whisper-large-v3-turbo",
    "llm_provider": "ollama",         # "ollama" | "groq" | "openrouter"
    "llm_model": "auto",              # "auto" = sensible default per provider
    "ollama_url": "http://localhost:11434",
    "format_with_llm": True,
    "insert_mode": "auto",            # "auto" (type in terminals, paste elsewhere) | "paste" | "type"
    "restore_clipboard": True,
    "double_tap_seconds": 0.4,        # tap-tap = locked hands-free recording (0 disables)
    "tap_max_seconds": 0.35,          # presses shorter than this count as taps
    "max_recording_seconds": 300,
    "min_recording_seconds": 0.3,
    "sample_rate": 16000,
    "vad_enabled": True,              # skip silent/non-speech clips (kills Whisper hallucinations)
    "vad_threshold": 0.5,             # 0-1; higher = stricter about what counts as speech
    "vad_min_speech_ms": 250,         # need this much speech for a clip to be transcribed
    "llm_timeout_seconds": 30,
    "overlay_position": "bottom-center",
    "show_timings": True,
    "ollama_keep_alive": "30m",
    # ---- updates ----
    "auto_update": True,              # poll origin/main and self-update + restart
    "update_check_minutes": 60,       # how often to check (0 disables the loop)
    "update_branch": "main",          # branch the updater follows
    # ---- cleanup strength dial ----
    "cleanup_strength": "standard",   # verbatim | light | standard | concise | polished
    # ---- email mode ----
    "email_mode_enabled": True,       # allow the "email" keyword / auto email formatting
    "email_auto": True,               # auto-format as email when a mail app is focused
    "terminal_raw": True,             # in terminals, transcribe raw (no LLM formatting)
    "user_name": "",                  # signs dictated emails (optional)
    # ---- ask / answer feature ----
    # "windows" means the OS key: the Win key here, ⌘ Cmd on a Mac (aliased in hotkeys.py).
    # Asks continue one conversation; hold Shift with the Ask hotkey (Alt+Shift+Win)
    # to start a fresh one. Answers appear in their own box (see answer_display).
    "ask_hotkey": ["alt", "windows"],          # hold to ask a question (Alt+Win / Option+Cmd)
    "ask_screen_hotkey": ["shift", "windows"], # hold to ask about your screen (needs vision)
    "answer_display": "box",          # "box" = answer pops up in its own panel | "insert" = type at cursor
    "answer_box_position": "bottom-center",   # same vocabulary as overlay_position
    "answer_model": "auto",           # "auto" = a strong default per provider
    # ---- vision (screenshots) ----
    "vision_enabled": False,          # turn on when your chosen model can read images
    "vision_model": "auto",           # "auto" = a vision model per provider / installed Ollama tag
    "vision_all_screens": False,      # privacy: capture only the active monitor (not every display)
    "screen_highlights": True,        # screen answers may draw highlight boxes over the screen (Windows)
    # ---- snippets / extras ----
    "snippets_enabled": True,         # expand spoken triggers into canned text
    "sound_cues": False,              # soft start/stop beeps
    "typing_wpm": 40,                 # used to estimate "time saved" in usage stats
    # ---- STT reliability / auto-fallback (v2) ----
    "stt_auto_fallback": True,        # online: if Groq fails and a local engine is installed, use it
    "offline_cloud_fallback": False,  # offline: if local STT fails, fall back to Groq (privacy: off)
    "stt_cloud_retries": 1,           # transient Groq errors (timeout/429/5xx) retried this many times
    "save_failed_audio": True,        # when STT fully fails, keep the clip in data/pending for retry
    "max_history_entries": 5000,      # cap history.jsonl; older lines roll to history.archive.jsonl (0 = unlimited)
    "max_pending_clips": 50,          # cap failed-STT clips kept in data/pending for retry
    # ---- offline STT fallback (opt-in; needs: pip install faster-whisper) ----
    "stt_local_fallback": False,      # legacy alias of stt_auto_fallback (still honored)
    "local_stt_model": "base",        # tiny|base|small|medium (bigger = slower, better)
    # ---- fully offline / local STT engine ----
    "offline_mode": False,            # run local-only: local Whisper STT + Ollama LLM, never call the cloud
    # STT backend preference (router). "cloud"=Groq, "offline"=on-device Whisper,
    # "custom"=POST raw WAV to stt_custom_url. offline_mode still forces local for privacy.
    "stt_mode": "cloud",              # "cloud" | "offline" | "custom"
    "stt_custom_url": "",             # full URL of YOUR server, e.g. http://your-server:8000/transcribe
    "local_stt_engine": "auto",       # "auto" | "faster-whisper" | "onnx" (onnxruntime, reuses the VAD runtime)
    "local_stt_onnx_model": "",       # blank = pick a Whisper model by size; or an onnx-asr id (e.g. nemo-parakeet-tdt-0.6b-v3)
    "setup_complete": False,          # first-run wizard finished (so it doesn't reappear after a skip)
    "silence_rms": 110,               # below this RMS a clip counts as silence (wrong mic)
    "input_device": None,             # microphone device index (None = system default)
    # ---- UI shell ----
    # "auto" = use the native Tauri pill when desktop/ has been built, else Tk.
    # "tk" pins the classic Tkinter overlay; "native" asks for the shell and warns
    # (but still falls back) when it is not built.
    "ui_shell": "auto",
    # ---- cross-machine key sync (app/secrets.py) ----
    "secrets_sync": True,             # on a machine with no key, pull one from your private gist
    "secrets_gist_id": "",            # cached gist id; blank = discover it by description
}


def ensure_config() -> bool:
    """Create config.json from config.example.json on first run.

    Returns True when a new config.json was written. Never raises: if the copy
    fails the app still runs on DEFAULTS, and one clear line says what to do.
    """
    if CONFIG_PATH.exists():
        return False
    try:
        if EXAMPLE_CONFIG_PATH.exists():
            data = json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        else:
            data = dict(DEFAULTS)
        if save_config(data):
            print(f"[config] created {CONFIG_PATH.name} with default settings "
                  f"- edit it (or use Settings in the tray menu) to customise.",
                  file=sys.stderr)
            return True
    except Exception as e:
        print(f"[config] no config.json and could not create one ({e}); using defaults. "
              f"Copy config.example.json to config.json to customise.", file=sys.stderr)
    return False


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
    except Exception as e:
        print(f"[config] could not read config.json ({e}); using defaults", file=sys.stderr)
    # Back-compat: old configs used "ollama_model"
    old = cfg.get("ollama_model")
    if cfg.get("llm_model", "auto") in ("auto", "") and old not in (None, "auto", ""):
        cfg["llm_model"] = old
    return cfg


def save_config(cfg: dict) -> bool:
    """Persist config.json atomically.

    Writes a sibling temp file and renames it over the target, because
    `open(path, "w")` truncates FIRST. A crash, a full disk, or two writers
    racing between truncate and write left a zero-byte config.json -- and since
    load_config() silently falls back to DEFAULTS on a parse error, every setting
    the user had ever chosen would vanish and then be re-persisted as defaults on
    the next save. os.replace is atomic on both Windows and POSIX.
    """
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)
        return True
    except Exception as e:
        print(f"[config] could not save config.json ({e})", file=sys.stderr)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def load_env(override: bool = False) -> None:
    """Load .env into os.environ.

    `override` defaults to False so an ambient GROQ_API_KEY (CI, a parent shell)
    still wins, which is standard dotenv behaviour. Pass override=True after the
    user has just typed a NEW key: without it python-dotenv keeps the value
    already in os.environ, so rotating a key in Settings appeared to save but had
    no effect until the app was restarted.
    """
    load_dotenv(ENV_PATH, override=override)


def groq_api_key() -> str:
    return (os.environ.get("GROQ_API_KEY") or "").strip()


def openrouter_api_key() -> str:
    return (os.environ.get("OPENROUTER_API_KEY") or "").strip()


def api_keys() -> dict:
    return {"groq": groq_api_key(), "openrouter": openrouter_api_key()}


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(exist_ok=True)
    return DATA_DIR
