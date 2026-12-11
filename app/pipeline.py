"""STT (Groq Whisper) + post-processing via a pluggable LLM provider.

Output modes:
  cleanup  - grammar/format the spoken text (strength-tunable, anti-omission guard)
  email    - reformat the spoken text as a ready-to-send email
  answer   - treat the spoken text as a question; return the model's answer
             (optionally with a screenshot, for screen-context questions)

Providers (OpenAI-compatible chat): groq, openrouter, ollama.
"""
import base64
import re
import time

import requests

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"

_SESSION = None
_SESSION_FOR = None


def _http():
    """The pooled HTTP client used for every outbound call.

    Calling the module-level `requests.post` opens a brand-new TLS connection each
    time, and every new connection re-parses the certifi CA bundle -- ~130 ms of
    pure setup, measured. A dictation makes two such calls (STT, then cleanup), so
    this cost ~380 ms on EVERY utterance. A Session keeps the connection alive and
    parses the bundle once; urllib3's pool is safe to share across threads.

    The session is keyed on the identity of the `requests` module so that a test
    which swaps in a stub (see tests/test_v2.py) is honoured rather than silently
    bypassed by a session built from the real module.
    """
    global _SESSION, _SESSION_FOR
    if _SESSION_FOR is not requests:
        if hasattr(requests, "Session"):
            s = requests.Session()
            # Pooling introduces a failure the un-pooled code could not hit: a
            # server (or a NAT) can drop an idle keep-alive connection, and the
            # next request then fails with a bare ConnectionError before it is
            # even sent. urllib3 retries an idempotent replay for us, but only if
            # we ask -- requests defaults to max_retries=0.
            try:
                from requests.adapters import HTTPAdapter
                adapter = HTTPAdapter(max_retries=2, pool_connections=4, pool_maxsize=8)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
            except Exception:
                pass          # a Session without retries still beats no pooling
            _SESSION = s
        else:
            _SESSION = requests          # a test swapped in a stub module
        _SESSION_FOR = requests
    return _SESSION


# Cleanup model, and the fallback _chat_fallback retries with when a configured
# model is decommissioned upstream.
# Groq announced llama-3.1-8b-instant and llama-3.3-70b-versatile on 2026-06-17;
# both SHUT DOWN 2026-08-16 (the date that matters, and the one KNOWN_DEAD tracks).
# That combination broke cleanup completely and silently: a config pinned to the
# 8b model 404'd, _chat_fallback retried with the 70b default, and that 404'd too,
# so every dictation paid ~0.44s to fail and then inserted raw, unformatted text.
# gpt-oss-20b is Groq's own recommended replacement for 8b-instant and is their
# fastest model (~1000 tok/s), which is what cleanup wants - it is a small rewrite,
# not a reasoning task.  https://console.groq.com/docs/deprecations
DEFAULT_LLM_MODELS = {
    "groq": "openai/gpt-oss-20b",
    "openrouter": "google/gemma-4-26b-a4b-it:free",
    "ollama": "auto",
}
# Higher-quality models for the "answer" feature (verified current, June 2026).
DEFAULT_ANSWER_MODELS = {
    "groq": "openai/gpt-oss-120b",
    "openrouter": "meta-llama/llama-3.3-70b-instruct",
    "ollama": "auto",
}
# Image-capable models for screen-context questions.
#
# Groq retired meta-llama/llama-4-scout-17b-16e-instruct on 2026-07-17 and does
# not document its image-input models anywhere, so this was established by
# probing the live API: of everything on a current free-tier account, only the
# qwen3.x models accept an `image_url` part — gpt-oss-120b/20b and groq/compound
# all reject it with "messages[0].content must be a string".
#
# qwen3.8 over qwen3.6 because 3.6 wraps its reply in a <think> block. That does
# get stripped (see _THINK_BLOCK), but it costs latency and tokens on every
# screen question for no benefit.
#
# Do NOT set this to the answer default: _chat_fallback skips its retry when the
# fallback equals the model it just tried, which silently turns the vision
# safety net into dead code.
DEFAULT_VISION_MODELS = {
    "groq": "qwen/qwen3.8-27b",
    "openrouter": "meta-llama/llama-4-scout:free",
    "ollama": "auto",
}

