"""QuietFlow — hold Ctrl+Win, speak, release. Text appears where your cursor is.

Hotkeys ("Win" is the OS key — ⌘ Cmd on a Mac):
  Dictation (Ctrl+Win)   - transcribe/clean (auto-email in mail apps, raw in terminals)
  Ask (Alt+Win)          - answer your spoken question in a pop-up box; asking again
                           continues the same conversation
  Ask+screen (Shift+Win) - answer about what's on screen (needs a vision model);
                           "where is …?" answers can highlight regions of the screen
  + Shift / + Alt        - hold the extra modifier (Alt+Shift+Win) to start a NEW chat

Groq Whisper for speech-to-text; cleanup/answers via Ollama, Groq, or OpenRouter.
"""
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

from app import (autostart, calibrate, context, intents, local_stt, runtime,
                 screen, secrets, shell, singleton, snippets, sound, stats,
                 stt_router, textbox, updater)
from app import config as cfgmod
from app.audio import Recorder
from app.hotkeys import HotkeyEngine
from app.insert import insert_text
from app.pipeline import (DEFAULT_LLM_MODELS, answer, apply_corrections,
                          detect_ollama_model, extract_highlights, process,
                          warm_ollama)
from app.store import Store
from app.tray import Tray
from app.vad import has_speech
from app.vad import warmup as vad_warmup
from app.version import __version__
from app.ui import (AnswerBox, CalibrationWindow, CorrectionsWindow,
                    DictionaryWindow, HighlightOverlay, HistoryWindow,
                    SettingsWindow, SetupWizard, ShortcutsWindow, SnippetsWindow,
                    StatsWindow)


