"""Insert text into whatever has focus - including terminals.

Modes:
  "auto"  - paste normally, but simulate keystrokes in terminal apps
            (clipboard paste is unreliable in consoles, and typing works
             anywhere, no text box required)
  "paste" - clipboard + Ctrl+V everywhere
  "type"  - simulated keystrokes everywhere
"""
import threading
import time

import keyboard
import pyperclip

# Foreground-app detection lives in context.py (single source of truth).
from .context import is_terminal_focused, TERMINAL_PROCESSES  # noqa: F401  (re-exported)


def prepare_terminal_text(text: str) -> str:
    """Newlines in a shell EXECUTE the line. Flatten them to spaces so
    dictation never runs a command by itself."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = " ".join(part.strip() for part in text.split("\n") if part.strip())
    return text.strip()


def _wait_keys_released(keys, timeout: float = 2.0) -> None:
    """Don't inject input while hotkey keys are still physically held
    (e.g. Win held + Ctrl+V would misfire)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if not any(keyboard.is_pressed(k) for k in keys):
                return
        except Exception:
            return
        time.sleep(0.03)


def _type(text: str) -> None:
    keyboard.write(text, delay=0.002)


# How long the target app is given to read the clipboard before we put the user's
# previous clipboard back. This wait is REQUIRED for correctness -- restore too
# early and the app pastes the old contents instead -- but it does not have to
# happen while the user waits, so it runs on a timer thread (see _paste).
PASTE_SETTLE_SECONDS = 0.30


# Every paste gets a ticket. Only the most recent one may restore, which stops an
# older timer from firing between a newer paste's copy() and its Ctrl+V -- that
# window is how a second dictation ended up pasting the user's OLD clipboard.
_paste_seq = 0
_paste_lock = threading.Lock()
# The user's real clipboard, while we still owe a restore. A dictation that lands
# inside a previous settle window would otherwise snapshot the PREVIOUS
# DICTATION'S text as "the user's clipboard" and restore that, losing the real
# one permanently. Back-to-back dictations are common, so this matters.
_pending_previous = None


def _restore_clipboard(previous: str, pasted: str, seq: int) -> None:
    """Put `previous` back, if this is still the newest paste and our text is
    still on the clipboard. Both guards are needed: the sequence check handles
    overlapping dictations, the content check handles the user copying something
    else during the settle window."""
    global _pending_previous
    try:
        with _paste_lock:
            if seq != _paste_seq:
                return              # a newer paste owns the clipboard now
        if pyperclip.paste() == pasted:
            pyperclip.copy(previous)
    except Exception:
        pass
    finally:
        with _paste_lock:
            if seq == _paste_seq:
                _pending_previous = None    # debt settled


def _paste(text: str, restore_clipboard: bool) -> None:
    global _paste_seq, _pending_previous
    with _paste_lock:
        _paste_seq += 1
        seq = _paste_seq
        inherited = _pending_previous

    old = None
    if restore_clipboard:
        if inherited is not None:
            old = inherited     # still owe a restore: keep the ORIGINAL, not our own text
        else:
            try:
                old = pyperclip.paste()
            except Exception:
                old = None
        with _paste_lock:
            _pending_previous = old

    # try/finally, because the original code restored from a `finally:` and that
    # guarantee is load-bearing: without it, an exception between the copy and the
    # keystroke leaves the user's clipboard holding the dictated text forever.
    try:
        pyperclip.copy(text)
        time.sleep(0.06)      # let the clipboard settle before Ctrl+V reads it
        keyboard.send("ctrl+v")
    finally:
        # The text is on screen by now. Everything here is bookkeeping the user
        # should never wait for -- it used to be a blocking time.sleep(0.30),
        # which made every single dictation ~300 ms slower than it needed to be.
        #
        # `old` empty means the clipboard held something pyperclip cannot read
        # (an image, files) or genuinely nothing. Writing "" back would DESTROY
        # that content, so we leave the dictated text instead: recoverable, where
        # a wiped image is not.
        if restore_clipboard and old:
            t = threading.Timer(PASTE_SETTLE_SECONDS, _restore_clipboard,
                                args=(old, text, seq))
            t.daemon = False  # let a quitting app finish handing the clipboard back
            t.start()


def insert_text(text: str, mode: str = "auto", restore_clipboard: bool = True,
                hotkey_keys=("ctrl", "windows")) -> None:
    if not text:
        return
    _wait_keys_released(hotkey_keys)

    if mode == "type":
        _type(text)
    elif mode == "paste":
        _paste(text, restore_clipboard)
    else:  # auto
        if is_terminal_focused():
            _type(prepare_terminal_text(text))
        else:
            _paste(text, restore_clipboard)