# ---- cleanup strength dial -------------------------------------------------
# min_ratio = floor on (output words / raw content words); below it we treat the
# result as "omitted too much" and recover, so conservative levels never drop content.
STRENGTHS = {
    "verbatim": {"rank": 0, "min_ratio": 0.85, "instr": (
        "Make ONLY these changes: delete filler sounds (um, uh, er, hmm) and immediate "
        "stutters or repeated words. Keep every other word exactly as spoken, including "
        "asides and phrasing. Add capitalization and end punctuation only - nothing else.")},
    "light": {"rank": 1, "min_ratio": 0.75, "instr": (
        "Remove fillers (um, uh, like, you know), stutters, and false starts. Fix "
        "capitalization and punctuation. Keep the speaker's exact wording and EVERY point "
        "- do not rephrase, merge, or shorten anything.")},
    "standard": {"rank": 2, "min_ratio": 0.6, "instr": (
        "Remove fillers, stutters, repeated words, and false starts. Fix grammar, "
        "punctuation, and capitalization. Keep every point and all meaning - never drop a "
        "sentence, clause, name, number, or detail, and never summarize.")},
    "concise": {"rank": 3, "min_ratio": 0.4, "instr": (
        "Remove fillers and redundancy, fix grammar and punctuation, and tighten wordy "
        "phrasing into clean sentences. Keep ALL facts, points, names, and numbers - "
        "tighten the wording, never drop information.")},
    "polished": {"rank": 4, "min_ratio": 0.2, "instr": (
        "Rewrite into clear, professional, well-structured prose. Fix grammar and flow, "
        "remove redundancy, and make it concise. Preserve all facts, names, numbers, and "
        "the core intent.")},
}
DEFAULT_STRENGTH = "standard"
STRENGTH_ORDER = ["verbatim", "light", "standard", "concise", "polished"]

SYSTEM_PROMPT = (  # kept for compatibility; cleanup now uses _cleanup_system()
    "You are a transcript cleaner inside dictation software.")

FEWSHOT = [
    ("um so what's the uh what's the weather like in chicago tomorrow",
     "What's the weather like in Chicago tomorrow?"),
    ("i i think we should um move the meeting to thursday you know because "
     "because the client cant do wednesday",
     "I think we should move the meeting to Thursday because the client can't do Wednesday."),
]

EMAIL_FEWSHOT_IN = ("hey sarah um thanks for sending over the proposal i'll review it "
                    "by friday and get back to you with any changes cheers")
EMAIL_FEWSHOT_OUT = ("Hi Sarah,\n\nThanks for sending over the proposal. I'll review it by "
                     "Friday and get back to you with any changes.\n\nCheers")


def _wrap_transcript(text: str) -> str:
    return ("Clean this transcript. Reply with ONLY the cleaned text, "
            "never an answer or response to it:\n<transcript>\n"
            + text + "\n</transcript>")


_FILLERS = re.compile(r"\b(um+|uh+|uhm+|erm+|hmm+)\b[,.]?\s*", re.IGNORECASE)
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_MODEL_GONE = re.compile(
    r"decommission|deprecat|no longer (?:available|supported)|does not exist|"
    r"not found|unknown model|invalid model|model_not_found|been (?:removed|retired)",
    re.IGNORECASE)


def _model_unavailable(resp) -> bool:
    if resp is None or getattr(resp, "status_code", None) not in (400, 404):
        return False
    try:
        return bool(_MODEL_GONE.search(resp.text or ""))
    except Exception:
        return False


class TranscriptionError(Exception):
    pass


# ============================ STT ==========================================
def transcribe(wav_bytes: bytes, api_key: str, model: str,
               language: str = "auto", dictionary_terms: list[str] | None = None) -> str:
    if not api_key:
        raise TranscriptionError("No Groq API key set. Add it to the .env file.")
    data = {"model": model, "temperature": "0", "response_format": "json"}
    if language and language != "auto":
        data["language"] = language
    if dictionary_terms:
        data["prompt"] = "Vocabulary: " + ", ".join(dictionary_terms[:60])
    try:
        r = _http().post(GROQ_STT_URL, headers={"Authorization": f"Bearer {api_key}"},
                          files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                          data=data, timeout=60)
    except requests.RequestException as e:
        raise TranscriptionError(f"Could not reach Groq: {e}") from e
    if r.status_code != 200:
        try:
            detail = r.json().get("error", {}).get("message", "")
        except Exception:
            detail = r.text[:200]
        raise TranscriptionError(f"Groq error {r.status_code}: {detail}")
    return (r.json().get("text") or "").strip()


