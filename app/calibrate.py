"""Microphone calibration math.

Pure + stdlib (uses `audioop` when present, with a struct fallback for
Python 3.13+ where audioop was removed), so it unit-tests without numpy.
Works on 16-bit mono PCM — the format the recorder produces.
"""
import math
import struct

try:
    import audioop  # removed in CPython 3.13
    _HAVE_AUDIOOP = True
except Exception:  # pragma: no cover
    _HAVE_AUDIOOP = False

_INT16_MAX = 32767


def _samples(pcm: bytes):
    n = len(pcm) // 2
    if n == 0:
        return []
    return struct.unpack("<%dh" % n, pcm[:n * 2])


def rms(pcm: bytes) -> float:
    """Root-mean-square amplitude of 16-bit mono PCM (0..~32767)."""
    if not pcm:
        return 0.0
    if _HAVE_AUDIOOP:
        return float(audioop.rms(pcm, 2))
    s = _samples(pcm)
    if not s:
        return 0.0
    return math.sqrt(sum(v * v for v in s) / len(s))


def peak(pcm: bytes) -> int:
    """Max absolute sample (0..32767)."""
    if not pcm:
        return 0
    if _HAVE_AUDIOOP:
        return int(audioop.max(pcm, 2))
    s = _samples(pcm)
    return max((abs(v) for v in s), default=0)


def wav_body(wav_bytes: bytes) -> bytes:
    """Strip a 44-byte WAV header if present, else return as-is."""
    if wav_bytes[:4] == b"RIFF" and len(wav_bytes) > 44:
        return wav_bytes[44:]
    return wav_bytes


def level_0_100(rms_value: float) -> int:
    """Map RMS to a 0..100 meter on a dB-ish curve (so quiet speech is visible)."""
    if rms_value <= 1:
        return 0
    db = 20 * math.log10(rms_value / _INT16_MAX)   # -90..0
    pct = (db + 60) / 60 * 100                      # -60 dB -> 0, 0 dB -> 100
    return max(0, min(100, int(round(pct))))


def recommend_threshold(noise_rms: float) -> float:
    """Pick a Silero VAD probability threshold from the room's noise floor.
    Quiet room -> sensitive (low); noisy room -> stricter (high)."""
    if noise_rms < 60:
        t = 0.40
    elif noise_rms < 150:
        t = 0.50
    elif noise_rms < 350:
        t = 0.60
    elif noise_rms < 700:
        t = 0.68
    else:
        t = 0.75
    return round(t, 2)


def assess(noise_rms: float, speech_rms: float, speech_peak: int) -> dict:
    """Turn measured numbers into a recommendation + plain-English verdict."""
    clipping = speech_peak >= int(_INT16_MAX * 0.98)
    too_quiet = speech_rms < max(120, noise_rms * 2.0)
    snr_ok = speech_rms > noise_rms * 3.0
    threshold = recommend_threshold(noise_rms)

    if clipping:
        verdict = "Too loud — your mic is clipping. Lower the input gain or move back."
    elif too_quiet:
        verdict = "Too quiet — move closer or raise the input gain."
    elif not snr_ok:
        verdict = "Noisy room — set the threshold higher and use push-to-talk close to the mic."
    else:
        verdict = "Sounds great — speech is well above the background."

    # Energy floor for the "is this clip silent?" gate: comfortably above the room
    # noise but well below speech, so a naturally quiet mic doesn't get real speech
    # dropped (the fixed default of 110 is too high for such setups). Only offered
    # when SNR is clear enough to trust the numbers; otherwise keep the user's value.
    if snr_ok and speech_rms > 0:
        silence_rms = int(round(min(max(noise_rms * 1.5, 30.0), speech_rms * 0.5)))
    else:
        silence_rms = None

    return {
        "threshold": threshold,
        "silence_rms": silence_rms,
        "noise_level": level_0_100(noise_rms),
        "speech_level": level_0_100(speech_rms),
        "clipping": clipping,
        "too_quiet": too_quiet,
        "snr_ok": snr_ok,
        "verdict": verdict,
    }
