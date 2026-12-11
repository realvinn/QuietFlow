"""Tiny start/stop/done audio cues (Windows winsound, stdlib). Opt-in, no deps.
No-ops off-Windows or if anything goes wrong."""
import sys

_TONES = {"start": (880, 80), "stop": (620, 80), "done": (1040, 60), "error": (320, 160)}


def cue(kind: str, enabled: bool = True) -> None:
    if not enabled or sys.platform != "win32":
        return
    tone = _TONES.get(kind)
    if not tone:
        return
    try:
        import winsound
        winsound.Beep(tone[0], tone[1])
    except Exception:
        pass