# ====================== custom remote STT ================================
def transcribe_custom(wav_bytes: bytes, url: str, *, timeout: float = 60) -> str:
    """POST raw WAV bytes to a user-configured STT endpoint.

    Wire format:
      POST <url>
      Content-Type: audio/wav
      body: raw WAV bytes
      response JSON: {"text": "..."}  (empty string = valid no-speech)

    Reuses the pooled Session from `_http()` (same as Groq).
    """
    endpoint = (url or "").strip()
    if not endpoint:
        raise TranscriptionError(
            "No custom STT URL set. Add stt_custom_url in Settings or config.json.")
    try:
        r = _http().post(
            endpoint,
            data=wav_bytes,
            headers={"Content-Type": "audio/wav"},
            timeout=timeout,
        )
    except requests.RequestException as e:
        raise TranscriptionError(f"Could not reach custom STT: {e}") from e
    if r.status_code != 200:
        try:
            body = r.json()
            detail = (body.get("error") or body.get("message") or body.get("detail")
                      or str(body))[:200]
        except Exception:
            detail = (r.text or "")[:200]
        raise TranscriptionError(f"Custom STT error {r.status_code}: {detail}")
    try:
        payload = r.json()
    except Exception as e:
        raise TranscriptionError(f"Custom STT returned non-JSON: {e}") from e
    if not isinstance(payload, dict):
        raise TranscriptionError("Custom STT JSON must be an object with a 'text' field")
    # Empty string is valid (no-speech); missing key treated as empty.
    return (payload.get("text") or "").strip()


# ====================== deterministic text steps ===========================
def apply_corrections(text: str, mapping: dict | None) -> str:
    if not mapping:
        return text
    for wrong in sorted(mapping, key=len, reverse=True):
        right = mapping[wrong]
        if not wrong.strip() or not right:
            continue
        text = re.sub(rf"\b{re.escape(wrong)}\b", lambda _m: right, text, flags=re.IGNORECASE)
    return text


# Words that, right before "new line"/"new paragraph", mark it as literal content
# ("draw a new line", "start a new paragraph", "on each new line") rather than a
# spoken formatting command — so we leave those untouched.
_VC_LITERAL_BEFORE = {
    "a", "an", "the", "this", "that", "another", "same", "each", "every",
    "any", "no", "per", "my", "your", "his", "her", "its", "our", "their",
}


def apply_voice_commands(text: str) -> str:
    """Turn spoken "new line"/"new paragraph" into breaks, but not when the phrase
    is clearly literal ("draw a new line") — detected by a preceding determiner."""
    def _convert(pattern, brk, s):
        def repl(m):
            before = s[:m.start()]
            prev = re.search(r"([A-Za-z']+)\s*$", before)
            if prev and prev.group(1).lower() in _VC_LITERAL_BEFORE:
                return m.group(0)  # literal usage — keep the words as spoken
            return brk
        return re.sub(pattern, repl, s, flags=re.IGNORECASE)

    text = _convert(r"[,.]?\s*\bnew paragraph\b[,.]?\s*", "\n\n", text)
    text = _convert(r"[,.]?\s*\bnew line\b[,.]?\s*", "\n", text)
    return text.strip()


