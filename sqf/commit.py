"""Turn /stream partials and finals into APPEND-ONLY text.

A `/stream` partial is the WHOLE current hypothesis of the phrase and can be revised ("Call m" -> "Call mum"), so a
client that types them re-types the phrase on every update. This is the same rule STOCR's `/dictate` endpoint applies
server-side (`dictate_ws.py`, "dictate/1"), ported here so SQF can run against the public `/stream` URL, which is the
only dictation path the keyed gateway exposes. `tests/test_commit.py` checks it against that server code.

  live   a word is committed (typed once, never retracted) when it is the same, ignoring case and punctuation, in the
         last `agreement` consecutive partials AND at least `holdback` words follow it. The final then adds whatever the
         phrase still lacks, so a phrase always ends complete, with the rescored tail's punctuation.
  phrase nothing is typed from partials; each phrase arrives as ONE delta when its final comes (rescored accuracy).

Words are matched by content, not position, so a word the model rewrites is never typed twice.
"""
from __future__ import annotations

import difflib
import re
from collections import deque

_KEY_RE = re.compile(r"[^\w']+", re.UNICODE)


def word_key(word: str) -> str:
    """A word compared case- and punctuation-blind: 'Repent,' == 'repent'."""
    return _KEY_RE.sub("", word.lower())


def sync_index(typed_keys: list[str], keys: list[str]) -> int:
    """Index in `keys` where the words NOT yet typed begin.

    Normally `keys` starts with exactly what was typed. If the model rewrote an already-typed word, find where the typed
    words end inside the new text (matching blocks, plus a similar-word skip for a rewritten tail such as 'sin' ->
    'sing') so nothing is typed twice and nothing is skipped.
    """
    n = len(typed_keys)
    if n == 0:
        return 0
    if keys[:n] == typed_keys:
        return n
    blocks = [b for b in difflib.SequenceMatcher(None, typed_keys, keys, autojunk=False).get_matching_blocks() if b.size]
    if not blocks:
        return min(n, len(keys))
    last = blocks[-1]
    a_end, p = last.a + last.size, last.b + last.size
    while a_end < n and p < len(keys) and difflib.SequenceMatcher(None, typed_keys[a_end], keys[p]).ratio() >= 0.6:
        a_end += 1
        p += 1
    return p


class Committer:
    """One per dictation session. Feed it every partial and final in order; it returns only text to APPEND."""

    def __init__(self, mode: str = "live", agreement: int = 2, holdback: int = 1, separator: str = " "):
        self.mode = mode
        self.agreement = max(1, int(agreement))
        self.holdback = max(0, int(holdback))
        self.separator = separator
        self.phrase = 0
        self.seq = 0
        self.emitted_any = False
        self._reset_phrase()

    def _reset_phrase(self) -> None:
        self.typed: list[str] = []
        self.typed_keys: list[str] = []
        self.hyps: deque[list[str]] = deque(maxlen=self.agreement)

    def _lead(self) -> str:
        if self.typed:
            return " "
        return self.separator if self.emitted_any else ""

    def _emit(self, words: list[str], keys: list[str]) -> str:
        text = self._lead() + " ".join(words)
        self.typed += words
        self.typed_keys += keys
        self.emitted_any = True
        self.seq += 1
        return text

    def on_reconnect(self) -> None:
        """A new connection re-decodes the open phrase from its start. Forget the agreement window (those hypotheses
        belong to the dead connection) but KEEP what was typed, so `sync_index` skips it instead of typing it again."""
        self.hyps.clear()

    def on_partial(self, text: str) -> tuple[str, str | None]:
        """(delta, tentative). delta is "" when nothing new is stable; tentative is the replaceable tail."""
        words = text.split()
        keys = [word_key(w) for w in words]
        self.hyps.append(keys)
        p = sync_index(self.typed_keys, keys)
        delta, head = "", p
        if self.mode == "live" and len(self.hyps) >= self.agreement:
            limit = len(words) - self.holdback
            i = p
            while i < limit and all(len(h) > i and h[i] == keys[i] for h in self.hyps):
                i += 1
            if i > p:
                delta = self._emit(words[p:i], keys[p:i])
                head = i
        tail = words[head:]
        tentative = (self._lead() + " ".join(tail)) if tail else ""
        return delta, tentative

    def on_final(self, text: str) -> tuple[str, dict]:
        """(delta, phrase_end): the words the final adds beyond what was typed, and the phrase summary."""
        words = text.split()
        keys = [word_key(w) for w in words]
        n = len(self.typed_keys)
        revised = n > 0 and keys[:n] != self.typed_keys
        delta = ""
        if words:
            p = sync_index(self.typed_keys, keys)
            if p < len(words):
                delta = self._emit(words[p:], keys[p:])
        end = {"phrase": self.phrase, "text": text.strip(), "typed": " ".join(self.typed), "revised": revised}
        self.phrase += 1
        self._reset_phrase()
        return delta, end
