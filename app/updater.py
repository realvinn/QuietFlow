"""Git-based auto-update.

QuietFlow updates by pulling `origin/main` (configurable) into its own working
copy and restarting. Running from a git checkout is what makes this possible —
the launcher (QuietFlow.exe) keeps the source on disk precisely so updates are a
`git pull` away rather than a full rebuild.

Everything here is best-effort and silent on failure: no git, no network, or a
dirty working tree just means "no update this time", never a crash. All app
interaction goes through two callbacks supplied by main:

    notify(message: str, ok: bool)      -> show a tray/overlay toast
    request_restart()                   -> exit cleanly so a fresh copy starts
"""
import subprocess
import sys
import threading
import time

from .runtime import APP_ROOT
from .version import __version__

# Hide the console window git would otherwise flash on Windows.
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _git(args, timeout=60):
    """Run `git <args>` in the repo root. Returns (returncode, combined_output)."""
    try:
        p = subprocess.run(
            ["git", *args],
            cwd=str(APP_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, "git not installed"
    except Exception as e:  # timeout, permission, etc.
        return 1, str(e)


def git_available() -> bool:
    return _git(["--version"], timeout=10)[0] == 0


def is_repo() -> bool:
    return (APP_ROOT / ".git").exists() and _git(["rev-parse", "--git-dir"], timeout=10)[0] == 0


def local_commit() -> str:
    code, out = _git(["rev-parse", "--short", "HEAD"], timeout=10)
    return out.strip() if code == 0 else ""


def working_tree_dirty() -> bool:
    code, out = _git(["status", "--porcelain"], timeout=15)
    return code == 0 and bool(out.strip())


def current_version() -> str:
    """e.g. '1.1.0 (a27c197)' — version string plus the live commit when known."""
    commit = local_commit() if is_repo() else ""
    return f"{__version__} ({commit})" if commit else __version__


def check_for_updates(branch: str = "main") -> dict:
    """Fetch and compare. Returns {available, behind, local, remote, reason}."""
    if not git_available():
        return {"available": False, "reason": "git not installed"}
    if not is_repo():
        return {"available": False, "reason": "not a git checkout"}

    if _git(["fetch", "--quiet", "origin", branch], timeout=60)[0] != 0:
        return {"available": False, "reason": "couldn't reach GitHub"}

    local = local_commit()
    rcode, rout = _git(["rev-parse", "--short", f"origin/{branch}"], timeout=10)
    remote = rout.strip() if rcode == 0 else ""
    ccode, cout = _git(["rev-list", "--count", f"HEAD..origin/{branch}"], timeout=15)
    behind = int(cout.strip()) if ccode == 0 and cout.strip().isdigit() else 0

    return {
        "available": behind > 0,
        "behind": behind,
        "local": local,
        "remote": remote,
        "reason": "" if behind > 0 else "up to date",
    }


def pull(branch: str = "main") -> tuple[bool, str]:
    """Fast-forward to origin/branch. Refuses to clobber local edits."""
    if working_tree_dirty():
        return False, "local changes present — not overwriting them"
    code, out = _git(["pull", "--ff-only", "origin", branch], timeout=120)
    if code != 0:
        last = (out.strip().splitlines() or ["git pull failed"])[-1]
        return False, last[:120]
    return True, "updated"


def apply_update_and_restart(branch, notify, request_restart) -> bool:
    ok, msg = pull(branch)
    if not ok:
        notify(f"Update skipped: {msg}", False)
        return False
    notify("Update installed — restarting…", True)
    time.sleep(1.0)  # let the toast render before we tear down
    request_restart()
    return True


def check_now(cfg, notify, request_restart):
    """Manual 'Check for updates' from the tray."""
    if cfg.get("offline_mode") and not cfg.get("offline_cloud_fallback"):
        notify("Updates paused — offline mode is on", True)
        return
    branch = str(cfg.get("update_branch", "main"))
    notify("Checking for updates…", True)
    info = check_for_updates(branch)
    if info.get("available"):
        n = info.get("behind", 0)
        notify(f"Update found ({n} commit{'s' if n != 1 else ''}) — installing…", True)
        apply_update_and_restart(branch, notify, request_restart)
    else:
        reason = info.get("reason") or "up to date"
        nice = "You're up to date" if reason == "up to date" else f"No update: {reason}"
        notify(nice, True)


def start_update_loop(cfg, notify, request_restart):
    """Background poller. Honours auto_update + update_check_minutes in config.

    Offline mode wins: when ``offline_mode`` is on, the loop never starts, so a
    fully-local install makes no network calls — matching the documented
    "never calls the cloud" guarantee. ``offline_cloud_fallback`` is the single
    opt-in that lets an otherwise-offline user re-enable network behaviour.
    """
    if cfg.get("offline_mode") and not cfg.get("offline_cloud_fallback"):
        print("[updater] offline mode — auto-update disabled (no network)")
        return
    if not cfg.get("auto_update", True):
        print("[updater] auto-update disabled in config")
        return
    minutes = int(cfg.get("update_check_minutes", 60))
    if minutes <= 0:
        return
    branch = str(cfg.get("update_branch", "main"))

    def loop():
        time.sleep(90)  # don't compete with startup work
        while True:
            try:
                info = check_for_updates(branch)
                if info.get("available"):
                    print(f"[updater] {info.get('behind')} commit(s) behind origin/{branch} — updating")
                    if apply_update_and_restart(branch, notify, request_restart):
                        return  # process is on its way out
            except Exception as e:
                print(f"[updater] check failed: {e}")
            time.sleep(minutes * 60)

    threading.Thread(target=loop, daemon=True, name="quietflow-updater").start()
    print(f"[updater] watching origin/{branch} every {minutes} min (current {current_version()})")