def fallback_cleanup(text: str) -> str:
    """Light, dependency-free cleanup. Never drops content - the safety net."""
    text = _FILLERS.sub("", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    if text and text[-1] not in ".!?…:;\n":
        text += "."
    return text


def _strip_llm_wrapping(out: str, original: str) -> str:
    out = _THINK_BLOCK.sub("", out).strip()
    if len(out) > 1 and out[0] in "\"'“" and out[-1] in "\"'”" and original[:1] not in "\"'“":
        out = out[1:-1].strip()
    return out


# ---- answer-leak detection (model replied instead of cleaning) -------------
_ANSWER_PREFIXES = (
    "i'm sorry", "im sorry", "sure", "okay, here", "ok, here", "here's", "here is",
    "here are", "as an ai", "as a language model", "i can help", "i cannot", "i can't",
    "i don't have", "i do not have", "it is currently", "it's currently", "the answer",
    "great question", "certainly", "of course", "unfortunately", "to answer",
    "based on", "according to",
)
_QUESTION_STARTERS = {
    "what", "whats", "why", "how", "when", "where", "who", "whos", "which",
    "can", "could", "would", "will", "should", "shall", "is", "are", "do",
    "does", "did", "am", "was", "were", "have", "has",
}


def _alpha_words(s: str) -> list[str]:
    return re.findall(r"[a-z']+", s.lower())


def looks_like_answer(original: str, out: str) -> bool:
    o_words = _alpha_words(original)
    u_words = _alpha_words(out)
    if not u_words or not o_words:
        return False
    low = out.lower().lstrip(' "\'')
    first_in = o_words[0]
    for p in _ANSWER_PREFIXES:
        if low.startswith(p) and first_in != p.split()[0].strip(",'"):
            return True
    novel = 1.0 - len(set(u_words) & set(o_words)) / len(set(u_words))
    if novel > 0.45:
        return True
    if len(u_words) > 2 * len(o_words) + 8:
        return True
    if ("\n" not in original and first_in in _QUESTION_STARTERS
            and len(o_words) <= 25 and "?" not in out):
        return True
    return False


# ---- anti-omission guard ---------------------------------------------------
def _raw_content_count(raw: str) -> int:
    return len(_alpha_words(_FILLERS.sub("", raw)))


def too_compressed(raw: str, out: str, strength: str) -> bool:
    """True if `out` is shorter than the floor for `strength` -> omitted too much."""
    rc = _raw_content_count(raw)
    if rc < 6:  # too short to judge reliably
        return False
    oc = len(_alpha_words(out))
    floor = STRENGTHS.get(strength, STRENGTHS[DEFAULT_STRENGTH])["min_ratio"]
    return (oc / rc) < floor


_NUM_RE = re.compile(r"\d[\d,.:]*")


def _numbers(s: str) -> set[str]:
    """Distinct numeric tokens, normalized so 4,500 == 4500 and trailing dots drop.
    Colons/decimals are kept (3:30, 2.5 stay distinct)."""
    return {re.sub(r",", "", n).strip(".") for n in _NUM_RE.findall(s)}


def omits_numbers(raw: str, out: str) -> bool:
    """True if a number the speaker said (a date, amount, time, id) is missing from
    the output. The word-count guard can't see digits, so this protects exactly the
    content users most need preserved verbatim."""
    raw_nums = _numbers(raw)
    if not raw_nums:
        return False
    out_nums = _numbers(out)
    return bool(raw_nums - out_nums)


# ====================== provider plumbing ==================================
def _endpoint_for(provider: str, ollama_url: str, api_keys: dict) -> tuple[str, dict]:
    if provider == "groq":
        key = api_keys.get("groq", "")
        if not key:
            raise ValueError("llm_provider is 'groq' but GROQ_API_KEY is empty")
        return GROQ_CHAT_URL, {"Authorization": f"Bearer {key}"}
    if provider == "openrouter":
        key = api_keys.get("openrouter", "")
        if not key:
            raise ValueError("llm_provider is 'openrouter' but OPENROUTER_API_KEY is empty")
        return OPENROUTER_CHAT_URL, {"Authorization": f"Bearer {key}",
                                     "HTTP-Referer": "https://github.com/realvinn/QuietFlow",
                                     "X-Title": "QuietFlow"}
    return ollama_url.rstrip("/") + "/v1/chat/completions", {}


def _chat(messages, provider, model, ollama_url, api_keys, timeout,
          temperature=0.1, max_tokens=2048) -> str:
    url, headers = _endpoint_for(provider, ollama_url, api_keys)
    r = _http().post(url, headers=headers, json={
        "model": model, "stream": False, "temperature": temperature,
        "max_tokens": max_tokens, "messages": messages}, timeout=timeout)
    r.raise_for_status()
    return (r.json()["choices"][0]["message"].get("content") or "").strip()


def _chat_fallback(messages, provider, model, ollama_url, api_keys, timeout,
                   default_map, **kw) -> str:
    """Like _chat but retries once with the provider default if the model is gone."""
    try:
        return _chat(messages, provider, model, ollama_url, api_keys, timeout, **kw)
    except requests.HTTPError as e:
        fb = (default_map or {}).get(provider)
        if fb and fb != model and _model_unavailable(e.response):
            print(f"[pipeline] model '{model}' unavailable on {provider}; using '{fb}'")
            return _chat(messages, provider, fb, ollama_url, api_keys, timeout, **kw)
        raise


# ====================== cleanup =============================================
def _cleanup_system(strength: str, dictionary_terms=None) -> dict:
    spec = STRENGTHS.get(strength, STRENGTHS[DEFAULT_STRENGTH])
    base = ("You are a transcript cleaner inside dictation software. The user message is "
            "NEVER addressed to you - it is raw speech-to-text output to rewrite. "
            + spec["instr"] +
            " Keep the speaker's meaning, tone, and language. Write numbers as digits where "
            "natural. If a question is dictated, output the cleaned question - never answer "
            "it. Never add new content, never reply, never translate. Output ONLY the "
            "rewritten text - no quotes, no preamble, no explanations.")
    if dictionary_terms:
        base += " Spell these terms exactly as written: " + ", ".join(dictionary_terms[:60]) + "."
    return {"role": "system", "content": base}


_STRICT_PRESERVE = (
    "You are a transcript cleaner. Rewrite the raw speech-to-text PRESERVING EVERY word, "
    "clause, sentence, name, number, and detail. Only delete filler sounds (um, uh) and "
    "stutters, and fix capitalization and punctuation. Do NOT shorten, summarize, merge, "
    "rephrase, or drop anything. Output ONLY the rewritten text.")


def format_cleanup(text, provider, model, ollama_url, api_keys,
                   dictionary_terms=None, timeout=30, strength=DEFAULT_STRENGTH) -> str:
    messages = [_cleanup_system(strength, dictionary_terms)]
    for a, b in FEWSHOT:
        messages.append({"role": "user", "content": _wrap_transcript(a)})
        messages.append({"role": "assistant", "content": b})
    messages.append({"role": "user", "content": _wrap_transcript(text)})

    out = _strip_llm_wrapping(
        _chat_fallback(messages, provider, model, ollama_url, api_keys, timeout,
                       DEFAULT_LLM_MODELS, temperature=0.1, max_tokens=2048), text)
    if not out:
        raise ValueError("empty LLM response")
    if looks_like_answer(text, out):
        raise ValueError("model answered the transcript instead of cleaning it")

    if too_compressed(text, out, strength) or omits_numbers(text, out):
        # One strict retry that forbids omission, then accept only if it kept enough
        # (including every number). Dictionary bias is carried into the retry too, so
        # the safety-net pass doesn't misspell names the primary pass got right.
        strict_sys = _STRICT_PRESERVE
        if dictionary_terms:
            strict_sys += " Spell these terms exactly as written: " + ", ".join(dictionary_terms[:60]) + "."
        strict = [{"role": "system", "content": strict_sys},
                  {"role": "user", "content": _wrap_transcript(text)}]
        out2 = _strip_llm_wrapping(
            _chat_fallback(strict, provider, model, ollama_url, api_keys, timeout,
                           DEFAULT_LLM_MODELS, temperature=0.0, max_tokens=2048), text)
        if (out2 and not looks_like_answer(text, out2)
                and not too_compressed(text, out2, "light") and not omits_numbers(text, out2)):
            return out2
        raise ValueError("cleanup omitted too much; falling back to light cleanup")
    return out


# Back-compat wrapper (older callers / tests).
def format_with_llm(text, provider, model, ollama_url, api_keys,
                    dictionary_terms=None, timeout=30, strength=DEFAULT_STRENGTH) -> str:
    return format_cleanup(text, provider, model, ollama_url, api_keys,
                          dictionary_terms, timeout, strength)


# ====================== email ==============================================
def _email_system(user_name: str = "") -> dict:
    if user_name.strip():
        sig = f"Sign off as {user_name.strip()}."
    else:
        sig = "Sign off generically (e.g. 'Best regards') without inventing a name."
    content = (
        "You are turning dictated speech into a clean, ready-to-send email. Reformat the "
        "user's message as an email with a brief greeting, well-structured body, and a "
        "sign-off. Keep ALL of the speaker's points, facts, names, and intent - do NOT "
        "invent details, recipients, or commitments that were not said. Fix grammar, "
        "punctuation, and tone to be clear and professional but natural. If the speaker "
        "named a recipient, greet them; otherwise use a neutral greeting. " + sig +
        " Output ONLY the email text - no subject line unless the speaker dictated one, "
        "no preamble, no explanation.")
    return {"role": "system", "content": content}


def format_email(text, provider, model, ollama_url, api_keys,
                 dictionary_terms=None, timeout=30, user_name="") -> str:
    def _run(msgs, temp):
        return _strip_llm_wrapping(
            _chat_fallback(msgs, provider, model, ollama_url, api_keys, timeout,
                           DEFAULT_LLM_MODELS, temperature=temp, max_tokens=2048), text)

    messages = [_email_system(user_name),
                {"role": "user", "content": EMAIL_FEWSHOT_IN},
                {"role": "assistant", "content": EMAIL_FEWSHOT_OUT}]
    if dictionary_terms:
        messages[0]["content"] += (" Spell these terms exactly: "
                                   + ", ".join(dictionary_terms[:60]) + ".")
    messages.append({"role": "user", "content": text})
    out = _run(messages, 0.3)
    if not out:
        raise ValueError("empty email response")

    # An email legitimately adds a greeting/sign-off, so we don't run the answer-leak
    # heuristic here — but it must not silently drop the speaker's numbers (dates,
    # amounts, times) or collapse the body. If it does, retry once strictly; if that
    # still loses content, raise so process() falls back to safe light cleanup.
    if omits_numbers(text, out) or too_compressed(text, out, "concise"):
        strict = messages + [{"role": "user", "content": (
            "That draft dropped some of what I said. Redo the email keeping EVERY point, "
            "fact, name, and number I stated; do not invent recipients or commitments. "
            "Output ONLY the email.")}]
        out2 = _run(strict, 0.1)
        if out2 and not omits_numbers(text, out2) and not too_compressed(text, out2, "concise"):
            return out2
        raise ValueError("email omitted content; falling back to light cleanup")
    return out


# ====================== answer (+ vision) ==================================
ANSWER_SYSTEM = (
    "You are a helpful assistant answering a spoken question for the user. Answer directly "
    "and concisely in plain text that can be pasted into a document or chat. Do not open "
    "with filler like 'Sure' or 'Great question'. If a screenshot is provided, use it to "
    "ground your answer. Use light markdown (a short list or code block) only when it "
    "genuinely helps.")

# Added to the system prompt only for screenshot questions when highlights are on.
HIGHLIGHT_INSTR = (
    " If the user asks WHERE something is on the screen, or to point at / find / highlight "
    "something, end your answer with one marker per region, each on its own line, in exactly "
    "this form: [[hl x=NN y=NN w=NN h=NN]] where the numbers are integers 0-100 giving the "
    "region's left edge, top edge, width, and height as a PERCENT of the screenshot. Only "
    "emit markers for things actually visible in the screenshot; otherwise emit none.")

# Keep multi-turn asks bounded so follow-ups stay fast on small local models.
MAX_HISTORY_MESSAGES = 12

_HL_RE = re.compile(
    r"\[\[\s*hl[\s,]+x\s*=\s*(\d{1,3})%?[\s,]+y\s*=\s*(\d{1,3})%?"
    r"[\s,]+w\s*=\s*(\d{1,3})%?[\s,]+h\s*=\s*(\d{1,3})%?\s*\]\]",
    re.IGNORECASE)


def extract_highlights(text: str) -> tuple[str, list[tuple[int, int, int, int]]]:
    """Split an answer into (clean_text, [(x, y, w, h) percent regions]).
    Values are clamped to the 0-100 screenshot box; degenerate regions are dropped."""
    regions = []
    for m in _HL_RE.finditer(text or ""):
        x, y, w, h = (min(100, max(0, int(g))) for g in m.groups())
        w = min(w, 100 - x)
        h = min(h, 100 - y)
        if w > 0 and h > 0:
            regions.append((x, y, w, h))
    clean = _HL_RE.sub("", text or "")
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, regions


def build_answer_messages(question: str, image_b64: str | None = None,
                          history: list | None = None, highlight: bool = False) -> list:
    """Pure message builder (works for groq/openrouter/ollama OpenAI-compatible).
    `history` is prior [{"role": "user"/"assistant", "content": str}] turns from
    this conversation; images from earlier turns are never re-sent."""
    system = ANSWER_SYSTEM + (HIGHLIGHT_INSTR if (highlight and image_b64) else "")
    msgs = [{"role": "system", "content": system}]
    for h in (history or [])[-MAX_HISTORY_MESSAGES:]:
        role = h.get("role")
        content = h.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content:
            msgs.append({"role": role, "content": content})
    if image_b64:
        msgs.append({"role": "user", "content": [
            {"type": "text", "text": question or "What's on my screen?"},
            {"type": "image_url",
             "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}]})
    else:
        msgs.append({"role": "user", "content": question})
    return msgs


def resolve_answer_model(provider: str, cfg: dict) -> str | None:
    m = str(cfg.get("answer_model", "auto"))
    if m and m not in ("auto", ""):
        return m
    if provider == "ollama":
        return detect_ollama_model(cfg.get("ollama_url", "http://localhost:11434"), "auto") or "llama3.1"
    return DEFAULT_ANSWER_MODELS.get(provider)


def resolve_vision_model(provider: str, cfg: dict) -> str | None:
    m = str(cfg.get("vision_model", "auto"))
    if m and m not in ("auto", ""):
        return m
    if provider == "ollama":
        return detect_ollama_vision(cfg.get("ollama_url", "http://localhost:11434"))
    return DEFAULT_VISION_MODELS.get(provider)


_VISION_TAG_HINTS = ("vision", "llava", "qwen2.5vl", "qwen2-vl", "moondream", "bakllava",
                     "llama3.2-vision", "minicpm-v")


def detect_ollama_vision(ollama_url: str) -> str | None:
    try:
        r = _http().get(f"{ollama_url.rstrip('/')}/api/tags", timeout=5)
        tags = [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:
        return None
    for t in tags:
        if any(h in t.lower() for h in _VISION_TAG_HINTS):
            return t
    return None


def answer(question: str, cfg: dict, provider: str, api_keys: dict,
           image_b64: str | None = None, timings: dict | None = None,
           history: list | None = None, highlight: bool = False) -> str:
    """Answer a spoken question; attaches a screenshot when image_b64 is given.
    `history` carries earlier turns of the conversation (same-hotkey follow-ups);
    `highlight` lets screen answers include [[hl …]] region markers."""
    if timings is None:
        timings = {}
    ollama_url = cfg.get("ollama_url", "http://localhost:11434")
    timeout = int(cfg.get("llm_timeout_seconds", 30))
    if image_b64:
        model = resolve_vision_model(provider, cfg)
        default_map = DEFAULT_VISION_MODELS
    else:
        model = resolve_answer_model(provider, cfg)
        default_map = DEFAULT_ANSWER_MODELS
    if not model:
        if image_b64:
            raise ValueError(
                f"'{provider}' has no vision model for screen questions. "
                "Set vision_model in Settings, or switch the provider to Ollama "
                "and pull a vision tag (e.g. `ollama pull llama3.2-vision`).")
        raise ValueError(f"no answer model available for provider '{provider}'")
    messages = build_answer_messages(question, image_b64, history, highlight)
    t0 = time.time()
    try:
        out = _chat_fallback(messages, provider, model, ollama_url, api_keys, timeout,
                             default_map, temperature=0.3, max_tokens=1536)
    except requests.HTTPError as e:
        code = getattr(getattr(e, "response", None), "status_code", "?")
        raise ValueError(f"answer model '{model}' unavailable (HTTP {code})") from e
    except requests.RequestException as e:  # connection refused, timeout, DNS, …
        raise ValueError(f"couldn't reach the answer model ({e.__class__.__name__})") from e
    timings["llm"] = round(time.time() - t0, 3)
    timings["llm_used"] = True
    timings["model"] = f"{provider}:{model}"
    out = _THINK_BLOCK.sub("", out).strip()
    if not out:
        raise ValueError("empty answer response")
    return out


# ====================== ollama helpers =====================================
def detect_ollama_model(ollama_url: str, configured: str) -> str | None:
    try:
        r = _http().get(f"{ollama_url}/api/tags", timeout=5)
        tags = [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:
        return None
    if configured and configured not in ("auto", ""):
        return configured
    gemma = [t for t in tags if t.lower().startswith("gemma")]
    if not gemma:
        # any installed chat model is better than nothing for 'auto'
        non_vision = [t for t in tags if not any(h in t.lower() for h in _VISION_TAG_HINTS)]
        return (non_vision or tags or [None])[0]
    for pref in ("26b", "31b", "e4b", "e2b"):
        hit = [t for t in gemma if pref in t.lower()]
        if hit:
            return hit[0]
    return gemma[0]


def warm_ollama(ollama_url: str, model: str, keep_alive: str = "30m") -> bool:
    try:
        _http().post(f"{ollama_url.rstrip('/')}/api/generate",
                      json={"model": model, "prompt": "", "keep_alive": keep_alive}, timeout=180)
        return True
    except Exception:
        return False


# ====================== top-level dictation path ===========================
def process(raw_transcript: str, cfg: dict, provider: str, model: str | None,
            api_keys: dict, dictionary_terms: list[str] | None = None,
            timings: dict | None = None, corrections: dict | None = None,
            *, mode: str = "transcribe", force_raw: bool = False,
            strength: str | None = None) -> str:
    """Post-STT path for the dictation hotkey: voice commands -> cleanup/email
    (or a safe light fallback that never drops content)."""
    if timings is None:
        timings = {}
    text = apply_voice_commands(raw_transcript)
    if not text:
        return ""
    strength = strength or str(cfg.get("cleanup_strength", DEFAULT_STRENGTH))
    ollama_url = cfg.get("ollama_url", "http://localhost:11434")
    timeout = int(cfg.get("llm_timeout_seconds", 30))
    want_llm = bool(cfg.get("format_with_llm", True)) and model and not force_raw

    if want_llm:
        t0 = time.time()
        try:
            if mode == "email":
                out = format_email(text, provider, model, ollama_url, api_keys,
                                   dictionary_terms, timeout, str(cfg.get("user_name", "")))
            else:
                out = format_cleanup(text, provider, model, ollama_url, api_keys,
                                     dictionary_terms, timeout, strength)
            timings["llm"] = round(time.time() - t0, 3)
            timings["llm_used"] = True
            return apply_corrections(out, corrections)
        except Exception as e:
            timings["llm"] = round(time.time() - t0, 3)
            timings["llm_used"] = False
            timings["llm_error"] = str(e)[:120]
            print(f"[pipeline] {mode} via LLM failed ({e}); inserting lightly-cleaned transcript")
    else:
        timings["llm"] = 0.0
        timings["llm_used"] = False
    return apply_corrections(fallback_cleanup(text), corrections)


# ====================== readiness probe =====================================
def check_llm(provider: str, cfg: dict, api_keys: dict, timeout: int = 6):
    """Lightweight 'can we format text right now?' probe. Returns (ok, message).
    Used by the installer self-check and the Settings 'Test local LLM' affordance.
    Never raises."""
    provider = (provider or "").lower()
    try:
        if provider == "ollama":
            url = cfg.get("ollama_url", "http://localhost:11434")
            r = _http().get(f"{url.rstrip('/')}/api/tags", timeout=timeout)
            tags = [m.get("name", "") for m in r.json().get("models", [])]
            if not tags:
                return False, "Ollama is running but no model is pulled (try: ollama pull gemma3:4b)."
            model = detect_ollama_model(url, str(cfg.get("llm_model", "auto")))
            return (bool(model),
                    f"Ollama ready ({model})" if model else "Ollama running but no usable chat model.")
        key = api_keys.get(provider, "")
        if not key:
            return False, f"No API key set for provider '{provider}'."
        return True, f"{provider} key present."
    except Exception as e:  # noqa: BLE001 - readiness probe must never raise
        return False, f"{provider or 'LLM'} not reachable ({type(e).__name__})."
