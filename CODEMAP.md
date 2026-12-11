# CODEMAP — QuietFlow

> **Last updated:** 2026-06-27 — Verified against the live code and refreshed (repo on branch `v2`, mid-development). Fixed stale build/deps notes; the old `requirements.txt` truncation is resolved.

A living reference so a new session can get up to speed in one read. Keep it accurate; mark anything uncertain.

---

## 1. Purpose

QuietFlow is a free, local-first voice-dictation desktop app for **Windows** (a "Wispr Flow" clone). Hold a global hotkey (default **Ctrl+Win**), speak, release — cleaned-up, formatted text is typed/pasted wherever the cursor is, in any app. Speech-to-text runs on Groq Whisper (cloud) **or** on-device Whisper (offline); grammar/formatting runs through Ollama (local), Groq, or OpenRouter. Also does "Ask" (answer a spoken question) and "Ask about my screen" (vision) modes.

---

## 2. Tech stack

- **Language:** Python **3.10+** (CI tests 3.10/3.11/3.12; embeddable fallback pins 3.12.7).
- **GUI:** Tkinter (overlay pill, settings/history/etc. windows) + `pystray` (system tray).
- **Audio/ML:** `sounddevice` (PortAudio mic capture), `onnxruntime` (Silero VAD + optional ONNX STT), `numpy`. Optional STT engines: `faster-whisper`, `onnx-asr`, `pywhispercpp`.
- **Input/automation:** `keyboard` (global hotkeys), `pyperclip` (clipboard paste), optional `uiautomation` (focused-field detection — not in `requirements.txt`).
- **HTTP/config/UI:** `requests`, `python-dotenv`, `Pillow` (tray icon + screenshots), `psutil` (RAM survey). **All four are required deps** in `requirements.txt`.
- **Required runtime deps** (`requirements.txt`): `requests`, `sounddevice`, `numpy`, `onnxruntime`, `keyboard`, `pystray`, `Pillow`, `pyperclip`, `python-dotenv`, `psutil`. **Optional/on-demand** (commented out or installed from Settings): `faster-whisper`, `onnx-asr[hub]`, `pywhispercpp`, `uiautomation`.
- **Package manager:** `pip` + venv (`.venv`). No lockfile; upper-bounded pinned ranges in `requirements.txt`.
- **Packaging:** PyInstaller one-file `QuietFlow.exe` (built from `launcher.py`); Inno Setup installer (`installer/QuietFlow.iss`).
- **No central framework** — plain modules under `app/`, orchestrated by `main.py`.

---

## 3. Run / build / test

All commands run from the repo root.

| Goal | Command |
|---|---|
| **Set up (Windows)** | `setup.bat` — guided: Python, venv, deps, mode, key, self-check |
| **Set up (mac/Linux)** | `./setup.sh` |
| **Set up deps (manual)** | `python -m venv .venv && .venv/bin/python -m pip install -r requirements.txt` (or `make install`) |
| **Run (Windows)** | `run.bat`; `run.bat debug` shows a console with logs |
| **Run (any)** | `.venv/bin/python main.py` (or `make run`) — GUI works cross-platform; **global hotkeys are Windows-only** |
| **Repair the venv** | `setup.bat repair` (what `run.bat` calls automatically) |
| **Build the .exe** | `setup.bat build` — PyInstaller on `launcher.py` (`--onefile --noconsole`), copied to the repo root. Add `--with-key` to bake `.env` in (**extractable — keep private**). |
| **Offline models** | `setup.bat offline` |
| **Sync API keys** | `setup.bat keys` / `keys push` / `keys pull` |
| **Tests** | `python -m unittest discover -s tests -t .` — hermetic, **183 tests**. This is what CI runs. Each file also runs directly. |
| **Tests (pytest)** | `pip install -r requirements-dev.txt && pytest` |
| **Tests (Docker)** | `docker build -t quietflow-test . && docker run --rm quietflow-test` (or `make docker-test`) |
| **Installer self-check** | `python -m app.install selfcheck` (or `make selfcheck`) |

