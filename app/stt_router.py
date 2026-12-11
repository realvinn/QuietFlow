"""Robust speech-to-text routing — the piece that makes a dictation never silently lost.

v1 dropped the audio whenever Groq returned an error and no local fallback was
configured. v2 routes STT through here:

  * try the preferred engine for the current mode (cloud online, local offline);
  * retry transient cloud failures (network blip, 429, 5xx) a couple of times with
    a short backoff;
  * fall back to the OTHER engine when allowed
      - online → local: on by default when a local engine is installed
        (cfg "stt_auto_fallback", honoring legacy "stt_local_fallback");
      - offline → cloud: OFF by default for privacy
        (cfg "offline_cloud_fallback"), and only if a Groq key exists;
  * if everything fails, return text=None with a clear error so the caller can
    SAVE THE AUDIO for later instead of throwing it away.

Pure orchestration: the actual transcribe calls are injectable so this is fully
unit-tested without network, models, or a microphone.
"""
from __future__ import annotations

import time
from collections import namedtuple

from app import config as cfgmod  # noqa: F401  (kept for callers/tests that patch keys)
from app import local_stt, pipeline

# text: transcript or None on total failure
# engine: "cloud" | "custom" | "local:<eng>" | None
# error: human message when text is None
# transient: was the final failure a transient/retryable one
# attempts: list of (engine, ok, detail) for logging/tests
STTResult = namedtuple("STTResult", "text engine error transient attempts")

_TRANSIENT_MARKERS = (
    "could not reach", "timed out", "timeout", "temporarily", "connection",
    "rate limit", " 429", " 500", " 502", " 503", " 504", "429:", "500:",
)


def is_transient(msg: str) -> bool:
    """Heuristic: is this STT error worth retrying / falling back for?"""
    m = (msg or "").lower()
    return any(t in m for t in _TRANSIENT_MARKERS)


# ---- default engine adapters (overridable for tests) -----------------------
def _default_cloud(wav, cfg, api_keys, terms):
    return pipeline.transcribe(
        wav, api_key=api_keys.get("groq", ""),
        model=cfg.get("stt_model", "whisper-large-v3-turbo"),
        language=cfg.get("language", "auto"), dictionary_terms=terms)


def _default_local(wav, cfg, engine):
    return local_stt.transcribe(
        wav, str(cfg.get("local_stt_model", "base")),
        cfg.get("language", "auto"), engine=engine,
        onnx_model=str(cfg.get("local_stt_onnx_model", "")))


def _default_custom(wav, cfg):
    return pipeline.transcribe_custom(wav, str(cfg.get("stt_custom_url", "")))


def resolve_stt_mode(cfg) -> str:
    """Preferred STT backend: cloud | offline | custom.

    offline_mode remains the privacy master switch and forces on-device STT
    (custom remote is a network call, so it yields to offline_mode).
    """
    if cfg.get("offline_mode"):
        return "offline"
    mode = str(cfg.get("stt_mode") or "cloud").strip().lower()
    if mode in ("custom", "offline", "cloud"):
        return mode
    return "cloud"


def _cloud_fallback_allowed(cfg) -> bool:
    return (bool(cfg.get("stt_auto_fallback", True))
            or bool(cfg.get("stt_local_fallback", False)))


