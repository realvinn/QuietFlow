"""Audio capture: a thread-safe PCM log (16 kHz mono s16le), the microphone that fills it, and a file feeder for tests.

Everything the network layer needs lives in `AudioLog`: samples are indexed from the start of the dictation, so after a
dropped connection the session can re-send from any sample (the end of the last transcribed phrase) without a gap.
"""
from __future__ import annotations

import logging
import threading
import time

SR = 16000            # the only rate /stream accepts
FRAME = 1600          # samples per capture block = 100 ms
log = logging.getLogger("sqf.audio")


class MicError(Exception):
    """The microphone could not be opened; the message is safe to show the user."""


class AudioLog:
    """Append-only PCM log with a global sample index, a trim point and a size cap (default 10 min = 19 MB)."""

    def __init__(self, max_seconds: float = 600.0):
        self._buf = bytearray()
        self._base = 0                    # global sample index of _buf[0]
        self._cv = threading.Condition()
        self._max = int(max_seconds * SR)
        self.closed = False
        self.dropped = 0                  # samples discarded because the cap was reached

    @property
    def base(self) -> int:
        return self._base

    @property
    def total(self) -> int:
        with self._cv:
            return self._base + len(self._buf) // 2

    def append(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._cv:
            self._buf += pcm[: len(pcm) - (len(pcm) & 1)]
            over = len(self._buf) // 2 - self._max
            if over > 0:
                del self._buf[: over * 2]
                self._base += over
                self.dropped += over
            self._cv.notify_all()

    def read(self, start: int, max_samples: int) -> bytes:
        """Up to max_samples samples from global index `start` (clamped to what is still held)."""
        with self._cv:
            start = max(start, self._base)
            i = (start - self._base) * 2
            return bytes(self._buf[i: i + max_samples * 2])

    def trim(self, before: int) -> None:
        """Forget samples before this global index (they are safely transcribed)."""
        with self._cv:
            n = min(before - self._base, len(self._buf) // 2)
            if n > 0:
                del self._buf[: n * 2]
                self._base += n

    def close(self) -> None:
        with self._cv:
            self.closed = True
            self._cv.notify_all()

    def wait(self, timeout: float) -> None:
        """Sleep until more audio arrives, the log closes, or the timeout passes."""
        with self._cv:
            self._cv.wait(timeout)


def list_inputs() -> list[tuple[int, str, str]]:
    """[(index, name, host api)] for every input-capable device."""
    import sounddevice as sd
    apis = sd.query_hostapis()
    return [(i, d["name"], apis[d["hostapi"]]["name"]) for i, d in enumerate(sd.query_devices())
            if d.get("max_input_channels", 0) > 0]


def resolve_device(spec):
    """None -> the system default; int -> itself; str -> first input device whose name contains it (MME preferred)."""
    import sounddevice as sd
    if isinstance(spec, int) and not isinstance(spec, bool):
        return spec
    if spec not in (None, ""):
        needle = str(spec).lower()
        hits = [(i, api) for i, name, api in list_inputs() if needle in name.lower()]
        if not hits:
            raise MicError(f"no input device matches {spec!r}")
        return next((i for i, api in hits if api == "MME"), hits[0][0])
    try:
        idx = sd.default.device[0]
    except Exception:  # noqa: BLE001
        idx = -1
    if idx is None or idx < 0:
        raise MicError("no microphone is available (nothing is set as the default input; plug one in, or set "
                       "input_device in the config)")
    return idx


class Mic:
    """Opens the microphone and appends 100 ms blocks to an AudioLog."""

    def __init__(self, audio: AudioLog, device=None):
        self.audio = audio
        self.device = device
        self._stream = None
        self.last_frame_at = 0.0
        self.overflows = 0

    def start(self) -> None:
        import sounddevice as sd
        dev = resolve_device(self.device)
        try:
            self._stream = sd.RawInputStream(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME, device=dev,
                                             latency="low", callback=self._cb)
            self.last_frame_at = time.monotonic()
            self._stream.start()
        except Exception as e:  # noqa: BLE001
            self._stream = None
            raise MicError(f"could not open the microphone: {e}") from None

    def _cb(self, indata, frames, time_info, status) -> None:
        if status:
            self.overflows += 1
        self.last_frame_at = time.monotonic()
        self.audio.append(bytes(indata))

    def stalled(self, seconds: float = 3.0) -> bool:
        """True when the device has stopped delivering audio (unplugged, driver reset)."""
        return self._stream is not None and time.monotonic() - self.last_frame_at > seconds

    def stop(self) -> None:
        """Stop capture and close the log. PortAudio hands over its last buffer during stop(), so the end of the final
        word is kept."""
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self.audio.close()


def feed_pcm(audio: AudioLog, pcm: bytes, speed: float = 1.0, close: bool = True, stop: threading.Event | None = None,
             on_frame=None) -> None:
    """Append `pcm` to the log in 100 ms frames, paced at `speed` x real time (a stand-in for the microphone)."""
    t0 = time.monotonic()
    pos = 0
    step = FRAME * 2
    while pos < len(pcm):
        if stop is not None and stop.is_set():
            break
        audio.append(pcm[pos: pos + step])
        pos += step
        if on_frame:
            on_frame(pos // 2)
        delay = t0 + (pos // 2) / SR / speed - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    if close:
        audio.close()


class WavMic:
    """Test stand-in for Mic (set SQF_TEST_WAV=file.wav): plays a 16 kHz mono WAV into the log in real time, then silence
    until stopped, like a person who stops talking but keeps the key held. For end-to-end tests on a machine with no
    microphone; never used unless the environment variable is set."""

    def __init__(self, audio: AudioLog, path: str):
        import wave
        with wave.open(path) as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SR, 1, 2):
                raise MicError("test WAV must be 16 kHz mono 16-bit")
            self._pcm = w.readframes(w.getnframes())
        self.audio = audio
        self._stop = threading.Event()
        self._t = None
        self.last_frame_at = time.monotonic()

    def start(self) -> None:
        def run():
            feed_pcm(self.audio, self._pcm, 1.0, close=False, stop=self._stop, on_frame=lambda n: setattr(self, "last_frame_at", time.monotonic()))
            while not self._stop.is_set():                       # silence while the key is still held
                self.audio.append(bytes(FRAME * 2))
                self.last_frame_at = time.monotonic()
                self._stop.wait(0.1)
        self._t = threading.Thread(target=run, name="sqf-wavmic", daemon=True)
        self._t.start()

    def stalled(self, seconds: float = 3.0) -> bool:
        return False

    def stop(self) -> None:
        self._stop.set()
        if self._t is not None:
            self._t.join(2.0)
        self.audio.close()