There is **one run file and one setup file**. `install.bat`, `build.bat`, `build_now.bat`
and `run_debug.bat` were folded into them; `install.sh` became `setup.sh`.

---

## 4. Directory map

```
.
├── main.py              # App entry point — QuietFlow class: hotkeys → record → STT → format → insert
├── launcher.py          # Bootstrap entry (compiled to QuietFlow.exe): git-pull, find/repair Python+venv, run main.py, handle restart-for-update (exit 42)
├── config.json          # Active user config (gitignored; created on first run from config.example.json)
├── config.example.json  # Template config to copy
├── .env / .env.example  # API keys (GROQ_API_KEY, OPENROUTER_API_KEY); .env is gitignored in v2
├── requirements.txt     # Runtime deps — clean & complete (psutil included; commented-out optional STT engines)
├── requirements-dev.txt # -r requirements.txt + pytest
├── Makefile             # mac/Linux dev targets (install/test/run/selfcheck/docker-test/clean)
├── Dockerfile           # Hermetic test container
├── run.bat              # THE run file. `run.bat debug` for a console with logs
├── setup.bat            # THE setup file: install | repair | build | offline | keys | help
├── setup.sh             # mac/Linux equivalent (thin shell → python -m app.install)
├── app/                 # All application logic (see Key files)
│   ├── audio.py             # Recorder: mic capture → WAV bytes (sounddevice)
│   ├── hotkeys.py           # HotkeyEngine: global hold/toggle/double-tap detection (keyboard)
│   ├── pipeline.py          # Core: STT (Groq) + LLM cleanup/email/answer + guardrails
│   ├── stt_router.py        # STT orchestration: cloud↔local auto-fallback, retries, never-drop
│   ├── local_stt.py         # On-device STT engines (faster-whisper / onnx-asr / whispercpp)
│   ├── vad.py               # Silero VAD speech gate (silero_vad.onnx) — kills hallucinations
│   ├── intents.py           # Decide mode from spoken keywords + app context (dictate/email/answer)
│   ├── context.py           # Active-window/app classification (terminal? mail app?)
│   ├── insert.py            # Type vs paste into focused field (terminal-safe)
│   ├── textbox.py           # Inspect focused control (password? multiline?) via UIA/win32
│   ├── config.py            # DEFAULTS, atomic save, env + API keys, paths
│   ├── secrets.py           # Cross-machine key sync via a private gist + the gh CLI
│   ├── singleton.py         # One-instance guard (named mutex) — two copies would share one hotkey
│   ├── store.py             # data/ persistence: history (rotating jsonl), dictionary, corrections, snippets, pending audio
│   ├── tray.py / ui.py      # System tray menu / all Tkinter windows + overlay pill
│   ├── updater.py           # Self-update: follow origin/main, fast-forward, restart
│   ├── install.py           # Installer brain: host detect, verify, configure, selfcheck
│   ├── hardware.py          # CPU/RAM/GPU survey → recommend offline model size
│   ├── calibrate.py         # Mic RMS/level + VAD-threshold recommendation
│   ├── snippets.py / sound.py / screen.py / stats.py / autostart.py / runtime.py / paths.py / platform_info.py / offline_setup.py / version.py
│   └── silero_vad.onnx      # Bundled VAD model
├── tests/               # test_core, test_v2, test_hardware, test_local_stt, test_insert,
│                        #   test_secrets, test_singleton (unittest; hermetic; 183 tests)
├── docs/DISTRIBUTING.md # Packaging/sharing + SmartScreen notes
├── installer/QuietFlow.iss # Inno Setup script
├── models/              # Offline STT model cache (HF_HOME; gitignored) — hub/ (HF cache, e.g. faster-whisper-base) + xet/
├── data/                # Runtime: history.jsonl, pending/ (+ history.archive.jsonl after rotation) — gitignored
├── .github/workflows/   # ci.yml (test matrix), release.yml (build+attach exe on v* tag)
└── README.md / SECURITY.md / CODEMAP.md / LICENSE
```

---

## 5. Entry points & flow

