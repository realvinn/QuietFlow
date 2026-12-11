# SQF (SmallQuietFlow)

> This is the `small` branch of [QuietFlow](https://github.com/realvinn/QuietFlow): a separate, ultra-light client.

Ultra-light dictation for the STOCR speech server. Hold or tap a hotkey, talk, and the words are typed into whatever
window has the cursor. It does one thing (speech to text through `/stream`): no AI clean-up, no history, no settings
window. About 2,000 lines of Python, 48 MB of RAM and ~0% CPU while idle, 17 MB of dependencies.

## Two modes

| Mode | What you see | Gesture (default) |
|---|---|---|
| **Stream** | words appear as you speak, once they have stopped changing | tap **Ctrl+Win** to start, tap again to stop (`gesture_stream`) |
| **Chunk** | each phrase is typed whole when you pause (most accurate, with punctuation settled) | hold **Ctrl+Win**, release to insert; double-tap to lock hands-free (`gesture_chunk`) |

Switch mode with **Alt+Win**, by clicking the pill, or from the pill's right-click menu. **Esc** cancels. Both modes
use the same server connection; only when text is typed differs.

## Run

```
run.bat            :: no console window (creates the venv on first run)
run.bat debug      :: console with the log
python -m sqf --selftest          # config, key, every endpoint, microphone
python -m sqf --set-server URL    # add a STOCR server (see Setup)
python -m sqf --set-key           # store the API key (hidden prompt)
python -m sqf --file talk.wav --mode chunk     # transcribe a file the way a live session would
python -m sqf --autostart on      # start with Windows (off to undo)
```

## Setup

SQF needs a STOCR speech server to talk to; none is built in, and SQF will not start until one is set. Either:

```
python -m sqf --set-server ws://192.168.1.50:17892/stream     # a server on your LAN: no key needed
python -m sqf --set-server wss://speech.example.com/stream    # a server reached over the internet: needs the API key
python -m sqf --set-key                                       # then store that key
```

(`run.bat --set-server URL` does the same with SQF's own environment.)

or copy `config.example.json` to `%APPDATA%\SQF\config.json` (macOS: `~/Library/Application Support/SQF/config.json`)
and put your own addresses in `endpoints`. Endpoints are tried in order (list the LAN one first); a dead one is skipped
for 60 s. Check the result with `python -m sqf --selftest`.

The key comes from `SQF_KEY`, then `key_file`, then `key`. It is only ever sent over `wss://`, never logged.

## If the connection drops

Audio is kept on your PC until the server has returned the text for it. After a drop SQF reconnects with backoff and
re-sends from the last finished phrase, so nothing is lost or typed twice. If the server stays unreachable for
`finish_grace_seconds`, the untranscribed audio is saved as a WAV in `%APPDATA%\SQF\lost`.

## Notes

- Typing uses Unicode key events (any language, no clipboard). It waits while Ctrl/Alt/Win are held, skips password
  fields, and cannot type into windows running as administrator unless SQF is also elevated.
- macOS needs Microphone, Accessibility and Input Monitoring permission for the program that runs SQF (see `macio.py`).
- Tests: `python -m unittest discover -s tests` (unit), `python -m tests.manual_type_probe` and
  `python -m tests.e2e_windows [--url ...]` (real typing and hotkeys into their own window; they skip if they cannot
  get focus; the e2e test uses the first endpoint in your config when `--url` is not given).
