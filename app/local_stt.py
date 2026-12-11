"""Offline / local speech-to-text with two interchangeable engines.

Both are opt-in (kept OUT of requirements.txt to keep the default install light):

  - faster-whisper -> pip install faster-whisper      (CTranslate2, great int8 on CPU)
  - onnx           -> pip install "onnx-asr[hub]"      (ONNX via the onnxruntime this
                                                        app already bundles for the VAD)

Used two ways:
  - as a fallback when Groq is unreachable  (config: stt_local_fallback)
  - as the primary engine in Offline mode    (config: offline_mode)

Pick the engine with `local_stt_engine` ("auto" | "faster-whisper" | "onnx").
Models download on first use and then cache locally, so later runs are offline.
"""
import importlib.util
import io
import subprocess
import sys
import wave

# Point the Hugging Face cache at ./models BEFORE any engine import, so offline
# Whisper models download next to the app instead of a hidden ~/.cache folder.
from app import paths as _paths  # noqa: F401  (import side effect: sets HF_HOME)

# Our size dial -> an onnx-asr Whisper model id (Hugging Face optimum exports).
_ONNX_WHISPER = {
    "tiny": "onnx-community/whisper-tiny",
    "base": "onnx-community/whisper-base",
    "small": "onnx-community/whisper-small",
    "medium": "onnx-community/whisper-medium",
}

# Lazy model caches, keyed so switching size/engine reloads correctly.
_FW_MODEL = None
_FW_KEY = None
_WCPP_MODEL = None      # optional whisper.cpp (pywhispercpp) backend
_WCPP_KEY = None
_ONNX_MODELS = {}       # name -> plain model
_ONNX_VAD_MODELS = {}   # name -> model.with_vad(...) (or None if VAD unavailable)


