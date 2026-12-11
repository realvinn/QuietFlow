# QuietFlow

Free, local-first Wispr Flow clone for Windows. Hold **Ctrl+Win**, speak, release — clean, formatted text appears wherever your cursor is. Works in every app.

Speech-to-text runs on Groq's `whisper-large-v3-turbo` (free tier: 2,000 audio requests/day), fully on-device with Whisper, or on your own server. Grammar correction and formatting run through your choice of provider — local Ollama (Gemma 3), Groq, or OpenRouter. If the formatting model is unavailable, you still get the raw transcript with light cleanup.

Works in terminals too: when a console app (cmd, PowerShell, Windows Terminal, WSL, PuTTY…) has focus, QuietFlow types the text as keystrokes instead of pasting, and flattens newlines to spaces so dictation never accidentally executes a command.

## Quick start (Windows)

**You need**

- Windows 10 or 11 and a microphone.
- Python 3.10 or newer from [python.org](https://www.python.org/downloads/) (tick *"Add python.exe to PATH"*). If Python is missing, `setup.bat` offers to download the official installer for you.
- Git, if you want to clone the repo and get automatic updates (or download the ZIP from GitHub).
- **One of these** for speech-to-text:
  - **Online:** a free Groq API key from https://console.groq.com/keys, or
  - **Offline:** nothing extra; the on-device model downloads once during setup, or
  - **Your own server:** any HTTP endpoint that turns WAV audio into text (see [Using your own speech-to-text server](#using-your-own-speech-to-text-server)).
- Optional: [Ollama](https://ollama.com) for local grammar cleanup (`ollama pull gemma3:4b`). Without it you still get the transcript with light cleanup.

**Install and run**

```
git clone https://github.com/realvinn/QuietFlow.git
cd QuietFlow
setup.bat
run.bat
```

1. `setup.bat` creates a private Python environment in `.venv`, asks **online or offline**, takes your Groq key if you chose online (saved to `.env`, never committed), downloads offline models if you chose offline, and finishes with a self-check. Safe to re-run any time.
2. `run.bat` starts QuietFlow. A mic icon appears in the system tray.
3. Click into any text box, hold **Ctrl+Win**, speak, and let go.

**Where settings live**

| File | What it holds | Created by |
|---|---|---|
| `config.json` (in the QuietFlow folder) | All settings | First run, copied from `config.example.json`. Edit it from the tray: **Settings...** or **Edit config.json**. |
| `.env` (in the QuietFlow folder) | `GROQ_API_KEY`, `OPENROUTER_API_KEY` | `setup.bat`, the first-run wizard, or Settings. Format shown in `.env.example`. |
| `data\` | History, dictionary, corrections, snippets, failed clips | The app, as you use it. |

The fields most people touch: `stt_mode` (`"cloud"`, `"offline"` or `"custom"`), `offline_mode`, `llm_provider` (`"ollama"`, `"groq"` or `"openrouter"`), `hotkey`, `language`, `cleanup_strength`, and `input_device` if the wrong microphone is picked. Restart the app after editing `config.json` by hand. Every key is listed in [Settings (config.json)](#settings-configjson).

**macOS / Linux:** `./setup.sh`, then `.venv/bin/python main.py`. The tray and windows work, but global push-to-talk is Windows-only (see [Platforms](#platforms)).

### What's in v2

- **Never lose a dictation.** Speech-to-text falls back between Groq and on-device Whisper, retries transient cloud errors, and if everything fails it **saves the clip to `data/pending/`** so you can recover it from the tray.
- **Honest feedback.** If formatting can't run, the pill says *"Inserted raw — formatting unavailable"* instead of a silent green check.
- **Bounded history.** `data/history.jsonl` is capped (`max_history_entries`, default 5000); older lines roll into `data/history.archive.jsonl`.
- **Offline as a first-class mode**: offline never calls the cloud unless you opt in (`offline_cloud_fallback`).
- **Two entry points.** `run.bat` and `setup.bat` (plus `setup.sh`). Everything else is a subcommand.

## Using your own speech-to-text server

If you run Whisper (or anything else) on another machine, point QuietFlow at it. QuietFlow ships with **no** server address built in; you add yours.

1. In `config.json` (or **Settings ▸ Offline & local STT**) set:

   ```json
   "stt_mode": "custom",
   "stt_custom_url": "http://your-server:8000/transcribe"
   ```

   Replace `your-server:8000` with your server's address and port. `stt_custom_url` is blank by default and is ignored unless `stt_mode` is `"custom"`.
2. Your server must accept this request and return this response:

   ```
   POST <stt_custom_url>
   Content-Type: audio/wav
   <raw WAV bytes: mono, 16-bit, 16 kHz by default (sample_rate)>

   200 OK
   {"text": "the transcript"}
   ```

   An empty `"text"` means "no speech". Any non-200 response is shown as an error, using the `error`, `message` or `detail` field of a JSON body if there is one.
3. `offline_mode: true` always wins over `custom`, because a remote server is still a network call.

## Optional: your keys follow you

If you use the GitHub CLI (`gh`), you can sync your API keys between your own machines. Clone QuietFlow onto a second laptop and it already has your API keys. No console
visit, no copy-pasting, no key baked into a binary.

```
git clone <repo>
setup.bat            # sees you are signed in to `gh`, pulls your keys, done
run.bat
```

Your keys live in a **secret GitHub gist** — private to your account — and QuietFlow
reads it through the `gh` CLI you are already signed in to. It stores no token of its
own, so revoking `gh` revokes this too.

```
setup.bat keys           # what is set, on this machine and on your account
setup.bat keys push      # upload this machine's keys (creates the gist first time)
setup.bat keys pull      # fetch them onto this machine
```

You can also do it from **Settings ▸ Sync keys to GitHub**. First time, `gh` needs the
gist scope: `gh auth refresh -h github.com -s gist`.

Three things worth knowing:

- **Local always wins.** A key you set on one machine is never silently overwritten by
  the gist — only genuine blanks get filled. `keys pull` forces it if you want that.
- **It costs nothing when you already have a key.** Startup only reaches for the
  network if a *required* key is actually missing, so normal launches make zero calls.
- **Offline mode makes zero calls**, this included.

> GitHub *Actions* secrets cannot do this, despite being the obvious-sounding answer:
> they are write-only by design and a `git clone` can never read them back. A secret
> gist is the mechanism that actually delivers a key to a new machine.

## Building the standalone .exe (optional)

Prefer a double-clickable app with no console window?

1. (Optional, for local formatting) Pull a model: `ollama pull gemma3:4b` (any installed `gemma` tag works — QuietFlow auto-detects what you have; `gemma3n:e4b` is a lighter option for low-RAM machines).
2. Run `setup.bat build`. It finds a working Python, creates the environment, and compiles **`QuietFlow.exe`**.
3. Double-click `QuietFlow.exe`. A mic icon appears in the system tray; right-click it → **Start with Windows** to launch at login.

The build ships **without** any key by default, because it no longer needs one: QuietFlow syncs your keys from a private GitHub gist on first run (see [Optional: your keys follow you](#optional-your-keys-follow-you)). If you really want a key baked in, `setup.bat build --with-key` does it — but **a baked-in key can be extracted from the binary, so keep that `.exe` private and never attach it to a release.**

No Python on PATH? You don't have to fix it by hand. `QuietFlow.exe`, `setup.bat`, and `run.bat` auto-detect Python via the `py` launcher, `PATH`, and the usual install folders, and rebuild the environment if it's missing or broken. If no Python exists at all, the exe first sets up a private copy silently, and if that can't work it offers to download and run the official Python installer for you. The old "it stopped working after I moved/updated Python" failure can't happen anymore.

### Helper scripts at a glance

There are exactly **two**: one to set it up, one to run it.

| Command | What it does |
|---|---|
| `setup.bat` | **Start here.** Guided setup (mode, key, deps) + self-check. macOS/Linux: `./setup.sh` |
| `setup.bat repair` | Rebuild the `.venv`, no questions. `run.bat` calls this for you. |
| `setup.bat build` | Compile `QuietFlow.exe`. `--with-key` bakes `.env` in (keep private). |
| `setup.bat offline` | Download and set up on-device speech-to-text models. |
| `setup.bat keys` | Show / `push` / `pull` your API keys via a private GitHub gist. |
| `run.bat` | Run from source; self-repairs the `.venv` first. |
| `run.bat debug` | Same as `run.bat`, but in a console so you can see the logs. |

## Running the tests

The suite is hermetic — no network, hardware, or model downloads — and runs anywhere Python does:

```
python -m unittest discover -s tests -t .
```

That's exactly what CI runs. Prefer `pytest`? `pip install -r requirements-dev.txt` then `pytest`. No local Python? `make test`, or `docker build -t quietflow-test . && docker run --rm quietflow-test` (see `Makefile` / `Dockerfile`).

## Using it

Hold **Ctrl+Win** and talk. A pill appears at the bottom of the screen. Release the keys and the cleaned-up text is typed into whatever field has focus. Press **Esc** mid-recording to cancel.

**Double-tap Ctrl+Win** to lock recording hands-free — talk as long as you like, then press the hotkey (or Esc to discard) to finish. Tune with `double_tap_seconds` in config.

Say "new line" or "new paragraph" while dictating to insert breaks.

Right-click the tray icon for: pause/resume, dictation **History** (copy, edit, or delete any entry — Del key works too), the custom **Dictionary** (names, jargon, acronyms), **Corrections**, Performance, and Settings.

**Teaching it names:** open Corrections and add lines like `shiv on => Siobhan`. Three layers use them: the right-hand side biases Whisper so it hears the name correctly, the LLM gets it in its spell-exactly list, and a final find-and-replace guarantees it even if both models miss. Stored in `data/corrections.json`; the Dictionary (`data/dictionary.txt`) is for terms that are usually heard right and just need consistent spelling.

## Modes: dictate, email, ask

QuietFlow reads what you're doing and what you say, Wispr-Flow style:

- **Dictate** (hold **Ctrl+Win**) - clean, formatted text. In a terminal it stays raw (just your words, newlines flattened so nothing executes). In Gmail/Outlook it auto-formats as an email. Say **"new email ..."** (or "compose email …") anywhere to force email formatting.
- **Ask** (hold **Alt+Win**) - speak a question; QuietFlow answers and types the answer where your cursor is. You can also say **"answer this ..."** on the dictation key. (Bare words like "answer" or "email" are intentionally *not* triggers, so ordinary sentences that start with them aren't hijacked.)
- **Ask about your screen** (hold **Shift+Win**) - same, but it attaches a screenshot, so you can ask about an error, a chart, or a UI. Needs an image-capable model (see Vision). Saying **"look at my screen ..."** works too.

All three are push-to-talk and configurable (`hotkey`, `ask_hotkey`, `ask_screen_hotkey`).

### Cleanup strength

If it trims too much - or not enough - change the dial. Right-click the tray -> **Cleanup strength**: Verbatim -> Light -> **Standard** (default) -> Concise -> Polished. Verbatim only strips "um"; Polished rewrites into tight professional prose. A built-in guard catches the model over-compressing and recovers your full text instead of silently dropping what you said.

### Vision (screenshots)

Off by default. Turn it on in the tray (**Screenshot questions**) once your model can read images, then set `vision_model`:

- **Groq** — `qwen/qwen3.8-27b` (what `auto` picks). Groq doesn't document which
  of its models take images; this was established by probing the live API — the
  `gpt-oss-*` models and `groq/compound` all reject image input, only the
  `qwen3.x` pair accepts it.
- **OpenRouter** — `meta-llama/llama-4-scout:free`.
- **Ollama** — pull `qwen2.5vl` or `llama3.2-vision`; `auto` finds an installed
  vision tag on its own.

Only the **active monitor** is captured, so a second screen's content isn't sent to the model. Set `vision_all_screens: true` if you want every display included.

## Extras

- **Snippets** (tray -> Snippets) - say a trigger, get canned text. "my address" -> your address; "sign off" -> your signature. A whole-utterance trigger pastes verbatim; an inline trigger swaps mid-sentence.
- **Usage stats** (tray -> Usage stats) - opens a dashboard: words dictated, estimated time saved, words-per-day, and a per-mode breakdown.
- **Settings window** (tray -> Settings...) - edit strength, hotkeys, provider/model, vision, your name, and the toggles without touching `config.json`.
- **Sound cues** - soft start/stop/done beeps; turn on in Settings or set `"sound_cues": true`.
- **First run** - with no key set, a small wizard pops up to paste your Groq key, pick a provider, and test your mic.
- **Offline fallback** - set `"stt_local_fallback": true` and `pip install faster-whisper` into `.venv`; if Groq is unreachable it transcribes locally.
- **Offline mode (no cloud)** - a full local pipeline: transcribe on-device (Whisper via `faster-whisper` **or** `onnx-asr`, which reuses the onnxruntime already bundled for the VAD) and format on local **Ollama Gemma 3**, so nothing leaves your machine. Turn it on in Settings ▸ **Offline & local STT**; the **Check my hardware** button sizes the model to your PC (CPU / RAM / GPU) and can install the engine for you. Choose the engine with `local_stt_engine` (`auto` / `faster-whisper` / `onnx`). Models download once, then run offline.
- **Mic calibration** (tray -> Calibrate mic) - pick your input device, watch a live level meter, measure the room and your voice, and it auto-tunes the VAD threshold (and flags a too-loud or too-quiet mic).
- **Text-box smarts** - it checks the focused field: it won't type into a password box, and it keeps single-line fields on one line. For browser/Electron fields, `pip install uiautomation` into `.venv` makes detection sharper.
- **Sharing it** - `installer\QuietFlow.iss` builds a one-click installer; see `docs/DISTRIBUTING.md` for that and the SmartScreen note.

## Settings (config.json)

| Key | What it does |
|---|---|
| `hotkey` | Keys to hold, e.g. `["ctrl", "windows"]` or `["right ctrl"]` |
| `hotkey_mode` | `"hold"` (push-to-talk) or `"toggle"` (press to start/stop) |
| `language` | `"auto"` or force one, e.g. `"en"` |
| `llm_provider` | `"ollama"` (local), `"groq"`, or `"openrouter"`. The installer sets this for you (Groq when you pick online); default if unset is `ollama`. |
| `llm_model` | `"auto"` = smart default per provider, or an exact model name |
| `format_with_llm` | `false` = raw transcripts only, no LLM |
| `insert_mode` | `"auto"` (type in terminals, paste elsewhere), `"paste"`, or `"type"` |
| `restore_clipboard` | Put your old clipboard back after pasting |
| `cleanup_strength` | `verbatim` / `light` / `standard` / `concise` / `polished` |
| `ask_hotkey` | Hold-to-ask hotkey, e.g. `["alt","windows"]` |
| `ask_screen_hotkey` | Hold-to-ask-about-screen, e.g. `["shift","windows"]` |
| `vision_enabled` | `true` lets Ask+screen send a screenshot |
| `vision_model` | `"auto"` or an image-capable model id |
| `vision_all_screens` | `false` = capture only the active monitor (private); `true` = every display |
| `answer_model` | `"auto"` or a model id for the Ask feature |
| `email_auto` | Auto-format as email when a mail app is focused |
| `user_name` | Signs dictated emails (optional) |
| `snippets_enabled` | Expand spoken triggers into canned text |
| `sound_cues` | Soft start/stop beeps |
| `stt_local_fallback` | Use local Whisper when Groq is unreachable (needs faster-whisper) |
| `local_stt_model` | `tiny` / `base` / `small` / `medium` |
| `offline_mode` | `true` = fully local: local Whisper STT + Ollama LLM, never calls the cloud |
| `stt_mode` | `"cloud"` (Groq), `"offline"` (on-device), or `"custom"` (your HTTP endpoint). `offline_mode` still forces on-device for privacy. |
| `stt_custom_url` | Full URL of your own STT server, used only when `stt_mode` is `"custom"`. QuietFlow POSTs raw WAV (`Content-Type: audio/wav`) and expects `{"text": "..."}`. Example: `http://your-server:8000/transcribe`. See [Using your own speech-to-text server](#using-your-own-speech-to-text-server). |
| `local_stt_engine` | `"auto"` / `"faster-whisper"` / `"onnx"` (onnx-asr, reuses the bundled onnxruntime) |
| `local_stt_onnx_model` | blank = Whisper chosen by size; or an onnx-asr model id (e.g. `nemo-parakeet-tdt-0.6b-v3`) |
| `typing_wpm` | Typing speed used to estimate "time saved" |
| `input_device` | Microphone device index (`null` = system default) |
| `auto_update` | `true` = follow `origin/main` and self-update + restart |
| `update_check_minutes` | How often to check for updates (`0` disables the loop) |
| `update_branch` | Branch the updater tracks (default `main`) |

Restart the app after editing.

## Formatting model examples

| Provider | `llm_model` examples | Notes |
|---|---|---|
| `ollama` | `"auto"`, `"gemma3:4b"`, `"gemma3n:e4b"` | `auto` picks an installed `gemma` tag. `gemma3:4b` is a solid general pick; `gemma3n:e4b` is lighter for low-RAM machines. |
| `groq` | `"auto"` → `openai/gpt-oss-20b` | Fastest (~1000 tok/s). Uses your existing `GROQ_API_KEY`. Groq retires models periodically — `auto` tracks the current one, and `tests/test_secrets.py` fails the build if a shipped default is on the shutdown list. |
| `openrouter` | `"auto"`, or a current free tag | Cloud Gemma on the free tier. Model ids change — browse https://openrouter.ai/models?q=gemma for the exact `:free` id. Needs `OPENROUTER_API_KEY` in `.env`. |

## Seeing where the time goes

Every dictation is timed per stage. Three places to look:

1. The status pill itself shows the total (e.g. `Inserted · 14 words · 2.1s (stt 0.6 · llm 1.3)`). Turn off with `"show_timings": false`.
2. Tray icon → **Performance**: averages over your last dictations, a per-stage bar chart, a bottleneck verdict, and the 25 most recent runs.
3. `run.bat debug` prints a `[perf]` line per dictation, and every entry in `data/history.jsonl` carries its timings — grep-able forever.

QuietFlow also pre-warms the Ollama model at startup and re-pings it every 10 minutes (`"ollama_keep_alive"`), so you never pay the model-load cost mid-dictation. Without this, Ollama unloads after 5 idle minutes and your next dictation stalls for several seconds.

## Start with Windows

Right-click the tray icon and tick **Start with Windows**. That registers `QuietFlow.exe` under your per-user startup key, so it launches at login. Untick to remove it. (The entry is rewritten on every start, so moving the folder won't break it.)

## Updating

QuietFlow follows `origin/main`. On launch — and every `update_check_minutes` (default 60) while running — it checks GitHub, and if there are new commits it fast-forwards the source and restarts itself. Force a check any time from the tray (**Check for updates**); the current version and commit show in the tray menu.

Updates pull source only, so a clean fast-forward is enough — no rebuild needed unless `requirements.txt` or `launcher.py` changed (then re-run `setup.bat build`). Local uncommitted edits are never overwritten: a dirty working tree pauses auto-update until it's clean. Set `"auto_update": false` to check manually only, or `"update_check_minutes": 0` to disable the loop. **Offline mode pauses updates entirely** — with `offline_mode` on, QuietFlow makes no network calls at all (the launcher's pull and the update loop both stand down), so a fully-local install stays fully local.

Updates come from the `origin` remote of your clone, so a fork updates from the fork. A folder downloaded as a ZIP (no `.git`) simply skips the update check.

## Platforms

QuietFlow runs on **Windows** today (it relies on Windows global hotkeys, the tray, and native window detection). macOS and Linux are a planned port - the code is being factored so those backends can slot in, but note that global push-to-talk hotkeys are not possible on Linux/Wayland. On macOS/Linux the installer still builds the environment, runs the test suite, and installs offline transcription; it also pulls the system libraries the GUI needs (Tk + PortAudio — `apt install python3-tk libportaudio2`, or `brew install python-tk portaudio`).

Sending it to someone? Cleanest is to hand them the installer from `docs/DISTRIBUTING.md`, or have them clone the repo and run `setup.bat` / `./setup.sh`. If you instead copy the folder directly, first **delete `config.json`** (it holds your personal mic index and settings — they'll get fresh defaults, or they can copy `config.example.json` to `config.json`) and **don't share your `.env`** — they add their own key (`.env.example` shows the format). The app is MIT-licensed (`LICENSE`).

## Troubleshooting

| Problem | Fix |
|---|---|
| Nothing happens when I hold Ctrl+Win | Check the tray icon is there and not paused. Run `run.bat debug` to see the logs. Another app may own the same shortcut: change `hotkey` in Settings. |
| Text appears everywhere except one app | That app is running as administrator, and Windows blocks normal apps from typing into it. Start QuietFlow with `run.bat admin`. |
| "QuietFlow is already running" | Only one copy can run at a time. Look for the mic icon in the tray (it may be in the hidden-icons overflow). |
| Wrong microphone, or every clip is "silence" | Tray ▸ **Calibrate mic**: pick the device, watch the level meter, and it tunes the thresholds for you. |
| "No GROQ_API_KEY found" | Run `setup.bat` again and paste your key, or switch to offline mode (tray ▸ **Offline mode**). |
| "Could not reach custom STT" | Check `stt_custom_url`, that the server is running, and that this PC can reach it (try the URL in a browser or with `curl`). Your server must answer `{"text": "..."}`. |
| "Inserted raw — formatting unavailable" | The cleanup model could not run. For `ollama`, make sure Ollama is running and a model is pulled. For `groq`/`openrouter`, check the key in `.env`. |
| A dictation failed | The audio was kept in `data/pending/`. Tray ▸ **Recover N pending dictations** retries it. |
| `run.bat` says the environment is broken | It repairs itself by calling `setup.bat repair`. If that fails, run `setup.bat` again. |
| Windows SmartScreen warns about `QuietFlow.exe` | Expected for an unsigned build. See `docs/DISTRIBUTING.md`. |
| Settings got into a bad state | Close QuietFlow, delete `config.json`, and start it again: a fresh copy is made from `config.example.json`. |

## Privacy

What leaves your machine depends on the mode you pick:

- **Online (`stt_mode: "cloud"`):** your audio goes to Groq for transcription.
- **Custom (`stt_mode: "custom"`):** your audio goes only to the server you set in `stt_custom_url`.
- **Offline (`offline_mode: true`):** nothing leaves your machine; updates and key sync stand down too.
- **Cleanup / Ask:** the transcript goes to your chosen `llm_provider`. With `ollama` that stays on your machine.

History lives in `data/history.jsonl`; delete it any time. See `SECURITY.md` for details.