def _enable_dpi_awareness() -> None:
    """Make the Tk UI crisp (not tiny) on Windows HiDPI displays. No-op elsewhere."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor v1
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class QuietFlow:
    def __init__(self):
        _enable_dpi_awareness()
        cfgmod.load_env()
        cfgmod.ensure_config()   # first run: config.json from config.example.json
        self.cfg = cfgmod.load_config()
        self.store = Store(cfgmod.ensure_data_dir(),
                           max_history=int(self.cfg.get("max_history_entries", 5000)),
                           max_pending=int(self.cfg.get("max_pending_clips", 50)))
        self.q: queue.Queue = queue.Queue()

        self.root = tk.Tk()
        self.root.withdraw()
        # Tk pill, or the native Tauri shell when it has been built. Both expose
        # the same surface, so nothing below here knows or cares which it got.
        self.overlay = shell.make_overlay(self.root, self.cfg)
        self.answer_box = AnswerBox(self.root, self.cfg, on_new_chat=self._new_ask_chat)
        self.highlighter = HighlightOverlay(self.root)
        self._ask_history: list[dict] = []  # this Ask conversation's prior turns
        self._ask_gen = 0  # bumped on every reset so in-flight answers can't resurrect a discarded chat

        self.recorder = Recorder(
            sample_rate=int(self.cfg.get("sample_rate", 16000)),
            max_seconds=int(self.cfg.get("max_recording_seconds", 300)),
            input_device=self.cfg.get("input_device"),
        )

        # --- hotkeys: dictation + ask + ask-with-screen. The exclude sets keep
        #     the three from triggering one another when modifiers overlap. ---
        dtap = float(self.cfg.get("double_tap_seconds", 0.4))
        tmax = float(self.cfg.get("tap_max_seconds", 0.35))
        # Shown when a hotkey is pressed while paused, so it doesn't look broken.
        paused_cb = lambda: self.q.put(("toast", ("Paused — resume from the tray icon", False)))
        self.engine = HotkeyEngine(
            combo=self.cfg.get("hotkey", ["ctrl", "windows"]),
            mode=self.cfg.get("hotkey_mode", "hold"),
            on_start=lambda: self.q.put(("hk_start", "dictate")),
            on_stop=lambda: self.q.put(("hk_stop", "dictate")),
            on_cancel=lambda: self.q.put(("hk_cancel", "dictate")),
            double_tap_seconds=dtap, tap_max_seconds=tmax,
            exclude=["alt", "shift"], on_paused=paused_cb,
        )
        self.engines = [self.engine]
        # Ask no longer excludes shift: holding Shift with the Ask combo is the
        # "new conversation" gesture (checked via held_keys at stop time, so it
        # works whatever order the keys go down in). Symmetrically, Alt held with
        # the Ask+screen combo starts a new chat too — either way, the extra
        # modifier (Alt+Shift+Win) means "start fresh".
        self.ask_engine = None
        self.ask_screen_engine = None
        ask = self.cfg.get("ask_hotkey")
        if ask:
            self.ask_engine = HotkeyEngine(
                combo=ask, mode="hold",
                on_start=lambda: self.q.put(("hk_start", "answer")),
                on_stop=lambda: self.q.put(("hk_stop", "answer")),
                on_cancel=lambda: self.q.put(("hk_cancel", "answer")),
                double_tap_seconds=0.0, exclude=["ctrl"], on_paused=paused_cb)
            self.engines.append(self.ask_engine)
        ask_screen = self.cfg.get("ask_screen_hotkey")
        if ask_screen:
            self.ask_screen_engine = HotkeyEngine(
                combo=ask_screen, mode="hold",
                on_start=lambda: self.q.put(("hk_start", "answer_screen")),
                on_stop=lambda: self.q.put(("hk_stop", "answer_screen")),
                on_cancel=lambda: self.q.put(("hk_cancel", "answer_screen")),
                double_tap_seconds=0.0, exclude=["ctrl", "alt"], on_paused=paused_cb)
            self.engines.append(self.ask_screen_engine)

        self.provider: str = str(self.cfg.get("llm_provider", "ollama")).lower()
        if self.cfg.get("offline_mode"):
            self.provider = "ollama"   # offline = local Whisper STT + local Ollama only
        self.model_tag: str | None = None
        self._model_checked_at = 0.0
        self._watchdog = None
        self._active_intent: str | None = None   # which hotkey is recording now
        self._pending_image: str | None = None    # screenshot for an ask+screen capture
        self._pending_rect: tuple | None = None   # screen rect of that capture (for highlights)
        self._last_used_at = time.time()  # gates the Ollama keep-warm loop on real use
        self._insert_lock = threading.Lock()  # serialize output if dictations overlap

        self.tray = Tray(self.q, str(cfgmod.CONFIG_PATH), self._status,
                         version_text=__version__,
                         autostart_getter=autostart.is_enabled,
                         strength_getter=lambda: str(self.cfg.get("cleanup_strength", "standard")),
                         vision_getter=lambda: bool(self.cfg.get("vision_enabled", False)),
                         offline_getter=lambda: bool(self.cfg.get("offline_mode", False)),
                         pending_getter=self.store.pending_count)
        self._windows = {}
        self._exit_code = 0

    # ---------- status / model ----------
    def _status(self):
        if self.model_tag:
            label = f"{self.provider}: {self.model_tag}"
        else:
            label = f"raw transcripts ({self.provider} unavailable)"
        return self.engine.paused, label

    def _refresh_model(self, blocking: bool = False):
        def work():
            configured = str(self.cfg.get("llm_model", "auto"))
            if self.provider == "ollama":
                tag = detect_ollama_model(self.cfg["ollama_url"], configured)
            else:
                if cfgmod.api_keys().get(self.provider, ""):
                    tag = configured if configured not in ("auto", "") \
                        else DEFAULT_LLM_MODELS.get(self.provider)
                else:
                    tag = None
                    print(f"[quietflow] llm_provider='{self.provider}' but its API key "
                          "is missing from .env — falling back to raw transcripts")
            self.model_tag = tag
            self._model_checked_at = time.time()
            if tag:
                print(f"[quietflow] formatting with {self.provider} model: {tag}")
                if self.provider == "ollama":
                    ka = str(self.cfg.get("ollama_keep_alive", "30m"))
                    t0 = time.time()
                    if warm_ollama(self.cfg["ollama_url"], tag, ka):
                        print(f"[quietflow] model warmed in {time.time() - t0:.1f}s "
                              f"(stays loaded: {ka})")
            elif self.provider == "ollama":
                print("[quietflow] Ollama not reachable or no gemma model pulled — "
                      "will insert lightly-cleaned raw transcripts")
        if blocking:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def _keep_alive_seconds(self) -> float:
        ka = str(self.cfg.get("ollama_keep_alive", "30m")).strip().lower()
        try:
            if ka.endswith("h"):
                return float(ka[:-1]) * 3600
            if ka.endswith("m"):
                return float(ka[:-1]) * 60
            if ka.endswith("s"):
                return float(ka[:-1])
            return float(ka)
        except Exception:
            return 1800.0

    def _keep_warm_loop(self):
        # Keep Ollama's model resident only while it's actually being used. Pinging
        # unconditionally kept a multi-GB model in RAM/VRAM for the whole session even
        # if the user never dictated again; instead we stop re-warming once we've been
        # idle past the keep-alive window and let Ollama unload it. Any dictation resets
        # the timer (see _on_start), so an active user still never pays a cold start.
        if self.provider != "ollama":
            return
        window = max(self._keep_alive_seconds(), 600.0)
        while True:
            time.sleep(600)
            if self.provider != "ollama":
                return
            if time.time() - self._last_used_at > window:
                continue  # idle past the keep-alive window — let the model unload
            tag = self.model_tag
            if tag:
                warm_ollama(self.cfg["ollama_url"], tag,
                            str(self.cfg.get("ollama_keep_alive", "30m")))

    # ---------- dictation flow ----------
    def _on_start(self, intent="dictate"):
        if self._active_intent is not None:
            return  # already recording something else
        img = None
        rect = None
        if intent == "answer_screen" and self.cfg.get("vision_enabled") and screen.available():
            # active monitor only by default — don't ship a second display's secrets
            img = screen.capture_base64(all_screens=bool(self.cfg.get("vision_all_screens", False)))
            # snapshot the captured rect NOW: a later capture would overwrite it
            rect = screen.last_capture_rect() if img else None
        if not self.recorder.start():
            self.overlay.flash("Microphone unavailable", ok=False, ms=1600)
            return
        self._active_intent = intent
        self._pending_image = img
        self._pending_rect = rect
        self._last_used_at = time.time()  # mark activity so keep-warm stays warm
        locked = self.engine.locked if intent == "dictate" else False
        self.overlay.show_listening(locked=locked)
        sound.cue("start", self.cfg.get("sound_cues", False))
        max_ms = int(self.cfg.get("max_recording_seconds", 300)) * 1000
        self._watchdog = self.root.after(max_ms, self._force_stop)

    def _cancel_watchdog(self):
        if self._watchdog:
            try:
                self.root.after_cancel(self._watchdog)
            except Exception:
                pass
            self._watchdog = None

    def _force_stop(self):
        if self._active_intent is not None:
            for e in self.engines:
                e.reset()
            self.q.put(("hk_stop", self._active_intent))

    def _on_stop(self, intent="dictate"):
        if self._active_intent is None or intent != self._active_intent:
            return
        self._cancel_watchdog()
        wav = self.recorder.stop()
        image = self._pending_image
        rect = getattr(self, "_pending_rect", None)
        ask_new = self._ask_new_requested(intent)
        self._active_intent = None
        self._pending_image = None
        self._pending_rect = None
        sr = int(self.cfg.get("sample_rate", 16000))
        min_bytes = int(float(self.cfg.get("min_recording_seconds", 0.3)) * sr * 2)
        if not wav or len(wav) < min_bytes + 44:
            self.overlay.hide()
            return
        self.overlay.show_transcribing()
        if self.model_tag is None and time.time() - self._model_checked_at > 60:
            self._refresh_model()
        threading.Thread(target=self._worker, args=(wav, intent, image, rect, ask_new),
                         daemon=True).start()

    def _ask_new_requested(self, intent: str) -> bool:
        """True when the extra modifier was held with an Ask combo (Alt+Shift+Win):
        the 'start a new conversation' gesture. Uses the engine's held_keys so it
        doesn't matter which order the keys went down or came up in."""
        if intent == "answer" and self.ask_engine is not None:
            combo = {str(k).lower() for k in (self.cfg.get("ask_hotkey") or [])}
            return "shift" in self.ask_engine.held_keys and "shift" not in combo
        if intent == "answer_screen" and self.ask_screen_engine is not None:
            combo = {str(k).lower() for k in (self.cfg.get("ask_screen_hotkey") or [])}
            return "alt" in self.ask_screen_engine.held_keys and "alt" not in combo
        return False

    def _on_cancel(self, intent="dictate"):
        if self._active_intent is not None and intent != self._active_intent:
            return
        self._cancel_watchdog()
        self.recorder.cancel()
        self._active_intent = None
        self._pending_image = None
        self._pending_rect = None
        self.overlay.hide()

    def _vision_ready(self) -> bool:
        return bool(self.cfg.get("vision_enabled")) and screen.available()

    def _worker(self, wav: bytes, intent: str, image_b64: str | None,
                image_rect: tuple | None = None, ask_new: bool = False):
        """Daemon thread. Always resolves the overlay via a queued flash."""
        sr = int(self.cfg.get("sample_rate", 16000))
        tm = {"audio_s": round(max(0, len(wav) - 44) / (sr * 2), 2),
              "model": f"{self.provider}:{self.model_tag or 'raw'}"}
        try:
            terms = self.store.bias_terms()
            corrections = self.store.corrections()

            if self.cfg.get("vad_enabled", True):
                t_vad = time.time()
                speech = has_speech(
                    wav,
                    threshold=float(self.cfg.get("vad_threshold", 0.5)),
                    min_speech_ms=int(self.cfg.get("vad_min_speech_ms", 250)),
                )
                tm["vad"] = round(time.time() - t_vad, 3)
                if not speech:
                    # Energy override: only drop clips that are genuinely near-silent.
                    # Quiet-but-real speech (low gain) still has clear RMS and must NOT
                    # be dropped - that's the usual cause of "Didn't catch" on a live mic.
                    level = calibrate.rms(calibrate.wav_body(wav))
                    tm["rms"] = round(level, 1)
                    floor = float(self.cfg.get("silence_rms", 110))
                    if level < floor:
                        print(f"[vad] silent clip (rms {level:.0f} < {floor:.0f}, "
                              f"{tm['audio_s']}s) - is the right mic selected?")
                        self.q.put(("flash_error", "No sound - pick your mic (tray > Calibrate mic)"))
                        return
                    print(f"[vad] gate said no but rms {level:.0f} >= {floor:.0f} - passing through")

            # Route STT with automatic cloud<->local fallback. Never loses the clip:
            # on total failure the audio is saved to data/pending for later retry.
            t_start = time.time()
            result = stt_router.transcribe(wav, self.cfg, cfgmod.api_keys(),
                                           dictionary_terms=terms)
            tm["stt"] = round(time.time() - t_start, 3)
            if result.engine:
                tm["stt_engine"] = result.engine
            if result.text is None:
                self._handle_stt_failure(wav, result)
                return
            raw = result.text
            if not raw.strip():
                level = calibrate.rms(calibrate.wav_body(wav))
                print(f"[stt] empty transcript (rms {level:.0f}, {tm['audio_s']}s)")
                if level < float(self.cfg.get("silence_rms", 110)):
                    self.q.put(("flash_error", "No sound - pick your mic (tray > Calibrate mic)"))
                else:
                    self.q.put(("flash_error", "Didn't catch that"))
                return

            text = self._route(raw, intent, image_b64, image_rect, ask_new,
                               terms, corrections, tm)
            if not text:
                self.q.put(("flash_error", "Didn't catch that"))
                return

            # Answers are the LLM speaking, not the user dictating — they get their
            # own box instead of being typed into whatever field has focus.
            if (str(tm.get("kind", "")).startswith("answer")
                    and str(self.cfg.get("answer_display", "box")).lower() != "insert"):
                self.q.put(("show_answer", (tm.get("question") or raw, text)))
                if tm.get("highlights") and tm.get("capture_rect"):
                    self.q.put(("show_highlights", (tm["highlights"], tm["capture_rect"])))
                tm["insert"] = 0.0
                tm["total"] = round(time.time() - t_start, 3)
                print(f"[perf] kind {tm.get('kind','?')} | audio {tm['audio_s']}s | "
                      f"stt {tm['stt']}s | llm {tm.get('llm', 0)}s | box | total {tm['total']}s")
                try:
                    self.store.add_history(raw, text, tm)
                except Exception as e:
                    print(f"[quietflow] could not save history ({e})")
                self.q.put(("flash_ok", (text, tm)))
                return

            # Understand the focused text box: never type into a password field,
            # and keep single-line fields on one line.
            box = textbox.inspect()
            if box.get("password"):
                self.q.put(("flash_error", "Won't type into a password field"))
                return
            if box.get("multiline") is False and "\n" in text:
                text = " ".join(text.split("\n")).strip()

            # Windows UIPI silently discards synthetic input aimed at a window
            # owned by a higher-integrity (elevated) process. Nothing raises, so
            # without this check the dictation just vanishes and the app looks
            # broken in that one program. The text is already on the clipboard by
            # then, so tell the user that and how to fix it properly.
            if context.foreground_blocks_input():
                app_name = (context.get_active_window().exe or "that app").replace(".exe", "")
                try:
                    import pyperclip
                    pyperclip.copy(text)
                except Exception:
                    pass
                self.store.add_history(raw, text, tm)
                self.q.put(("toast", (
                    f"{app_name} runs as admin — Windows blocks typing into it. "
                    f"Text copied to your clipboard. Fix: run QuietFlow as admin too.",
                    False)))
                return

            t_ins = time.time()
            with self._insert_lock:  # if a second dictation overlaps, don't interleave output
                insert_text(
                    text, mode=self.cfg.get("insert_mode", "auto"),
                    restore_clipboard=bool(self.cfg.get("restore_clipboard", True)),
                    hotkey_keys=tuple(self.cfg.get("hotkey", ["ctrl", "windows"])),
                )
            tm["insert"] = round(time.time() - t_ins, 3)
            tm["total"] = round(time.time() - t_start, 3)
            print(f"[perf] kind {tm.get('kind','?')} | audio {tm['audio_s']}s | stt {tm['stt']}s | "
                  f"llm {tm.get('llm', 0)}s (used={tm.get('llm_used')}) | "
                  f"insert {tm['insert']}s | total {tm['total']}s")
            try:
                self.store.add_history(raw, text, tm)
            except Exception as e:
                print(f"[quietflow] could not save history ({e})")
            self.q.put(("flash_ok", (text, tm)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            msg = str(e).strip() or type(e).__name__
            self.q.put(("flash_error", msg[:70]))

    def _handle_stt_failure(self, wav, result):
        """All STT engines failed. Save the clip so nothing the user said is lost,
        and show a helpful message instead of silently dropping the dictation."""
        err = (result.error or "Transcription failed").strip()
        saved = None
        if self.cfg.get("save_failed_audio", True):
            saved = self.store.save_pending_audio(wav, err)
        low = err.lower()
        if "no local stt engine" in low:
            msg = "Offline: no local STT installed — Settings ▸ Check my hardware"
        elif saved:
            msg = f"{err[:44]} — audio saved for retry"
        else:
            msg = err[:60]
        self.q.put(("flash_error", msg))
        print(f"[stt] all engines failed: {err} | attempts={result.attempts}"
              + (f" | saved {saved.name}" if saved else ""))

    def _retry_pending(self):
        """Re-transcribe clips saved during an STT outage. Recovered text goes to
        History (not auto-typed — the cursor has moved on) and the clip is removed.
        Runs off the Tk thread."""
        clips = self.store.pending_clips()
        if not clips:
            self._notify("No pending dictations to recover", True)
            return
        self._notify(f"Recovering {len(clips)} pending dictation(s)…", True)

        def work():
            recovered = 0
            for clip in clips:
                try:
                    wav = clip["wav"].read_bytes()
                    result = stt_router.transcribe(wav, self.cfg, cfgmod.api_keys(),
                                                   dictionary_terms=self.store.bias_terms())
                except Exception:
                    continue
                text = getattr(result, "text", None)
                if text and text.strip():
                    self.store.add_history(text, text, {"recovered": True})
                    self.store.remove_pending(clip["wav"])
                    recovered += 1
            if recovered:
                msg = f"Recovered {recovered} dictation(s) — open History to copy them"
                left = self.store.pending_count()
                if left:
                    msg += f" ({left} still pending)"
            else:
                msg = "Couldn't recover any — STT still unavailable"
            self.q.put(("toast", (msg, bool(recovered))))

        threading.Thread(target=work, daemon=True).start()

    def _ensure_offline_ready(self):
        """Provision offline transcription in the background so flipping to it just
        works: install the local engine if it's missing, then pre-warm the model
        (downloads once). Progress shows as toasts; never blocks the UI."""
        def work():
            eng = self.cfg.get("local_stt_engine", "auto")
            if not local_stt.resolve_engine(eng):
                self.q.put(("toast", ("Setting up offline transcription (one-time download)…", True)))
                ok, msg = local_stt.install(eng if eng not in ("auto", "") else "faster-whisper")
                if not ok:
                    self.q.put(("toast", (msg[:70], False)))
                    return
            self.q.put(("toast", ("Preparing the offline model…", True)))
            try:
                local_stt.preload(self.cfg)
                self.q.put(("toast", ("Offline ready — you can dictate now", True)))
            except Exception as e:
                self.q.put(("toast", (f"Offline model not ready yet ({type(e).__name__})", False)))

        threading.Thread(target=work, daemon=True).start()

    def _prewarm_local_stt(self):
        """Load the offline model in the background. Silent: this is an optimisation,
        and a failure here just means the first dictation pays the load as before."""
        try:
            t0 = time.time()
            if local_stt.preload(self.cfg):
                print(f"[stt] offline model warm in {time.time() - t0:.1f}s")
        except Exception as e:
            print(f"[stt] offline pre-warm skipped ({type(e).__name__}: {e})",
                  file=sys.stderr)

    def _do_answer(self, it, image_b64, image_rect, ask_new, tm, api):
        """Shared answer path: conversation memory + optional screen highlights.
        Returns the clean answer text; region markers go to tm['highlights']."""
        img = image_b64
        rect = image_rect
        if it.screenshot and img is None and self._vision_ready():
            img = screen.capture_base64(all_screens=bool(self.cfg.get("vision_all_screens", False)))
            rect = screen.last_capture_rect() if img else None
        if ask_new:
            self._ask_history = []
            self._ask_gen += 1
        gen = self._ask_gen
        history = list(self._ask_history)
        tm["kind"] = "answer" + ("+img" if img else "") + ("+new" if ask_new else "")
        tm["question"] = it.text
        self.q.put("show_formatting")
        out = answer(it.text, self.cfg, self.provider, api, image_b64=img, timings=tm,
                     history=history,
                     highlight=bool(img) and bool(self.cfg.get("screen_highlights", True)))
        clean, regions = extract_highlights(out)
        if regions and img and rect:
            tm["highlights"] = regions
            tm["capture_rect"] = rect
        if not clean and regions:
            # The model replied with only region markers — still a success.
            clean = "Highlighted on screen."
        if gen == self._ask_gen:
            # Commit onto the LIVE list (not the pre-call snapshot) so an
            # overlapping answer can't erase another's turns; skip entirely if
            # the user started a new chat while this answer was in flight.
            # Follow-ups re-send text only — never yesterday's 3 MB screenshot.
            self._ask_history = (list(self._ask_history)
                                 + [{"role": "user", "content": it.text},
                                    {"role": "assistant", "content": clean}])[-24:]
        return clean

    def _route(self, raw, intent, image_b64, image_rect, ask_new, terms, corrections, tm):
        """Decide what to do with the transcript and produce the text to insert."""
        api = cfgmod.api_keys()
        # Ask / Ask+screen hotkeys force the answer path.
        if intent in ("answer", "answer_screen"):
            it = intents.resolve(raw, forced=intent, cfg=self.cfg)
            return self._do_answer(it, image_b64, image_rect, ask_new, tm, api)

        # Dictation hotkey: keyword + active-app context decide the mode.
        ctx = context.get_active_context()
        it = intents.resolve(raw, forced=None, context=ctx, cfg=self.cfg)
        tm["kind"] = it.kind
        tm["ctx"] = ctx
        if it.kind == "answer":
            return self._do_answer(it, None, None, False, tm, api)

        if it.kind == "transcribe" and self.cfg.get("snippets_enabled", True):
            snips = self.store.snippets()
            if snips:
                full = snippets.expand_full(it.text, snips)
                if full is not None:
                    tm["kind"] = "snippet"
                    return apply_corrections(full, corrections)
                expanded, used = snippets.expand_inline(it.text, snips)
                if used:
                    it = it._replace(text=expanded)

        mode = "email" if it.kind == "email" else "transcribe"
        if self.cfg.get("format_with_llm", True) and self.model_tag and not it.raw_terminal:
            self.q.put("show_formatting")
        return process(it.text, self.cfg, self.provider, self.model_tag, api, terms,
                       timings=tm, corrections=corrections, mode=mode,
                       force_raw=it.raw_terminal)

    # ---------- command pump (tk thread) ----------
    def _pump(self):
        """Drain the command queue on the Tk thread.

        Two failure modes this guards against, both of which left the app looking
        alive while being completely deaf to hotkeys, Esc, and toasts:

        1. A single raised exception used to escape the loop, so the
           `after(...)` reschedule below was never reached and the pump was gone
           for the rest of the session. Each command is now isolated.
        2. A command that opens a modal (tray -> "Setup wizard...") blocks inside
           `_handle` on a nested `wait_window`. Rescheduling in `finally` means the
           pump keeps running inside that nested event loop instead of freezing
           until the dialog closes.
        """
        try:
            while True:
                try:
                    self._handle(self.q.get_nowait())
                except queue.Empty:
                    break
                except Exception as e:
                    # One bad command must never take the whole app down with it.
                    print(f"[pump] command failed: {type(e).__name__}: {e}",
                          file=sys.stderr)
        finally:
            self.root.after(40, self._pump)

    def _open_window(self, key, factory):
        win = self._windows.get(key)
        if win is not None and win.win.winfo_exists():
            win.win.deiconify()
            win.win.lift()
            return
        self._windows[key] = factory()

    def _close_window(self, key):
        """Destroy a tracked window, so reopening really does start fresh.

        Dropping the reference alone is not enough: the old Toplevel stays alive
        and still holds the value snapshot it took at construction. For Settings
        that means two live windows, and saving from the stale one silently
        reverts whatever the new one just wrote.
        """
        win = self._windows.pop(key, None)
        if win is None:
            return
        try:
            if win.win.winfo_exists():
                win.win.destroy()
        except Exception:
            pass

    def _handle(self, cmd):
        if isinstance(cmd, tuple):
            kind = cmd[0]
            if kind == "hk_start":
                self._on_start(cmd[1])
            elif kind == "hk_stop":
                self._on_stop(cmd[1])
            elif kind == "hk_cancel":
                self._on_cancel(cmd[1])
            elif kind == "set_strength":
                self._set_strength(cmd[1])
            elif kind == "flash_ok":
                text, tm = cmd[1]
                n_words = len(text.split())
                verb = "Answered" if str(tm.get("kind", "")).startswith("answer") else "Inserted"
                if tm.get("llm_error") and not tm.get("llm_used"):
                    # Formatting failed and we inserted the raw transcript — say so,
                    # instead of a green "Inserted" that hides the degraded output.
                    msg = f"Inserted raw — formatting unavailable  ·  {n_words} words"
                else:
                    msg = f"{verb}  ·  {n_words} words  ·  {tm.get('total', 0):.1f}s"
                    if self.cfg.get("show_timings", True) and tm.get("llm", 0) > 0:
                        msg += f"  (stt {tm.get('stt', 0):.1f} · llm {tm['llm']:.1f})"
                self.overlay.flash(msg, ok=True, ms=1600)
                sound.cue("done", self.cfg.get("sound_cues", False))
            elif kind == "flash_error":
                self.overlay.flash(str(cmd[1])[:60], ok=False, ms=2200)
                sound.cue("error", self.cfg.get("sound_cues", False))
            elif kind == "toast":
                msg, ok = cmd[1]
                self.overlay.flash(str(msg)[:80], ok=bool(ok), ms=2400)
            elif kind == "show_answer":
                q_text, a_text = cmd[1]
                self.answer_box.show(q_text, a_text)
            elif kind == "show_highlights":
                regions, rect = cmd[1]
                if not self.highlighter.show(regions, rect):
                    print("[quietflow] screen highlights unavailable on this platform")
            return

        if cmd == "show_transcribing":
            self.overlay.show_transcribing()
        elif cmd == "show_formatting":
            self.overlay.show_formatting()
        elif cmd == "hide_answer":
            # Fired on every global Esc press — only acts when something is showing.
            self.highlighter.hide()
            if self.answer_box.visible:
                self.answer_box.hide()
        elif cmd == "history":
            self._open_window("history", lambda: HistoryWindow(self.root, self.store))
        elif cmd == "dictionary":
            self._open_window("dictionary", lambda: DictionaryWindow(self.root, self.store))
        elif cmd == "stats":
            self._open_window("stats", lambda: StatsWindow(self.root, self.store))
        elif cmd == "corrections":
            self._open_window("corrections", lambda: CorrectionsWindow(self.root, self.store))
        elif cmd == "toggle_pause":
            paused = not self.engine.paused
            for e in self.engines:
                e.paused = paused
            self.tray.set_paused(paused)
            if paused and self._active_intent is not None:
                for e in self.engines:
                    e.reset()
                self._on_cancel(self._active_intent)
        elif cmd == "toggle_vision":
            self.cfg["vision_enabled"] = not bool(self.cfg.get("vision_enabled", False))
            cfgmod.save_config(self.cfg)
            self.tray.set_autostart()  # refresh menu ticks
            self._notify("Screenshot questions: ON" if self.cfg["vision_enabled"] else
                         "Screenshot questions: OFF", True)
        elif cmd == "toggle_offline":
            on = not bool(self.cfg.get("offline_mode", False))
            self.cfg["offline_mode"] = on
            cfgmod.save_config(self.cfg)
            self.provider = ("ollama" if on
                             else str(self.cfg.get("llm_provider", "ollama")).lower())
            self.tray.set_autostart()  # refresh menu ticks
            if on:
                eng = local_stt.resolve_engine(self.cfg.get("local_stt_engine", "auto"))
                if eng:
                    self._notify(f"Offline mode: ON — local {eng} + Ollama, updates paused", True)
                else:
                    self._notify("Offline mode: ON — setting up on-device transcription…", True)
                self._ensure_offline_ready()  # install engine if missing + pre-warm the model
            else:
                if cfgmod.groq_api_key():
                    self._notify(f"Offline mode: OFF — provider {self.provider}", True)
                else:
                    self._notify("Offline mode: OFF — no Groq key yet, so STT still runs locally. "
                                 "Add a key in Settings for cloud transcription.", True)
            self.model_tag = None
            self._refresh_model()
        elif cmd == "check_update":
            threading.Thread(target=updater.check_now,
                             args=(self.cfg, self._notify, self._request_restart),
                             daemon=True).start()
        elif cmd == "retry_pending":
            self._retry_pending()
        elif cmd == "toggle_autostart":
            on = autostart.toggle()
            self.tray.set_autostart(on)
            self._notify("Start with Windows: ON" if on else "Start with Windows: OFF", True)
        elif cmd == "snippets":
            self._open_window("snippets", lambda: SnippetsWindow(self.root, self.store))
        elif cmd == "shortcuts":
            self._open_window("shortcuts", lambda: ShortcutsWindow(self.root, self.cfg))
        elif cmd == "settings":
            # Settings snapshots config at construction, so it must be rebuilt
            # rather than reused - but the old one has to be DESTROYED, not just
            # forgotten, or both stay live and the stale one reverts saves.
            self._close_window("settings")
            self._open_window("settings",
                              lambda: SettingsWindow(self.root, self.cfg, self._apply_settings))
        elif cmd == "run_wizard":
            self._run_setup_wizard()      # re-openable any time from the tray
            self.model_tag = None
            self.tray.set_autostart()     # refresh menu ticks (offline/provider may have changed)
            self._refresh_model()
        elif cmd == "usage_stats":
            self._open_usage()
        elif cmd == "calibrate":
            self._open_window("calibrate",
                              lambda: CalibrationWindow(self.root, self.cfg, self._apply_settings))
        elif cmd == "quit":
            self.shutdown()

    def _set_strength(self, level):
        self.cfg["cleanup_strength"] = level
        cfgmod.save_config(self.cfg)
        self.tray.set_autostart()  # refresh menu ticks
        self._notify(f"Cleanup strength: {level}", True)

    # Settings that only take effect on restart (the hotkey hooks and the recorder
    # are built once at startup). Everything else is read live from cfg each use.
    _RESTART_KEYS = frozenset({"hotkey", "ask_hotkey", "ask_screen_hotkey",
                               "sample_rate"})  # offline_mode is applied live below

    def _apply_settings(self, updates: dict):
        changed = {k for k, v in updates.items() if self.cfg.get(k) != v}
        self.cfg.update(updates)
        cfgmod.save_config(self.cfg)
        self.provider = ("ollama" if self.cfg.get("offline_mode")
                         else str(self.cfg.get("llm_provider", "ollama")).lower())
        self.recorder.input_device = self.cfg.get("input_device")  # applied live
        if "overlay_position" in changed:
            # The pill captured its position at construction, so changing this
            # setting appeared to do nothing until the next restart. The answer
            # box already reads cfg live; now the pill matches.
            try:
                self.overlay.position = self.cfg.get("overlay_position", "bottom-center")
            except Exception:
                pass
        if changed & {"llm_provider", "offline_mode", "llm_model", "ollama_url"}:
            self.model_tag = None  # re-detect the model on the next dictation
        if "offline_mode" in changed and self.cfg.get("offline_mode"):
            self._ensure_offline_ready()  # provision offline STT if just enabled here
        self.tray.set_autostart()
        need = sorted(changed & self._RESTART_KEYS)
        self._notify("Settings saved — restart to apply: " + ", ".join(need) if need
                     else "Settings saved", True)

    def _open_usage(self):
        try:
            data = stats.compute(self.store.recent(1000000), int(self.cfg.get("typing_wpm", 40)))
            out = cfgmod.DATA_DIR / "usage.html"
            out.write_text(stats.render_html(data), encoding="utf-8")
            import os
            os.startfile(str(out))
        except Exception as e:
            self._notify(f"Usage stats failed: {type(e).__name__}", False)

    def _run_setup_wizard(self):
        done = {}
        try:
            wiz = SetupWizard(self.root, self.cfg, str(cfgmod.ENV_PATH), done.update)
            self.root.wait_window(wiz.win)
        except Exception as e:
            print(f"[wizard] {e}")
            return
        if not done:
            return  # window closed without choosing
        if done.get("offline"):
            self.cfg["offline_mode"] = True
            self.cfg["local_stt_engine"] = done.get("engine", "auto")
            self.cfg["local_stt_model"] = done.get("model", "base")
            self.cfg["llm_provider"] = "ollama"
            self.provider = "ollama"
            self._ensure_offline_ready()  # install engine + pre-warm so first dictation works
        else:
            self.cfg["offline_mode"] = False
            if done.get("key"):
                import os
                os.environ["GROQ_API_KEY"] = done["key"]
                cfgmod.load_env()
            if done.get("provider"):
                self.cfg["llm_provider"] = done["provider"]
                self.provider = str(done["provider"]).lower()
            elif cfgmod.groq_api_key():
                # A cloud key is present but no provider was chosen — default to Groq so
                # formatting works out of the box instead of silently inserting raw text.
                self.cfg["llm_provider"] = "groq"
                self.provider = "groq"
        self.cfg["language"] = done.get("language") or self.cfg.get("language", "auto")
        self.cfg["setup_complete"] = True
        cfgmod.save_config(self.cfg)

    def _new_ask_chat(self):
        """Box 'New chat' button: forget the conversation; next ask starts fresh."""
        self._ask_history = []
        self._ask_gen += 1  # invalidates any answer still in flight
        self._notify("New chat — the next ask starts fresh", True)

    # ---------- updates / restart ----------
    def _notify(self, message, ok=True):
        self.q.put(("toast", (message, ok)))

    def _request_restart(self):
        if runtime.under_launcher():
            self._exit_code = runtime.RESTART_EXIT_CODE
        else:
            try:
                flags = (0x00000008 | 0x00000200) if sys.platform == "win32" else 0
                subprocess.Popen(runtime.relaunch_command(), cwd=str(runtime.APP_ROOT),
                                 creationflags=flags, close_fds=True)
            except Exception as e:
                print(f"[updater] relaunch failed: {e}")
        self.q.put("quit")

    # ---------- lifecycle ----------
    def run(self):
        if (not self.cfg.get("setup_complete")
                and not cfgmod.groq_api_key()
                and not self.cfg.get("offline_mode")):
            # Fresh machine, no key. Before asking a human to go find one, check
            # whether this GitHub account already has it: on a second laptop where
            # `gh` is signed in, that turns first-run into no setup at all.
            gid_before = self.cfg.get("secrets_gist_id", "")
            pulled, msg = secrets.sync_into_env(self.cfg)
            if pulled:
                self._notify(msg, True)
            if self.cfg.get("secrets_gist_id", "") != gid_before:
                cfgmod.save_config(self.cfg)
            if not cfgmod.groq_api_key():
                self._run_setup_wizard()
        self._refresh_model()
        threading.Thread(target=self._keep_warm_loop, daemon=True).start()
        if self.cfg.get("vad_enabled", True):
            # Warm the VAD a few seconds in, so its onnxruntime import/session doesn't
            # compete with cold start — and very short-lived runs skip the cost entirely.
            self.root.after(4000, lambda: threading.Thread(target=vad_warmup, daemon=True).start())
        if self.cfg.get("offline_mode"):
            # Local Whisper loads lazily and costs ~6.5s the first time. _ensure_offline_ready
            # covers *switching* to offline, but nothing covered launching already in it -- so
            # the first dictation of every session ate that stall. Warm it in the background
            # instead. Deliberately NOT done for stt_auto_fallback: that model is only touched
            # if the cloud fails, and preloading it would cost every online user the RAM.
            self.root.after(6000, lambda: threading.Thread(
                target=self._prewarm_local_stt, daemon=True).start())
        for e in self.engines:
            e.start()
        try:
            # Esc anywhere dismisses the answer box / screen highlights (the queue
            # handler ignores it when nothing is showing). Separate from the
            # engines' Esc-cancels-recording handling.
            import keyboard as _kb
            _kb.on_press_key("esc", lambda _e: self.q.put("hide_answer"), suppress=False)
        except Exception as e:
            print(f"[quietflow] esc hook unavailable ({e})")
        self.tray.run_detached()
        autostart.sync_path_if_enabled()
        updater.start_update_loop(self.cfg, self._notify, self._request_restart)
        self.root.after(40, self._pump)
        hot = "+".join(self.cfg.get("hotkey", ["ctrl", "windows"])).title()
        print(f"[quietflow] v{__version__} ready — hold {hot} to dictate; "
              f"Ask={'+'.join(self.cfg.get('ask_hotkey') or []) or 'off'} (+shift = new chat), "
              f"Ask+screen={'+'.join(self.cfg.get('ask_screen_hotkey') or []) or 'off'}; Esc cancels")
        self.root.mainloop()
        return self._exit_code

    def shutdown(self):
        for e in self.engines:
            try:
                e.stop()
            except Exception:
                pass
        self.recorder.cancel()
        self.tray.stop()
        self.root.quit()


def main() -> int:
    """Entry point. Refuses to start a second copy.

    Two instances both bind the same global hotkey, so one keypress starts two
    recordings and two pastes race into the same cursor. This is easy to trigger
    by accident: run it from run.bat, then have the autostart entry fire at the
    next login. The check happens before any window, tray icon, or hotkey exists.
    """
    if not singleton.acquire(cfgmod.DATA_DIR):
        print("QuietFlow is already running (check the system tray).")
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, "QuietFlow is already running.\n\n"
                       "Look for the microphone icon in your system tray.",
                    "QuietFlow", 0x40)   # MB_ICONINFORMATION
            except Exception:
                pass
        return 0
    try:
        return QuietFlow().run()
    finally:
        singleton.release()


if __name__ == "__main__":
    sys.exit(main())
