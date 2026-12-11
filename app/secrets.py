"""Cross-machine API-key sync, backed by a private GitHub gist.

The problem this solves: you clone QuietFlow onto a second laptop and it has no
keys, so nothing works until you go dig one out of the Groq console again.

GitHub *Actions* secrets cannot solve it — they are write-only by design, and a
plain `git clone` can never read them back. What does work is a **secret gist**
(private, visible only to you) reached through the `gh` CLI you are already
signed into. No token is stored by QuietFlow: every call borrows `gh`'s own
credentials, so revoking `gh` revokes this.

    machine A:  Settings ▸ "Sync keys to my account"  ->  push()  ->  private gist
    machine B:  first run                             <-  pull()  <-  private gist

The gist is found by its description, so a fresh machine needs no ID pasted
anywhere — `gh auth login` is the entire setup step.

Rules this module holds itself to:
  * Never raises. No `gh`, no network, or no gist just means "no sync this time".
  * Never logs a key value — see `redact()`. Errors quote status, never content.
  * Local `.env` always wins; the gist only fills in blanks, so a machine-specific
    key you deliberately set is never silently overwritten.
  * Honors `offline_mode`: a user who asked for zero network calls gets zero.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import ENV_PATH

# Hide the console window `gh` would otherwise flash when running under pythonw.
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# The keys QuietFlow syncs. Anything else in your .env stays local to the machine.
MANAGED_KEYS = ("GROQ_API_KEY", "OPENROUTER_API_KEY")


def required_keys(cfg: dict) -> list:
    """The managed keys this configuration actually needs to work.

    Distinguishing "needed" from "merely known" is what keeps startup free: an
    empty OPENROUTER_API_KEY is the normal state for almost everyone, and treating
    it as missing would send every single launch out to the network looking for a
    key the user will never use.
    """
    if cfg.get("offline_mode"):
        return []                       # local STT + local LLM: no cloud key at all
    needed = ["GROQ_API_KEY"]           # cloud STT, and the default cloud LLM
    if str(cfg.get("llm_provider", "")).lower() == "openrouter":
        needed.append("OPENROUTER_API_KEY")
    return needed

# How the gist identifies itself. Discovery is an exact string match, so this stays
# pure ASCII on purpose: a smart dash that survives one shell but not another would
# silently break find_gist() on a fresh machine. Changing it orphans existing gists.
GIST_DESCRIPTION = "QuietFlow secrets (managed) - do not delete"
GIST_FILENAME = "quietflow.env"

_GIST_HEADER = (
    "# QuietFlow managed secrets. Synced across your machines via `gh`.\n"
    "# This gist is SECRET (only you can see it) but not encrypted — anyone who\n"
    "# gets your GitHub account gets these keys. Rotate at console.groq.com/keys.\n"
)


def redact(value: str) -> str:
    """A key rendered safe to print: 'gsk_...a1b2 (56 chars)'. Never the key itself.

    ASCII only: this lands in log files that Windows opens as cp1252, where a
    Unicode ellipsis renders as a replacement char and makes logs unreadable.
    """
    v = (value or "").strip()
    if not v:
        return "(empty)"
    if len(v) <= 8:
        return f"(set, {len(v)} chars)"
    return f"{v[:4]}...{v[-4:]} ({len(v)} chars)"


# ───────────────────────────── gh plumbing ─────────────────────────────

def _gh(args, timeout=30, stdin: str | None = None):
    """Run `gh <args>`. Returns (returncode, stdout, stderr). Never raises."""
    try:
        p = subprocess.run(
            ["gh", *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except FileNotFoundError:
        return 127, "", "gh (GitHub CLI) is not installed"
    except Exception as e:  # timeout, permission, decode…
        return 1, "", str(e)


def gh_available() -> bool:
    """True when the GitHub CLI is installed AND signed in."""
    return _gh(["auth", "status"], timeout=15)[0] == 0


def gh_account() -> str:
    """The logged-in GitHub login, or "" if unavailable. Handy for the UI."""
    code, out, _ = _gh(["api", "user", "--jq", ".login"], timeout=15)
    return out.strip() if code == 0 else ""


def gh_can_gist() -> bool:
    """True when gh's active token carries the 'gist' scope (not granted by default).

    Read from the API response headers rather than `gh auth status`, for two
    reasons: status prints to stdout (not stderr, as you might assume), and on a
    machine with several signed-in accounts it lists *every* account's scopes --
    so a match there could easily belong to an account we are not using. The
    X-Oauth-Scopes header describes exactly the token that would make the call.
    """
    code, out, _ = _gh(["api", "-i", "user"], timeout=15)
    if code != 0:
        return False
    for line in out.splitlines():
        if line.lower().startswith("x-oauth-scopes:"):
            scopes = {s.strip() for s in line.partition(":")[2].split(",")}
            return "gist" in scopes
    return False


# ───────────────────────────── env parsing ─────────────────────────────

def parse_env(text: str) -> dict:
    """Parse KEY=VALUE lines. Tolerates comments, blanks, `export `, and quotes."""
    out = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            out[key] = val
    return out


def _render_env(keys: dict) -> str:
    body = "".join(f"{k}={keys.get(k, '')}\n" for k in MANAGED_KEYS if keys.get(k))
    return _GIST_HEADER + "\n" + body


def current_env_keys() -> dict:
    """The managed keys as they are live in this process, keyed by env-var name.

    Distinct from config.api_keys(), which is keyed by provider ("groq") for the
    HTTP layer. push() needs the env-var spelling that a .env file uses.
    """
    return {k: (os.environ.get(k) or "").strip() for k in MANAGED_KEYS}


def local_keys() -> dict:
    """The managed keys currently in the local .env (values may be empty).

    Shares _read_env_bytes so a cp1252-saved .env reports its keys instead of
    looking empty, which would have made the UI claim "not set" for a key that
    is right there in the file.
    """
    read = _read_env_bytes()
    if read is None:
        return {}
    parsed = parse_env(read[0])
    return {k: parsed.get(k, "") for k in MANAGED_KEYS}


# `KEY=`, `  KEY =`, `export KEY=` — captures the prefix so it survives a rewrite.
_ASSIGN_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _read_env_bytes(path=None) -> tuple[str, str] | None:
    """(text, newline) for the existing .env, or None if it exists but is unreadable.

    Decoding is tried utf-8-sig (which also strips a BOM) then latin-1, which
    cannot fail and round-trips every byte. This matters: a single non-UTF-8 byte
    — an accented character an editor saved as cp1252 — used to make the read
    raise, and the old code treated that as "no file", so the rewrite DELETED
    every unrelated line, including the user's other API keys, and still returned
    True. Returning None instead lets the caller refuse to write.
    """
    if not ENV_PATH.exists():
        return "", "\n"
    try:
        raw = ENV_PATH.read_bytes()
    except Exception:
        return None
    newline = "\r\n" if b"\r\n" in raw else "\n"
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return raw.decode(enc), newline
        except UnicodeDecodeError:
            continue
    return None


def write_local_keys(keys: dict, path=None) -> bool:
    """Merge `keys` into the local .env, preserving comments and unmanaged lines.

    Only non-empty values are written, so a blank never clobbers a working key.
    Refuses to write at all if the existing file cannot be read, because a
    partial rewrite of a secrets file loses credentials that may not exist
    anywhere else.
    """
    updates = {k: v for k, v in keys.items() if k in MANAGED_KEYS and (v or "").strip()}
    if not updates:
        return False

    path = path or ENV_PATH
    read = _read_env_bytes(path)
    if read is None:
        print("[secrets] .env exists but could not be read; refusing to overwrite it",
              file=sys.stderr)
        return False
    existing, newline = read

    lines = existing.splitlines()
    seen = set()
    for i, raw in enumerate(lines):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = _ASSIGN_RE.match(raw)
        if not m:
            continue
        prefix, key = m.group(1), m.group(2)
        if key in updates and key not in seen:
            # Keep `export ` and the original indentation: dropping them changes
            # how the file behaves when it is sourced by a shell.
            lines[i] = f"{prefix}{key}={updates[key]}"
            seen.add(key)
        elif key in updates:
            lines[i] = None          # duplicate assignment: drop the stale one
    lines = [ln for ln in lines if ln is not None]
    for key, val in updates.items():
        if key not in seen:
            lines.append(f"{key}={val}")

    try:
        ENV_PATH.write_text(newline.join(lines).rstrip("\r\n") + newline,
                            encoding="utf-8", newline="")
    except Exception as e:
        print(f"[secrets] could not write .env ({e})", file=sys.stderr)
        return False
    _restrict_permissions(ENV_PATH)
    return True


def _restrict_permissions(path: Path) -> None:
    """Best-effort 'only I can read this' on the .env we just wrote."""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{_win_user()}:F"],
                # Short: this runs on the startup path, and a slow icacls must not
                # stack on top of the sync budget. Permissions are best-effort anyway.
                capture_output=True, timeout=5, creationflags=_NO_WINDOW,
            )
        else:
            path.chmod(0o600)
    except Exception:
        pass  # a readable .env is still better than a missing one


def _win_user() -> str:
    return os.environ.get("USERNAME", "") or "%USERNAME%"


# ───────────────────────────── gist operations ─────────────────────────────

def _find_gist_cmd():
    """The `gh` argv that lists IDs of gists matching our description."""
    return ["api", "gists", "--paginate", "--jq",
            f'.[] | select(.description == "{GIST_DESCRIPTION}") | .id']


def _read_gist_cmd(gid):
    return ["api", f"gists/{gid}", "--jq", f'.files["{GIST_FILENAME}"].content']


def find_gist(gh=_gh) -> str | None:
    """The ID of this account's QuietFlow secrets gist, or None.

    Discovery by description is what makes a fresh laptop zero-touch: nothing to
    paste, nothing to remember. `gh api --paginate` walks every page, so it still
    finds the gist on an account with hundreds of them.
    """
    code, out, _ = gh(_find_gist_cmd(), timeout=45)
    if code != 0:
        return None
    ids = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return ids[0] if ids else None


def pull(gist_id: str | None = None, gh=_gh) -> dict:
    """Fetch the managed keys from the gist. Returns {} on any failure."""
    gid = gist_id or find_gist(gh=gh)
    if not gid:
        return {}
    code, out, _ = gh(_read_gist_cmd(gid), timeout=30)
    if code != 0 or not out.strip() or out.strip() == "null":
        return {}
    parsed = parse_env(out)
    return {k: v for k, v in parsed.items() if k in MANAGED_KEYS and v}


def push(keys: dict, gist_id: str | None = None, gh=_gh) -> tuple[str | None, str]:
    """Create or update the private gist. Returns (gist_id, human message).

    Writes to the user's GitHub account, so this is only ever called from an
    explicit user action -- never automatically at startup.
    """
    payload_keys = {k: v for k, v in keys.items() if k in MANAGED_KEYS and (v or "").strip()}
    if not payload_keys:
        return None, "No keys to sync - set a key first."
    content = _render_env(payload_keys)

    gid = gist_id
    if not gid:
        # "no gist exists" and "I could not check" are NOT the same thing. Treating
        # a transient network failure as the former created a SECOND secret gist,
        # after which find_gist() would start returning whichever came back first
        # and pushes would silently land in different places on different machines.
        code, out, err = gh(_find_gist_cmd(), timeout=45)
        if code != 0:
            return None, f"Could not check for an existing gist ({err.strip()[:100]})"
        ids = [ln.strip() for ln in out.splitlines() if ln.strip()]
        gid = ids[0] if ids else None

    if gid:
        body = json.dumps({"files": {GIST_FILENAME: {"content": content}}})
        code, _, err = gh(["api", f"gists/{gid}", "-X", "PATCH", "--input", "-"],
                          timeout=30, stdin=body)
        if code != 0:
            return None, f"Could not update the gist ({err.strip()[:120]})"
        return gid, f"Updated your private gist with {len(payload_keys)} key(s)."

    body = json.dumps({
        "description": GIST_DESCRIPTION,
        "public": False,                      # secret gist - only you can see it
        "files": {GIST_FILENAME: {"content": content}},
    })
    code, out, err = gh(["api", "gists", "-X", "POST", "--input", "-"],
                        timeout=30, stdin=body)
    if code != 0:
        return None, f"Could not create the gist ({err.strip()[:120]})"
    try:
        gid = json.loads(out).get("id")
    except Exception:
        gid = None
    if not gid:
        return None, "GitHub accepted the gist but returned no ID."
    return gid, f"Created a private gist with {len(payload_keys)} key(s)."


# ───────────────────────────── the boot hook ─────────────────────────────

def sync_into_env(cfg: dict | None = None, force: bool = False,
                  budget_seconds: float = 12.0, gh=_gh,
                  env: dict | None = None, write: bool = True) -> tuple[bool, str]:
    """Fill missing keys from the gist. Returns (changed, human message).

    Called once at startup, *after* .env is loaded. The fast path -- every key
    already present -- costs nothing and touches no network, so the only machine
    that ever pays for a round trip is one that genuinely has no key yet.

    `budget_seconds` caps the WHOLE operation, not each call. Startup runs on this
    path, and three sub-calls at their own generous timeouts could otherwise stall
    the app for a minute and a half on a flaky network. When the budget runs out we
    give up quietly and let the setup wizard ask the human instead.

    `gh`, `env` and `write` exist so the tests can drive every branch without a
    GitHub account, a network, or touching the real .env.
    """
    cfg = cfg if cfg is not None else {}
    environ = env if env is not None else os.environ
    if cfg.get("offline_mode") and not force:
        return False, "Offline mode - key sync skipped."
    if not cfg.get("secrets_sync", True) and not force:
        return False, "Key sync is turned off."

    missing = [k for k in required_keys(cfg) if not (environ.get(k) or "").strip()]
    if not missing and not force:
        return False, "All keys already present."

    deadline = time.monotonic() + max(1.0, budget_seconds)

    def left(default):
        return min(default, max(0.0, deadline - time.monotonic()))

    if left(1.0) <= 0 or gh(["auth", "status"], timeout=left(10))[0] != 0:
        return False, "GitHub CLI not signed in - run: gh auth login"

    gid = cfg.get("secrets_gist_id") or None
    if not gid:
        remaining = left(30)
        if remaining <= 0:
            return False, "Timed out looking for your synced keys."
        code, out, _ = gh(_find_gist_cmd(), timeout=remaining)
        ids = [ln.strip() for ln in out.splitlines() if ln.strip()] if code == 0 else []
        gid = ids[0] if ids else None
    if not gid:
        return False, "No synced keys found on your GitHub account yet."

    remaining = left(20)
    if remaining <= 0:
        return False, "Timed out fetching your synced keys."
    code, out, _ = gh(_read_gist_cmd(gid), timeout=remaining)
    fetched = {}
    if code == 0 and out.strip() and out.strip() != "null":
        fetched = {k: v for k, v in parse_env(out).items() if k in MANAGED_KEYS and v}
    if not fetched:
        return False, "No synced keys found on your GitHub account yet."

    # Remember the gist so later runs skip the (paginated, slowest) discovery call.
    cfg["secrets_gist_id"] = gid

    applied = {}
    for key, val in fetched.items():
        # Local wins: only fill a genuine blank, unless explicitly forced.
        if force or not (environ.get(key) or "").strip():
            environ[key] = val
            applied[key] = val
    if not applied:
        return False, "All keys already present."

    if write:
        write_local_keys(applied)
    names = ", ".join(sorted(applied))
    return True, f"Pulled {len(applied)} key(s) from your GitHub account: {names}"


# ───────────────────────────── CLI (setup.bat keys) ─────────────────────────────

def _cli(argv) -> int:
    from . import config as _cfg

    cmd = (argv[0] if argv else "status").lower().lstrip("-")
    _cfg.load_env()
    cfg = _cfg.load_config()

    if cmd in ("status", ""):
        print("QuietFlow key sync")
        print(f"  GitHub CLI     : {'signed in as ' + (gh_account() or '?') if gh_available() else 'NOT signed in (run: gh auth login)'}")
        print(f"  'gist' scope   : {'yes' if gh_can_gist() else 'NO (run: gh auth refresh -h github.com -s gist)'}")
        gid = cfg.get("secrets_gist_id") or find_gist()
        print(f"  Synced gist    : {gid or 'none yet (run: setup.bat keys push)'}")
        for key, val in current_env_keys().items():
            print(f"  {key:<19}: {redact(val)}")
        print("\n  setup.bat keys push   upload this machine's keys")
        print("  setup.bat keys pull   fetch keys onto this machine")
        return 0

    if cmd == "push":
        if not gh_can_gist():
            print("The GitHub CLI needs the 'gist' scope.")
            print("Run:  gh auth refresh -h github.com -s gist")
            return 1
        keys = {k: v for k, v in current_env_keys().items() if v}
        gid, msg = push(keys, cfg.get("secrets_gist_id") or None)
        print(msg)
        if gid:
            cfg["secrets_gist_id"] = gid
            _cfg.save_config(cfg)
        return 0 if gid else 1

    if cmd == "pull":
        changed, msg = sync_into_env(cfg, force=True, budget_seconds=60)
        print(msg)
        if changed:
            _cfg.save_config(cfg)
        return 0 if changed else 1

    print(f"Unknown command '{cmd}'. Use: status | push | pull")
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
