"""Single source of truth for on-disk locations + the model cache.

Co-locating the Hugging Face model cache next to the app (instead of the hidden
~/.cache/huggingface) means offline Whisper models live in ./models, the
installer can pre-place them, and the first dictation never stalls on a surprise
download to an unknown folder. Importing this module sets HF_HOME/HF_HUB_CACHE
once, before faster-whisper / onnx-asr are imported, unless the user already set
their own. Pure stdlib; safe to import anywhere.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = APP_DIR / "data"
MODELS_DIR = APP_DIR / "models"          # offline STT model cache (HF_HOME)
PENDING_DIR = DATA_DIR / "pending"        # audio saved when STT fully fails


def ensure_dirs() -> None:
    for d in (DATA_DIR, MODELS_DIR, PENDING_DIR):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


def configure_model_cache() -> Path:
    """Point the HF cache at ./models unless the user already chose one.

    Returns the directory in effect. Idempotent and never raises.
    """
    try:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        return MODELS_DIR
    if not os.environ.get("HF_HOME") and not os.environ.get("HF_HUB_CACHE"):
        os.environ["HF_HOME"] = str(MODELS_DIR)
    return Path(os.environ.get("HF_HOME", str(MODELS_DIR)))


# Apply on import so every later `import faster_whisper / onnx_asr` sees it.
configure_model_cache()
