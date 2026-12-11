#!/usr/bin/env bash
# QuietFlow setup — macOS / Linux. The ONE setup file for this platform.
#
# One entry point: detects the host, sets up an isolated environment, installs
# dependencies, then runs the interactive minimal setup (online vs offline,
# which engine/model) and a self-check that proves the install works.
# Idempotent and re-runnable. The heavy logic lives in app/install.py so it is
# identical to setup.bat (Windows) and unit-tested.
#
# Usage:  ./setup.sh            (interactive)
#         ./setup.sh --yes      (take recommended defaults, no prompts)
set -u
cd "$(dirname "$0")" || exit 1

YES=""
for a in "$@"; do [ "$a" = "--yes" ] || [ "$a" = "-y" ] && YES="--yes"; done

say()  { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Best-effort install of the system libraries pip cannot provide: Tk (the
# Tkinter UI) and PortAudio (microphone capture via sounddevice). Never fatal —
# the self-check reports exactly what is missing if this step is skipped.
install_system_deps() {
  case "$OS" in
    Linux)
      if command -v apt-get >/dev/null 2>&1; then
        say "Installing system libraries (Tk, PortAudio) — may prompt for sudo..."
        sudo apt-get update -y >/dev/null 2>&1 || true
        if sudo apt-get install -y python3-tk python3-venv libportaudio2 >/dev/null 2>&1; then
          say "  system libraries OK"
        else
          say "  could not auto-install; if the self-check flags tkinter/sounddevice, run:"
          say "    sudo apt install python3-tk python3-venv libportaudio2"
        fi
      else
        say "Note: install Tk + PortAudio with your package manager if the self-check"
        say "flags tkinter/sounddevice (e.g. dnf install python3-tkinter portaudio)."
      fi
      ;;
    Darwin)
      if command -v brew >/dev/null 2>&1; then
        say "Ensuring PortAudio + Tk via Homebrew..."
        brew list portaudio >/dev/null 2>&1 || brew install portaudio >/dev/null 2>&1 || true
        brew list python-tk  >/dev/null 2>&1 || brew install python-tk  >/dev/null 2>&1 || true
      else
        say "Note: install Homebrew, then 'brew install portaudio python-tk' if the"
        say "self-check flags sounddevice/tkinter."
      fi
      ;;
  esac
}

OS="$(uname -s 2>/dev/null || echo unknown)"
say "=== QuietFlow install ($OS) ==="

# ---- 1. find a Python 3.10+ interpreter ----------------------------------
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info[:2]>=(3,10) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  fi
done
if [ -z "$PY" ]; then
  say "Could not find Python 3.10+."
  # Work out the exact package-manager command for this box (best effort —
  # covers the common distros/macOS; anything else falls back to the URL).
  PYCMD=""
  case "$OS" in
    Darwin) command -v brew >/dev/null 2>&1 && PYCMD="brew install python";;
    Linux)
      if   command -v apt-get >/dev/null 2>&1; then PYCMD="sudo apt install -y python3 python3-venv python3-pip"
      elif command -v dnf     >/dev/null 2>&1; then PYCMD="sudo dnf install -y python3 python3-pip"
      elif command -v pacman  >/dev/null 2>&1; then PYCMD="sudo pacman -S --noconfirm python"
      elif command -v zypper  >/dev/null 2>&1; then PYCMD="sudo zypper install -y python3 python3-pip"
      fi
      ;;
  esac
  if [ -n "$PYCMD" ]; then
    say "Install it with:  $PYCMD"
  else
    say "Install Python 3.10+ from https://python.org (or your distro's package manager)."
  fi
  # Offer to run it — interactive + opt-in only; --yes/non-interactive never
  # auto-runs a sudo command unattended.
  if [ -n "$PYCMD" ] && [ -z "$YES" ] && [ -t 0 ]; then
    printf '%s' "Run that command now? [y/N] "
    read -r ans 2>/dev/null || ans=""
    case "$ans" in
      y|Y|yes|Yes)
        say "Running: $PYCMD"
        if eval "$PYCMD"; then
          for c in python3 python; do
            if command -v "$c" >/dev/null 2>&1 && \
               "$c" -c 'import sys; raise SystemExit(0 if sys.version_info[:2]>=(3,10) else 1)' 2>/dev/null; then
              PY="$c"; break
            fi
          done
        else
          say "Automatic install failed — run the command above manually."
        fi
        ;;
    esac
  fi
  if [ -z "$PY" ]; then
    say "Re-run ./setup.sh once Python 3.10+ is installed."
    exit 1
  fi
fi
say "Using Python: $($PY -c 'import sys;print(sys.executable+" "+sys.version.split()[0])')"

# ---- 1b. system libraries (Tk + PortAudio) — best effort ------------------
install_system_deps

# ---- 2. create / repair the venv (idempotent) -----------------------------
VENV=".venv"
probe() { [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import requests,numpy,onnxruntime' >/dev/null 2>&1; }
if ! probe; then
  say "Creating virtual environment (.venv)..."
  rm -rf "$VENV"
  "$PY" -m venv "$VENV" || fail "could not create venv (need python3-venv?)"
  "$VENV/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
fi
PYV="$VENV/bin/python"

# ---- 3. dependencies ------------------------------------------------------
say "Installing dependencies (this can take a minute)..."
if ! "$PYV" -m pip install -r requirements.txt; then
  say "WARNING: some dependencies failed to install. Core/offline features may"
  say "still work; the self-check below will tell you exactly what's missing."
fi

# ---- 4. interactive minimal setup + verify-before-download ----------------
"$PYV" -m app.install configure $YES
CONF=$?

# ---- 5. self-check (proves the chosen mode can run) -----------------------
"$PYV" -m app.install selfcheck
CHECK=$?

say ""
if [ "$CHECK" -eq 0 ]; then
  say "Install OK."
  case "$OS" in
    Linux)
      say "  Run the tests:    $PYV -m unittest discover -s tests -t ."
      say "  Heads-up: QuietFlow's GUI + global push-to-talk are Windows-first; on"
      say "  Linux/Wayland global hotkeys aren't available. The environment, tests,"
      say "  and offline transcription libraries are set up here."
      ;;
    Darwin)
      say "  Start QuietFlow:  $PYV main.py"
      say "  (macOS global hotkeys need Accessibility permission and are best-effort;"
      say "   QuietFlow is primarily a Windows app.)"
      ;;
    *)
      say "  Start QuietFlow:  $PYV main.py"
      ;;
  esac
else
  say "Setup finished with issues — see the self-check above. Re-run ./setup.sh to fix."
fi
exit "$CHECK"
