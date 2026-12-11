# QuietFlow — native shell (Tauri)

A Rust + WebView front-end for QuietFlow's on-screen surfaces. Currently it renders
the **status pill**. The Python engine is unchanged and still owns everything that
matters: hotkeys, the microphone, VAD, Whisper, the LLM providers, text insertion.

## Why a shell and not a rewrite

The obvious reading of "rewrite it in Rust for speed" does not survive measurement.
A dictation costs ~1.0–1.4 s end to end, and the breakdown is:

| Stage | Time | Whose code |
|---|---|---|
| Whisper STT (cloud) | ~510 ms | Groq's GPUs + network |
| LLM cleanup | ~410 ms | Ollama / Groq inference |
| Clipboard + paste | ~60 ms | Windows API |
| **All of QuietFlow's own Python** | **0.3–0.4 ms** | us |

Rewriting the engine buys single-digit milliseconds and costs ~7,800 lines of
working, tested code. So we didn't.

What Rust genuinely *is* better at here is the window. The Tk pill faked
transparency by chroma-keying a colour, which is why it had hard edges, no shadow,
and needed hand-written `ctypes` calls for click-through. This one gets real
per-pixel alpha, a backdrop blur, rounded corners, and a drop shadow for free —
and it sizes itself to its content, which the fixed-width version could not.

## Architecture

```
  Python (main.py)  ──spawn──>  QuietFlow shell (Rust + WebView2)
        │                              │
        │  one JSON object per line    │  qf://state event
        └──────── stdin ──────────────>└──────────> pill.js
```

`app/shell.py` implements the **exact** public surface of `app/ui.py`'s `Overlay`
(`show_listening`, `show_transcribing`, `show_formatting`, `show_processing`,
`flash`, `hide`), so switching is one line in `main.py` and `tests/test_shell.py`
asserts the two signatures never drift apart.

If the shell is missing, unbuilt, or dies mid-session, every method becomes a no-op
and the app falls back to the Tk overlay. **Dictation never depends on this.**

### Protocol

```json
{"state": "recording",  "label": "Listening", "position": "bottom-center"}
{"state": "recording",  "level": 0.42, "levelOnly": true}
{"state": "processing", "label": "Transcribing"}
{"state": "done",       "label": "Inserted", "detail": "1.1s", "ok": true}
{"state": "error",      "label": "Inserted raw - formatting unavailable"}
{"state": "hidden"}
```

Only `state` is required. The Rust side validates that one field and forwards the
object **untouched** — deliberately not through a typed struct, because serde
silently drops unknown fields and that would break the ability to upgrade the two
sides independently.

## Build

```
cd desktop
npm install
npm run build          # release bundle + installer
# or, faster while iterating:
cd src-tauri && cargo build
```

Then set `"ui_shell": "native"` in `config.json`, or leave it on `"auto"` — auto
uses the native pill when a binary exists and Tk otherwise.

Requires the Rust toolchain, Node, MSVC build tools, and the WebView2 runtime
(shipped with Windows 11).

## Previewing the design without Rust

`src/index.html` opens directly in a browser. With no Tauri present it detects that
and runs a demo loop through every state, so the CSS can be iterated on instantly.

## What would move next

In rough order of value:

1. **Answer panel** — already a frameless always-on-top window in Tk, and the one
   surface where the `WS_EX_NOACTIVATE` and text-wrapping workarounds hurt most.
2. **Settings** — 1,600 lines of `ui.py` is mostly hand-built form widgets that a
   web layer expresses in a fraction of the code.
3. **Tray + menu** — Tauri has a first-class tray; this would retire `pystray`.

History, stats, dictionary, and snippets are read-mostly tables and can stay in Tk
indefinitely. There is no deadline for any of it: the fallback means a half-migrated
app is a working app.