def transcribe(wav, cfg, api_keys, dictionary_terms=None, *,
               cloud=_default_cloud, local=_default_local, custom=_default_custom,
               local_available=None, sleep=time.sleep) -> STTResult:
    """Route STT for one clip. Never raises; returns an STTResult."""
    local_available = local_available or local_stt.resolve_engine
    terms = dictionary_terms or []
    retries = max(0, int(cfg.get("stt_cloud_retries", 1)))
    attempts: list[tuple] = []

    mode = resolve_stt_mode(cfg)
    try:
        local_engine = local_available(cfg.get("local_stt_engine", "auto"))
    except Exception:
        # resolving the engine must never throw out of here — that would bypass the
        # save-audio path and silently lose the dictation. Treat as "no local engine".
        local_engine = None

    if mode == "custom":
        order = ["custom"]
        # Same flags as online: prefer local as the next hop when auto-fallback is on.
        if local_engine and _cloud_fallback_allowed(cfg):
            order.append("local")
        # Opt-in privacy escape hatch (same key as offline→cloud).
        if cfg.get("offline_cloud_fallback") and api_keys.get("groq"):
            order.append("cloud")
    elif mode == "offline":
        order = ["local"]
        if cfg.get("offline_cloud_fallback") and api_keys.get("groq"):
            order.append("cloud")
    else:
        order = ["cloud"]
        if local_engine and _cloud_fallback_allowed(cfg):
            order.append("local")

    last_err, last_transient = None, False
    for engine in order:
        if engine == "cloud":
            text, err = _try_cloud(wav, cfg, api_keys, terms, cloud, retries, sleep, attempts)
            if text is not None:
                return STTResult(text, "cloud", None, False, attempts)
            last_err, last_transient = err, is_transient(err or "")
        elif engine == "custom":
            text, err = _try_custom(wav, cfg, custom, retries, sleep, attempts)
            if text is not None:
                return STTResult(text, "custom", None, False, attempts)
            last_err, last_transient = err, is_transient(err or "")
        else:  # local
            if not local_engine:
                attempts.append(("local", False, "no local engine installed"))
                last_err = last_err or "no local STT engine installed"
                continue
            try:
                text = local(wav, cfg, local_engine)
                attempts.append((f"local:{local_engine}", True, ""))
                return STTResult(text, f"local:{local_engine}", None, False, attempts)
            except Exception as e:  # noqa: BLE001 - local engine can raise anything
                attempts.append((f"local:{local_engine}", False, str(e)[:120]))
                last_err = f"Local STT failed: {type(e).__name__}: {e}"
                last_transient = False

    return STTResult(None, None, last_err or "transcription failed", last_transient, attempts)


def _try_custom(wav, cfg, custom, retries, sleep, attempts):
    """Custom remote STT with transient-aware retry. Returns (text|None, error|None).

    Empty-string transcripts are success (valid no-speech), so we key off exceptions
    rather than truthiness of `text`.
    """
    last = None
    for attempt in range(retries + 1):
        try:
            text = custom(wav, cfg)
            attempts.append(("custom", True, "" if attempt == 0 else f"after {attempt} retr(y/ies)"))
            return text, None
        except pipeline.TranscriptionError as e:
            last = str(e)
            transient = is_transient(last)
            attempts.append(("custom", False, last[:120]))
            if attempt < retries and transient:
                sleep(min(0.4 * (2 ** attempt), 2.0))
                continue
            return None, last
        except Exception as e:  # noqa: BLE001 - defensive: treat as non-transient
            last = f"{type(e).__name__}: {e}"
            attempts.append(("custom", False, last[:120]))
            return None, last
    return None, last


def _try_cloud(wav, cfg, api_keys, terms, cloud, retries, sleep, attempts):
    """Cloud STT with transient-aware retry. Returns (text|None, error|None)."""
    last = None
    for attempt in range(retries + 1):
        try:
            text = cloud(wav, cfg, api_keys, terms)
            attempts.append(("cloud", True, "" if attempt == 0 else f"after {attempt} retr(y/ies)"))
            return text, None
        except pipeline.TranscriptionError as e:
            last = str(e)
            transient = is_transient(last)
            attempts.append(("cloud", False, last[:120]))
            if attempt < retries and transient:
                sleep(min(0.4 * (2 ** attempt), 2.0))
                continue
            return None, last
        except Exception as e:  # noqa: BLE001 - defensive: treat as non-transient
            last = f"{type(e).__name__}: {e}"
            attempts.append(("cloud", False, last[:120]))
            return None, last
    return None, last
