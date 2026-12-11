"""Microphone capture to in-memory WAV."""
import io
import threading
import time
import wave

import numpy as np
import sounddevice as sd


class Recorder:
    def __init__(self, sample_rate: int = 16000, max_seconds: int = 300, input_device=None):
        self.sample_rate = sample_rate
        self.max_seconds = max_seconds
        self.input_device = input_device
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self._started_at = 0.0
        self.recording = False

    def _callback(self, indata, frames, time_info, status):
        with self._lock:
            if self.recording:
                self._frames.append(indata.copy())

    def start(self) -> bool:
        if self.recording:
            return False
        with self._lock:
            self._frames = []
        try:
            self._stream = sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                device=self.input_device,
                latency="low",  # tighter buffers -> less clipped at start/stop
                callback=self._callback,
            )
            self._stream.start()
        except Exception as e:
            print(f"[audio] could not open microphone: {e}")
            self._stream = None
            return False
        self._started_at = time.time()
        self.recording = True
        return True

    def duration(self) -> float:
        return time.time() - self._started_at if self.recording else 0.0

    def stop(self) -> bytes | None:
        """Stop and return WAV bytes, or None if nothing usable was captured."""
        if not self.recording:
            return None
        # Stop the stream BEFORE we stop accepting frames: PortAudio flushes its
        # final captured buffer to the callback during stop(), and while recording
        # is still True that callback keeps it — so the last word/syllable isn't
        # dropped. Only then do we flip the flag and close.
        try:
            if self._stream is not None:
                self._stream.stop()
        except Exception:
            pass
        self.recording = False
        try:
            if self._stream is not None:
                self._stream.close()
        except Exception:
            pass
        self._stream = None

        with self._lock:
            frames = self._frames
            self._frames = []
        if not frames:
            return None

        audio = np.concatenate(frames, axis=0)
        # Safety cap
        max_samples = self.max_seconds * self.sample_rate
        if len(audio) > max_samples:
            audio = audio[-max_samples:]

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # int16
            wf.setframerate(self.sample_rate)
            wf.writeframes(audio.tobytes())
        return buf.getvalue()

    def cancel(self) -> None:
        if not self.recording:
            return
        self.recording = False
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        with self._lock:
            self._frames = []
