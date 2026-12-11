"""Config file, API key and endpoint choice.

The config lives in %APPDATA%\\SQF\\config.json (override the folder with SQF_HOME). Only keys listed in DEFAULTS are read;
anything else in the file is ignored. The API key is never logged and is only ever sent over wss://.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("sqf.config")

MODES = ("stream", "chunk")
GESTURES = ("hold", "toggle")

DEFAULTS = {
    # "stream": type words live as they are spoken. "chunk": type each phrase once it is finished (most accurate).
    "mode": "stream",
    # STOCR /stream servers, tried in order; the first that answers wins. Private (ws://) ones need no key. A failed one
    # is skipped for 60 s. Empty until you add one: python -m sqf --set-server URL (or see config.example.json).
    "endpoints": [],
    "key": "",            # API key for wss:// endpoints (or set SQF_KEY, or point key_file at a file holding it)
    "key_file": "",
    "hotkey": ["ctrl", "windows"],        # start/stop dictation
    "mode_hotkey": ["alt", "windows"],    # switch stream <-> chunk
    "gesture_stream": "toggle",           # tap to start, tap to stop: no key is held while words are typed
    "gesture_chunk": "hold",              # hold to talk (double-tap to lock hands-free), release to insert
    "double_tap_seconds": 0.4,
    "tap_max_seconds": 0.35,
    "input_device": None,                 # None = system default; an index, or part of a device name
    "pill": "idle",                       # "idle" = always-visible chip, "active" = only while dictating, "off"
    "pill_position": "bottom-center",
    "smart_space_seconds": 20,            # a new dictation within this long of the last gets a leading space
    "agreement": 2,                       # stream mode: partials a word must survive before it is typed
    "holdback": 1,                        # stream mode: newest words never typed early
    "finish_grace_seconds": 20,           # after you stop, how long to wait for the last words (incl. reconnects)
    "skip_password_fields": True,
}


def home_dir() -> Path:
    base = os.environ.get("SQF_HOME")
    if base:
        return Path(base)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SQF"
    return Path(os.environ.get("APPDATA") or Path.home()) / "SQF"


def config_path() -> Path:
    return home_dir() / "config.json"


def _is_url(u) -> bool:
    return isinstance(u, str) and (u.startswith("ws://") or u.startswith("wss://"))


def normalize(cfg: dict) -> dict:
    """Replace any invalid value with its default (and say so) instead of failing at the first dictation."""
    d = DEFAULTS
    if cfg.get("mode") not in MODES:
        log.warning("config: mode must be one of %s; using %r", MODES, d["mode"])
        cfg["mode"] = d["mode"]
    for g in ("gesture_stream", "gesture_chunk"):
        if cfg.get(g) not in GESTURES:
            log.warning("config: %s must be one of %s; using %r", g, GESTURES, d[g])
            cfg[g] = d[g]
    for k in ("hotkey", "mode_hotkey"):
        v = cfg.get(k)
        if not (isinstance(v, list) and v and all(isinstance(x, str) and x for x in v)):
            log.warning("config: %s must be a list of key names; using %r", k, d[k])
            cfg[k] = list(d[k])
    for k in ("double_tap_seconds", "tap_max_seconds", "smart_space_seconds", "finish_grace_seconds"):
        v = cfg.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            log.warning("config: %s must be a number >= 0; using %r", k, d[k])
            cfg[k] = d[k]
    for k, lo, hi in (("agreement", 1, 4), ("holdback", 0, 3)):
        v = cfg.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            log.warning("config: %s must be an integer %d-%d; using %r", k, lo, hi, d[k])
            cfg[k] = d[k]
    if cfg.get("pill") not in ("idle", "active", "off"):
        cfg["pill"] = d["pill"]
    eps = []
    for i, e in enumerate(cfg.get("endpoints") or []):
        if isinstance(e, dict) and _is_url(e.get("url")):
            eps.append(e)
        else:
            log.warning("config: endpoint #%d needs a ws:// or wss:// url; ignored", i + 1)
    cfg["endpoints"] = eps                      # an empty list stays empty: there is no built-in server to fall back to
    return cfg


def no_server_message(path: Path | None = None) -> str:
    """The one message shown everywhere (app start, --selftest, --file) when no server is configured."""
    path = path or config_path()
    return ("No speech server is set up yet. SQF needs a STOCR server: add it to the \"endpoints\" list in\n"
            f"  {path}\n"
            "(see config.example.json), or run one of:\n"
            "  python -m sqf --set-server ws://HOST:17892/stream    (on your LAN, no key needed)\n"
            "  python -m sqf --set-server wss://HOST/stream         (over the internet, then: python -m sqf --set-key)")


def check_server_url(url) -> str:
    """An empty string when `url` can be used as an endpoint, else what is wrong with it."""
    if not _is_url(url):
        return "the URL must start with ws:// (LAN, no key) or wss:// (needs a key)"
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    if not host:
        return "the URL has no host name"
    if any(c.isspace() for c in url):
        return "the URL must not contain spaces"
    return ""


def add_endpoint(cfg: dict, url: str) -> dict | None:
    """Append `url` to cfg["endpoints"] (in place). Returns the new entry, or None if that URL is already there.
    Raises ValueError for a URL that is not ws:// or wss://."""
    url = url.strip()
    problem = check_server_url(url)
    if problem:
        raise ValueError(problem)
    eps = cfg.setdefault("endpoints", [])
    if any(e.get("url") == url for e in eps):
        return None
    secure = url.startswith("wss://")
    base = "public" if secure else "lan"
    names = {e.get("name") for e in eps}
    name, n = base, 2
    while name in names:
        name, n = f"{base}{n}", n + 1
    entry = {"name": name, "url": url, "timeout": 8.0 if secure else 0.8}
    eps.append(entry)
    return entry