**Two entry points:**

1. `launcher.py` → `QuietFlow.exe` (or `run.bat`). Bootstraps before any dep exists: git-pulls latest source (hardcoded `git pull --ff-only origin main`), finds/repairs Python + `.venv` (falls back to a downloaded embeddable Python `3.12.7`, then the official installer), then runs `main.py`. Exit code **42** = restart-for-update loop. Note: the launcher always pulls **`origin/main`**, whereas the in-app updater (`app/updater.py`) follows the configurable `update_branch` (default `main`).
2. `main.py` → `python main.py`. The actual app: `QuietFlow().run()`.

**Runtime flow (one dictation):**

```
HotkeyEngine (app/hotkeys.py)  →  queue events to main thread
  on press  → _on_start  → Recorder.start()           (app/audio.py)
  on release→ _on_stop   → Recorder.stop() → wav bytes
                          → worker thread:
    VAD gate (app/vad.py) → drop silence
    → stt_router.transcribe (cloud Groq ↔ local Whisper, retries; saves to data/pending on total fail)
    → _route: intents.resolve + context.get_active_context  (dictate / email / answer / snippet)
       → pipeline.process / pipeline.answer  (LLM cleanup/format via Ollama|Groq|OpenRouter)
       → apply_corrections + snippets
    → textbox.inspect (skip password fields, flatten single-line)
    → insert.insert_text (type in terminals, paste elsewhere)
    → store.add_history
  → overlay pill shows result/timings; tray menu for everything else
```

- Communication between the `keyboard`/worker threads and the Tk main loop is a `queue.Queue` drained by `_pump()` every 40 ms.
- Three hotkeys, each its own `HotkeyEngine`, with `exclude` sets so overlapping modifiers don't cross-trigger: **dictate** (Ctrl+Win), **answer** (Alt+Win), **answer_screen** (Shift+Win).

---

## 6. Key files

| File | Role |
|---|---|
| `main.py` | The `QuietFlow` orchestrator — wires hotkeys, recorder, tray, queue pump, routing, lifecycle, setup wizard. Start here. |
| `launcher.py` | Self-healing bootstrap → `QuietFlow.exe`. Owns the "it never stops working" Python/venv repair + update-restart loop. Stdlib-only. |
| `app/pipeline.py` | The brain: Groq Whisper STT, LLM cleanup/email/answer prompts, model detection/warming, and guardrails (`too_compressed`, `looks_like_answer`, `fallback_cleanup`). |
| `app/stt_router.py` | STT reliability layer — cloud↔local auto-fallback, transient-error retries, and the "never lose a dictation" guarantee. |
| `app/config.py` | `DEFAULTS` dict (the source of truth for every setting), config load/save, `.env` loading, API-key + path helpers (`DATA_DIR`, `CONFIG_PATH`, `ENV_PATH`). |
| `app/intents.py` + `app/context.py` | Decide *what* to do: keyword intents ("email…", "answer…", "new line") + active-app classification (terminal/mail/generic). |
| `app/insert.py` + `app/textbox.py` | Safe text insertion: type vs paste, terminal newline-flattening, password/multiline detection. |
| `app/local_stt.py` | On-device STT engine seam (`faster-whisper` default, `onnx-asr`, opt-in `whispercpp`) + `resolve_engine`. |
| `app/store.py` | All `data/` persistence: rotating `history.jsonl` (+ archive), dictionary/corrections/snippets, `save_pending_audio`. |
| `app/updater.py` | Git-based self-update following `origin/main`; pauses on a dirty tree; triggers exit-42 restart. |
| `app/ui.py` + `app/tray.py` | All Tkinter UI (Overlay pill, History/Dictionary/Corrections/Snippets/Stats/Settings/SetupWizard) + tray menu. |
| `app/install.py` | Testable installer core invoked by `setup.bat`/`setup.sh`: detect → verify-before-download → configure → `selfcheck`. |

---

## 7. Conventions & patterns