def _have(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def resolve_engine(pref: str = "auto"):
    """The engine that will actually run, or None if nothing usable is installed.

    pref: "auto" (prefer faster-whisper, then onnx), "faster-whisper", or "onnx".
    """
    pref = (pref or "auto").lower().replace("_", "-")
    norm = pref.replace("-", "").replace(".", "")
    fw, ox, wc = _have("faster_whisper"), _have("onnx_asr"), _have("pywhispercpp")
    if norm == "whispercpp":            # opt-in faster native CPU backend
        return "whispercpp" if wc else None
    if pref == "faster-whisper":
        return "faster-whisper" if fw else None
    if pref == "onnx":
        return "onnx" if ox else None
    # "auto": unchanged historical order so existing installs behave identically;
    # whisper.cpp is only used as a last resort (explicit selection is preferred).
    if fw:
        return "faster-whisper"
    if ox:
        return "onnx"
    if wc:
        return "whispercpp"
    return None


def available(engine: str = "auto") -> bool:
    return resolve_engine(engine) is not None


def _wav_to_float(wav_bytes: bytes):
    import numpy as np
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype("float32") / 32768.0


# ---------------- faster-whisper ----------------
def _fw_transcribe(wav_bytes, model_size, language):
    global _FW_MODEL, _FW_KEY
    from faster_whisper import WhisperModel
    if _FW_MODEL is None or _FW_KEY != model_size:
        # int8 on CPU is fast + small; device="auto" uses CUDA when present.
        _FW_MODEL = WhisperModel(model_size, device="auto", compute_type="int8")
        _FW_KEY = model_size
    audio = _wav_to_float(wav_bytes)
    lang = None if language in ("auto", "", None) else language
    segments, _ = _FW_MODEL.transcribe(audio, language=lang, beam_size=1)
    return " ".join(seg.text for seg in segments).strip()


# ---------------- whisper.cpp (pywhispercpp, optional) ----------------
def _whispercpp_transcribe(wav_bytes, model_size, language):
    """Optional pip-only whisper.cpp backend (great int8/quantized CPU latency).
    Enabled only when the user installs pywhispercpp AND selects engine 'whispercpp'."""
    global _WCPP_MODEL, _WCPP_KEY
    from pywhispercpp.model import Model
    if _WCPP_MODEL is None or _WCPP_KEY != model_size:
        _WCPP_MODEL = Model(model_size)   # ggml model auto-downloads to its cache
        _WCPP_KEY = model_size
    audio = _wav_to_float(wav_bytes)
    params = {} if language in ("auto", "", None) else {"language": language}
    segs = _WCPP_MODEL.transcribe(audio, **params)
    return " ".join(getattr(s, "text", str(s)) for s in segs).strip()


# ---------------- onnx (onnx-asr) ----------------
def _onnx_model_id(model_size, onnx_model):
    if onnx_model:
        return onnx_model
    return _ONNX_WHISPER.get(model_size, _ONNX_WHISPER["base"])


def _onnx_load(name):
    import onnx_asr
    if name not in _ONNX_MODELS:
        _ONNX_MODELS[name] = onnx_asr.load_model(name)
        try:  # VAD lets us handle clips longer than the ~30s model cap
            vad = onnx_asr.load_vad("silero")
            _ONNX_VAD_MODELS[name] = _ONNX_MODELS[name].with_vad(vad)
        except Exception:
            _ONNX_VAD_MODELS[name] = None
    return _ONNX_MODELS[name], _ONNX_VAD_MODELS.get(name)


def _onnx_transcribe(wav_bytes, model_size, language, onnx_model):
    name = _onnx_model_id(model_size, onnx_model)
    audio = _wav_to_float(wav_bytes)
    model, model_vad = _onnx_load(name)
    # Most ASR models cap at ~30s; segment longer clips through VAD.
    if len(audio) > 28 * 16000 and model_vad is not None:
        segs = model_vad.recognize(audio, sample_rate=16000)
        return " ".join(getattr(s, "text", str(s)) for s in segs).strip()
    out = model.recognize(audio, sample_rate=16000)
    if isinstance(out, str):
        return out.strip()
    try:  # batch / iterable result
        return " ".join(getattr(o, "text", str(o)) for o in out).strip()
    except TypeError:
        return str(out).strip()


# ---------------- public ----------------
def transcribe(wav_bytes: bytes, model_size: str = "base", language: str = "auto",
               engine: str = "auto", onnx_model: str = "") -> str:
    """Transcribe 16-kHz mono int16 WAV bytes locally. Returns text.

    Raises RuntimeError if no local engine is installed.
    """
    eng = resolve_engine(engine)
    if eng == "faster-whisper":
        return _fw_transcribe(wav_bytes, model_size, language)
    if eng == "onnx":
        return _onnx_transcribe(wav_bytes, model_size, language, onnx_model)
    if eng == "whispercpp":
        return _whispercpp_transcribe(wav_bytes, model_size, language)
    raise RuntimeError("No local STT engine installed (faster-whisper, onnx-asr, or pywhispercpp).")


def _silent_wav(seconds: float = 0.2, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


def preload(cfg: dict) -> bool:
    """Load (downloading once if needed) the offline model NOW, so the first real
    dictation after switching to offline isn't a cold download/load stall. Returns
    True if a model is ready. Raises on genuine failure so the caller can report it."""
    engine = resolve_engine(cfg.get("local_stt_engine", "auto"))
    if not engine:
        return False
    transcribe(_silent_wav(), str(cfg.get("local_stt_model", "base")),
               cfg.get("language", "auto"), engine=engine,
               onnx_model=str(cfg.get("local_stt_onnx_model", "")))
    return True


def install(engine: str = "faster-whisper"):
    """Best-effort pip install of an engine into the running interpreter.

    Returns (ok, message). Works when running from source (a real venv); a frozen
    .exe has no pip, so we return the manual command instead.
    """
    eng = (engine or "auto").lower().replace("_", "-").replace(".", "")
    spec = {"onnx": "onnx-asr[hub]", "whispercpp": "pywhispercpp"}.get(eng, "faster-whisper")
    if getattr(sys, "frozen", False):
        return (False, "A built .exe can't self-install. From the project folder run:  "
                       f'.venv\\Scripts\\pip install "{spec}"')
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", spec])
        import importlib
        importlib.invalidate_caches()  # so resolve_engine() sees it this session — no restart
        return (True, f"Installed {spec} — ready to use.")
    except Exception as e:
        return (False, f'Install failed ({e}). Try manually: pip install "{spec}"')