def load(path: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    path = path or config_path()
    try:
        user = json.loads(path.read_text(encoding="utf-8-sig"))      # utf-8-sig: Notepad likes to add a BOM
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        log.warning("config: could not read %s (%s); using defaults", path, e)
        user = {}
    if isinstance(user, dict):
        cfg.update({k: v for k, v in user.items() if k in DEFAULTS})
    return normalize(cfg)


def save(cfg: dict, path: Path | None = None) -> Path:
    """Write the config atomically. Only DEFAULTS keys are stored."""
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: cfg[k] for k in DEFAULTS if k in cfg}, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def resolve_key(cfg: dict, environ=None) -> str:
    """SQF_KEY wins, then the file named by key_file, then the key in the config, then the STOCR gateway's own key file
    (so the PC that hosts the gateway needs no setup). "" when there is none."""
    environ = os.environ if environ is None else environ
    k = (environ.get("SQF_KEY") or "").strip()
    if k:
        return k
    kf = cfg.get("key_file")
    if kf:
        try:
            with open(os.path.expandvars(os.path.expanduser(kf)), encoding="ascii", errors="ignore") as f:
                k = f.readline().strip()
            if k:
                return k
        except OSError as e:
            log.warning("config: key_file unreadable (%s)", e.__class__.__name__)
    k = str(cfg.get("key") or "").strip()
    if k:
        return k
    # Pre-configured: on the PC that runs the STOCR gateway its key file is found without any setup.
    for cand in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "stocr-gateway", "api-key.txt"),):
        try:
            with open(cand, encoding="ascii", errors="ignore") as f:
                k = f.readline().strip()
            if k:
                return k
        except OSError:
            pass
    return ""


@dataclass
class Endpoint:
    name: str
    url: str
    timeout: float = 5.0

    @property
    def secure(self) -> bool:
        return self.url.startswith("wss://")

    def headers(self, key: str):
        """The key goes in a header (never the URL, which proxies log), and only over TLS."""
        return {"Authorization": f"Bearer {key}"} if (key and self.secure) else None


class EndpointList:
    """Config order, except an endpoint that just failed sits at the back for COOLDOWN seconds. Away from home that
    costs one short LAN timeout a minute instead of one on every dictation."""

    COOLDOWN = 60.0

    def __init__(self, items, clock=time.monotonic):
        self.items = [Endpoint(str(e.get("name") or f"ep{i + 1}"), e["url"], float(e.get("timeout", 5.0)))
                      for i, e in enumerate(items)]
        self._skip_until: dict[str, float] = {}
        self._clock = clock
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self.items)

    @classmethod
    def single(cls, url: str, timeout: float = 8.0):
        return cls([{"name": "custom", "url": url, "timeout": timeout}])

    def order(self) -> list[Endpoint]:
        with self._lock:
            now = self._clock()
            up = [e for e in self.items if self._skip_until.get(e.name, 0.0) <= now]
            down = [e for e in self.items if e not in up]
            return up + down

    def ok(self, ep: Endpoint) -> None:
        with self._lock:
            self._skip_until.pop(ep.name, None)

    def failed(self, ep: Endpoint) -> None:
        with self._lock:
            self._skip_until[ep.name] = self._clock() + self.COOLDOWN