- **Config is centralized.** Every setting + its default lives in `app/config.py:DEFAULTS` with an inline comment. `config.json` only overrides. Add new settings there. README has a user-facing settings table.
- **Threading model:** background threads (`keyboard` hooks, the per-dictation `_worker`, keep-warm, updater) never touch Tk directly — they push tuples onto `self.q`; `_pump()` on the Tk main thread handles them. Preserve this.
- **Graceful degradation everywhere.** If the LLM/Ollama/cloud is unavailable, insert lightly-cleaned raw text and *say so* ("Inserted raw — formatting unavailable") rather than failing silently. STT total failure saves the clip to `data/pending/`.
- **Reversible over destructive:** history *rotates/archives*, never deletes; de-scoped features are disabled + documented in place, not removed.
- **Privacy default:** offline mode never calls the cloud unless `offline_cloud_fallback` is explicitly on.
- **`launcher.py` is stdlib-only** (runs before deps install). Don't import third-party packages there.
- **Cross-platform seams:** Windows-specific code is guarded (`sys.platform == "win32"`, `_IS_WIN`); modules are being factored so mac/Linux backends can slot in. Tests only touch cross-platform-safe modules (Linux CI installs just `requests`+`python-dotenv`).
- **Tests:** `unittest`, hermetic (no network/hardware/model downloads). Mirror this for new tests so CI + Docker stay green.
- **Versioning:** bump `app/version.py:__version__` to signal clients (shown in tray; updater compares git commit to `origin/main`).

---

## 8. Gotchas

- **Two entry points only:** `run.bat` and `setup.bat` (plus `setup.sh` for mac/Linux).
  `launcher.py` is not one of them — it is the *source* PyInstaller freezes into
  `QuietFlow.exe`, and CI references it directly.
- **Groq retires models, and it breaks dictation silently.** `llama-3.1-8b-instant`
  and `llama-3.3-70b-versatile` both shut down 2026-08-16, which 404'd the configured
  model *and* the fallback, so cleanup failed and raw text was inserted with no error
  surfaced. `tests/test_secrets.py::TestModelDefaultsAreLive` now guards this — add to
  its `KNOWN_DEAD` set from https://console.groq.com/docs/deprecations.
- **`ImageGrab.grab(bbox=...)` needs `all_screens=True`** or it captures the primary
  monitor only and returns a pure-black image for any other display.
- **Never block on the Tk thread.** `_pump` isolates each command and reschedules in
  `finally`; an escaping exception used to kill the queue for the whole session.
- **Windows ex-styles matter for overlays.** `WS_EX_NOACTIVATE` (answer panel) keeps
  clicks working while never taking focus; `WS_EX_TRANSPARENT` (highlight overlay)
  ignores the mouse entirely. They are not interchangeable.
- **`load_env()` does not override an existing env var** — pass `override=True` after
  the user types a new key, or the rotation silently does nothing until restart.
- **`data/` is gitignored wholesale.** It used to be a filename list, so saving a
  custom dictionary term left an untracked file, and `updater.pull()` refuses to run
  on a dirty tree — which disabled auto-update permanently.
- **Platform:** global push-to-talk hotkeys are **Windows-only** (impossible on
  Wayland). On Linux `keyboard` needs root. GUI/tests/offline-STT run on mac/Linux;
  the GUI needs Tk + PortAudio (`apt install python3-tk libportaudio2` /
  `brew install python-tk portaudio`).
- **Self-updating by default:** `auto_update` follows `origin/main` and will
  fast-forward + restart. Set `auto_update:false` or `update_check_minutes:0` while
  developing. A dirty working tree pauses it.
- **External services / keys:** online STT needs `GROQ_API_KEY`; OpenRouter formatting
  needs `OPENROUTER_API_KEY`; local formatting needs an Ollama server. Offline STT
  downloads Whisper models into `models/` (via `HF_HOME`) on first use.
- **Updater restart contract:** exit code **42** (`RESTART_EXIT_CODE`) means "relaunch
  me" — only honored under `launcher.py`. Don't reuse that code.
- **Single instance is enforced** (`app/singleton.py`, named mutex). Two copies would
  both bind the same hotkey.
