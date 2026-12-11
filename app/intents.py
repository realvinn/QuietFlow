"""Decide what the user wants done with a dictation.

Three output kinds:
  transcribe - clean + insert the spoken text (the default)
  email      - reformat the spoken text as an email
  answer     - treat the spoken text as a question, insert the model's answer
               (optionally with a screenshot for screen-context questions)

Resolution order (first match wins):
  1. A forced intent from a dedicated hotkey (Ask / Ask-with-screen).
  2. A leading voice keyword ("email ...", "answer ...", "look at my screen ...").
  3. The active app context (mail -> email, terminal -> raw transcribe).
  4. Plain transcribe.

Pure / stdlib-only so it is fully unit-tested off-Windows.
"""
from __future__ import annotations

import re
from typing import NamedTuple

# Defaults — each is overridable via config (see DEFAULTS in config.py).
# Bare single words ("email", "answer", "question") are deliberately NOT triggers:
# they hijack ordinary sentences ("Email is down again", "Answer the phone") and
# replace what the user said with generated content. Only imperative multi-word
# phrases trigger; the dedicated Ask hotkey remains the reliable path.
DEFAULT_EMAIL_TRIGGERS = [
    "compose an email", "compose email", "write an email", "write email",
    "draft an email", "draft email", "new email",
]
DEFAULT_ANSWER_TRIGGERS = [
    "hey quietflow", "hey quiet", "answer this",
    "assistant", "ask ai", "ask a i",
]
# Screen triggers imply answer + attach a screenshot.
DEFAULT_SCREEN_TRIGGERS = [
    "what's on my screen", "whats on my screen", "look at my screen",
    "looking at my screen", "look at this screen", "on my screen",
    "read my screen", "see my screen", "from my screen",
    "answer with screen", "with screenshot", "using my screen",
]


class Intent(NamedTuple):
    kind: str            # "transcribe" | "email" | "answer"
    text: str            # transcript with any command words stripped
    screenshot: bool     # answer kind only: attach a screen capture
    raw_terminal: bool   # transcribe kind only: skip LLM formatting (console)
    source: str          # "hotkey" | "keyword" | "context" | "default"


def _triggers(cfg: dict | None, key: str, default: list[str]) -> list[str]:
    vals = (cfg or {}).get(key)
    if isinstance(vals, list) and vals:
        out = [str(v).strip().lower() for v in vals if str(v).strip()]
        if out:
            return sorted(out, key=len, reverse=True)  # longest first
    return sorted(default, key=len, reverse=True)


def _strip_leading(text: str, phrase: str) -> str | None:
    """If `text` starts with `phrase` as whole words, return the remainder
    (leading punctuation/space trimmed). Otherwise None."""
    pat = re.compile(r"^\s*" + re.escape(phrase) + r"\b[\s,:.;-]*", re.IGNORECASE)
    m = pat.match(text)
    if m:
        return text[m.end():].lstrip()
    return None


def resolve(text: str, *, forced: str | None = None, context: str = "generic",
            cfg: dict | None = None) -> Intent:
    """Resolve the intent for a transcript.

    forced: None | "answer" | "answer_screen" (from a dedicated hotkey).
    context: app context from context.classify_window (mail/terminal/code/...).
    """
    cfg = cfg or {}
    text = (text or "").strip()

    # 1) Hotkey-forced intents win outright.
    if forced == "answer":
        t2, shot = _peel_screen(text, cfg)
        return Intent("answer", t2, shot, False, "hotkey")
    if forced == "answer_screen":
        # Strip a redundant screen phrase if the user also said one.
        return Intent("answer", _peel_screen(text, cfg)[0], True, False, "hotkey")

    # 2) Leading voice keywords.
    screen_trigs = _triggers(cfg, "screen_triggers", DEFAULT_SCREEN_TRIGGERS)
    answer_trigs = _triggers(cfg, "answer_triggers", DEFAULT_ANSWER_TRIGGERS)
    email_trigs = _triggers(cfg, "email_triggers", DEFAULT_EMAIL_TRIGGERS)

    for phrase in screen_trigs:
        rest = _strip_leading(text, phrase)
        if rest is not None:
            return Intent("answer", rest, True, False, "keyword")

    for phrase in answer_trigs:
        rest = _strip_leading(text, phrase)
        if rest is not None:
            # Allow "answer, looking at my screen ..." to also grab a screenshot.
            rest2, shot = _peel_screen(rest, cfg)
            return Intent("answer", rest2, shot, False, "keyword")

    if cfg.get("email_mode_enabled", True):
        for phrase in email_trigs:
            rest = _strip_leading(text, phrase)
            if rest is not None:
                return Intent("email", rest, False, False, "keyword")

    # 3) App context.
    if context == "terminal" and cfg.get("terminal_raw", True):
        return Intent("transcribe", text, False, True, "context")
    if context == "mail" and cfg.get("email_auto", True) and cfg.get("email_mode_enabled", True):
        return Intent("email", text, False, False, "context")

    # 4) Default.
    return Intent("transcribe", text, False, False, "default")


def _peel_screen(text: str, cfg: dict | None) -> tuple[str, bool]:
    """Strip a leading screen-trigger phrase; return (remainder, found?)."""
    for phrase in _triggers(cfg, "screen_triggers", DEFAULT_SCREEN_TRIGGERS):
        rest = _strip_leading(text, phrase)
        if rest is not None:
            return rest, True
    return text, False
