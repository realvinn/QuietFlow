"""Voice-activity gate.

Whisper (and large-v3-turbo especially) hallucinates phantom phrases when it's
fed silence or background noise — so pressing the hotkey and saying nothing can
still type "Thank you." This module runs Silero VAD locally (ONNX, via
onnxruntime) on the captured audio so silent/non-speech clips never reach Groq.

Design: the gate FAILS OPEN. If onnxruntime or the model is unavailable, or
anything goes wrong, has_speech() returns True and the audio passes through to
transcription exactly as before. The gate can only ever skip clips it is
confident contain no speech — it will never drop real dictation.
"""
import io
import threading
import wave
from pathlib import Path

import numpy as np

MODEL_PATH = Path(__file__).resolve().parent / "silero_vad.onnx"

# Silero's required window per sample rate (samples). It only supports 8k/16k;
# other rates are linearly resampled to 16k before analysis.
_WINDOW = {8000: 256, 16000: 512}
_STATE_SHAPE = (2, 1, 128)

# Sensible defaults; overridable from config.json.
DEFAULT_THRESHOLD = 0.5       # per-frame speech probability to count as speech
DEFAULT_MIN_SPEECH_MS = 250   # total speech needed to treat the clip as real

_session = None
_load_failed = False
_lock = threading.Lock()


def _get_session():
    """Lazily build (and cache) the onnxruntime session. Thread-safe.
    Returns None if the model/runtime can't be loaded (gate then fails open)."""
    global _session, _load_failed
    if _session is not None or _load_failed:
        return _session
    with _lock:
        if _session is None and not _load_failed:
            try:
                import onnxruntime as ort
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 1
                opts.inter_op_num_threads = 1
                opts.log_severity_level = 3  # quiet
                _session = ort.InferenceSession(
                    str(MODEL_PATH),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
            except Exception as e:  # missing onnxruntime, missing model, etc.
                _load_failed = True
                print(f"[vad] Silero unavailable ({e}); gate disabled — "
                      "audio will pass straight through to Groq")
    return _session


def _decode_wav(wav_bytes: bytes):
    """WAV bytes -> (float32 mono samples in [-1, 1], sample_rate)."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = wf.getframerate()
        channels = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, sr


def _resample_to_16k(samples: np.ndarray, sr: int):
    """Linear resample to 16k for unusual capture rates (fine for VAD)."""
    if sr in _WINDOW:
        return samples, sr
    n = int(round(len(samples) * 16000 / sr))
    if n <= 0:
        return samples, sr
    src = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
    dst = np.linspace(0.0, 1.0, num=n, endpoint=False)
    return np.interp(dst, src, samples).astype(np.float32), 16000


def has_speech(wav_bytes: bytes,
               threshold: float = DEFAULT_THRESHOLD,
               min_speech_ms: int = DEFAULT_MIN_SPEECH_MS) -> bool:
    """True if the clip holds at least `min_speech_ms` of speech.

    Fails OPEN (returns True) whenever the gate can't run confidently, so real
    dictation is never dropped. Short-circuits as soon as enough speech is seen,
    so the common case (you spoke) returns almost immediately.
    """
    if not wav_bytes:
        return False
    try:
        session = _get_session()
        if session is None:
            return True  # fail open

        samples, sr = _decode_wav(wav_bytes)
        samples, sr = _resample_to_16k(samples, sr)
        win = _WINDOW.get(sr)
        if win is None or len(samples) < win:
            return True  # can't analyse -> fail open

        frame_ms = 1000.0 * win / sr
        need = max(1, int(round(min_speech_ms / frame_ms)))

        state = np.zeros(_STATE_SHAPE, dtype=np.float32)
        sr_t = np.array(sr, dtype=np.int64)
        hits = 0
        for start in range(0, len(samples) - win + 1, win):
            chunk = samples[start:start + win].reshape(1, win).astype(np.float32)
            out, state = session.run(None, {"input": chunk, "state": state, "sr": sr_t})
            if float(out[0][0]) > threshold:
                hits += 1
                if hits >= need:
                    return True
        return False
    except Exception as e:
        print(f"[vad] gate error ({e}); letting audio through")
        return True  # fail open


def warmup() -> bool:
    """Load + initialise the model ahead of the first dictation.
    Safe to call from a daemon thread at startup. Returns True on success."""
    try:
        if _get_session() is None:
            return False
        has_speech(_silent_wav(0.05))  # one tiny pass to spin everything up
        return True
    except Exception:
        return False


def _silent_wav(seconds: float, sr: int = 16000) -> bytes:
    """Build an in-memory silent WAV (used by warmup/tests)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.zeros(int(seconds * sr), dtype=np.int16).tobytes())
    return buf.getvalue()
