"""Voice snippets / macros.

Say a trigger phrase and it expands to canned text — addresses, sign-offs,
boilerplate, links. Two ways it fires:

  * Whole-utterance match: if everything you said equals a trigger, the
    expansion is inserted verbatim (the LLM is skipped, so a pasted address or
    code block isn't "cleaned up").
  * Inline: a trigger that appears inside a longer sentence is swapped in before
    cleanup, so "send it to my work email" -> "send it to me@example.com".

Pure / stdlib-only, fully unit-tested.
"""
import re


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower()).strip(" .,!?;:")


def expand_full(text: str, mapping: dict | None) -> str | None:
    """If the whole utterance is a trigger, return its expansion, else None."""
    if not mapping:
        return None
    key = _norm(text)
    if not key:
        return None
    for trig, exp in mapping.items():
        if _norm(trig) == key:
            return exp
    return None


def expand_inline(text: str, mapping: dict | None) -> tuple[str, bool]:
    """Swap any trigger that appears as whole words inside text. Longest first."""
    if not mapping:
        return text, False
    used = False
    for trig in sorted(mapping, key=len, reverse=True):
        t = trig.strip()
        if not t:
            continue
        pat = re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE)
        new = pat.sub(lambda _m, e=mapping[trig]: e, text)
        if new != text:
            used = True
            text = new
    return text, used
