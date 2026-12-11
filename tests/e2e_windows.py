"""End-to-end on Windows with everything real except the microphone: the real SQF app (hotkeys, session, typist, pill)
in a subprocess, the real STT server, and a probe window that has the foreground and receives the typed text.
The "microphone" plays a LibriSpeech clip (SQF_TEST_WAV). Hotkeys are F23+F24 (hold) and F21+F22 (switch mode): keys
no application uses, sent with keybd_event. Skips (types nothing) if the probe window cannot get the foreground.

  python -m tests.e2e_windows [--url ws://192.168.1.50:17892/stream] [--key-env SQF_KEY] [--clip-seconds 12]

Without --url it uses the first endpoint of your own SQF config (python -m sqf --set-server URL), and for a wss://
one the key your config resolves to (unless --key-env names another variable).
"""
import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tkinter as tk
import wave
from pathlib import Path

LAB = Path(r"F:\Code\Personal\stocr-lab\testdata\stt")
K = ctypes.windll.user32.keybd_event
F21, F22, F23, F24 = 0x84, 0x85, 0x86, 0x87


def words(t):
    return re.sub(r"[^a-z0-9' ]+", " ", t.lower().replace("\u2019", "'")).split()


def wer(ref, hyp):
    a, b = words(ref), words(hyp)
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return 100.0 * prev[-1] / max(1, len(a))


def pick_clip(max_s):
    refs = json.load(open(LAB / "refs.json", encoding="utf-8"))
    for name in ("libri_clean", "libri_other"):
        for cid, text in refs.get(name, {}).items():
            p = LAB / name / f"{cid}.wav"
            if p.exists():
                with wave.open(str(p)) as w:
                    d = w.getnframes() / w.getframerate()
                    if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2) and 7 <= d <= max_s:
                        return p, text, d
    raise SystemExit("no suitable clip")


def chord(down, hold_s):
    for vk in down:
        K(vk, 0, 0, 0)
    time.sleep(hold_s)
    for vk in reversed(down):
        K(vk, 0, 2, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="ws:// or wss:// .../stream (default: the first endpoint in your SQF config)")
    ap.add_argument("--key-env", default="")
    ap.add_argument("--clip-seconds", type=float, default=14)
    a = ap.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from sqf import config as cfgmod
    user_cfg = cfgmod.load()                              # read before SQF_HOME is pointed at the temp folder below
    if not a.url:
        if not user_cfg["endpoints"]:
            print("No --url given and none in your SQF config.\n" + cfgmod.no_server_message())
            return 2
        a.url = user_cfg["endpoints"][0]["url"]
    elif cfgmod.check_server_url(a.url):
        ap.error(f"--url: {cfgmod.check_server_url(a.url)}")
    user_key = cfgmod.resolve_key(user_cfg)
    clip, ref, dur = pick_clip(a.clip_seconds)
    home = Path(tempfile.mkdtemp(prefix="sqf-e2e-"))
    cfg = {"mode": "stream", "hotkey": ["f23", "f24"], "mode_hotkey": ["f21", "f22"], "gesture_stream": "hold",
           "gesture_chunk": "hold", "pill": "idle", "smart_space_seconds": 0, "skip_password_fields": False,
           "endpoints": [{"name": "t", "url": a.url, "timeout": 8.0}]}
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    root = tk.Tk()
    root.title("SQF e2e probe")
    root.geometry("800x300+150+150")
    box = tk.Text(root, wrap="word")
    box.pack(fill="both", expand=True)

    def pump(s):
        end = time.time() + s
        while time.time() < end:
            root.update()
            time.sleep(0.01)

    def fg_ok():
        u = ctypes.windll.user32
        return u.GetForegroundWindow() in (u.GetParent(root.winfo_id()) or root.winfo_id(), root.winfo_id())

    for _ in range(40):
        root.attributes("-topmost", True)
        root.focus_force()
        box.focus_force()
        root.update()
        if fg_ok():
            break
        time.sleep(0.1)
    else:
        print("SKIP: probe window could not get the foreground; nothing was sent.")
        return 0

    env = dict(os.environ, SQF_HOME=str(home), SQF_TEST_WAV=str(clip))
    if a.key_env and os.environ.get(a.key_env):
        env["SQF_KEY"] = os.environ[a.key_env]
    elif a.url.startswith("wss://") and user_key:
        env["SQF_KEY"] = user_key                         # through the environment only, never written to the temp config
    proc = subprocess.Popen([sys.executable, "-m", "sqf", "--debug"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(Path(__file__).resolve().parent.parent))
    logf = home / "sqf.log"
    for _ in range(100):
        pump(0.1)
        if logf.exists() and "ready" in logf.read_text(encoding="utf-8", errors="replace"):
            break
        if proc.poll() is not None:
            print("FAIL: app exited:", proc.stdout.read()[-800:])
            return 1
    else:
        print("FAIL: app never became ready")
        proc.kill()
        return 1
    results = []
    try:
        for mode in ("stream", "chunk"):
            if mode == "chunk":                                   # switch mode with the real hotkey
                chord([F21, F22], 0.15)
                pump(1.0)
                saved = json.loads((home / "config.json").read_text(encoding="utf-8")).get("mode")
                results.append(("mode hotkey switches to chunk", saved == "chunk", f"saved mode={saved}"))
            box.delete("1.0", "end")
            t0 = time.time()
            K(F23, 0, 0, 0)
            K(F24, 0, 0, 0)
            first = None
            end = t0 + dur + 2.5                                  # hold a little past the end of the clip
            while time.time() < end:
                root.update()
                if first is None and box.get("1.0", "end-1c"):
                    first = time.time() - t0
                time.sleep(0.01)
            K(F24, 0, 2, 0)
            K(F23, 0, 2, 0)
            released = time.time()
            last, prev = released, ""
            while time.time() < released + 12:                    # wait until the text stops changing
                root.update()
                cur = box.get("1.0", "end-1c")
                if cur != prev:
                    prev, last = cur, time.time()
                elif time.time() - last > 2.0 and cur:
                    break
                time.sleep(0.01)
            got = box.get("1.0", "end-1c")
            w = wer(ref, got)
            results.append((f"{mode}: typed into the focused window, WER {w:.1f}%", bool(got) and w < 15,
                            f"first text at {first:.1f}s" if first else "no text"))
            results.append((f"{mode}: probe window kept the foreground", fg_ok(), ""))
            print(f"[{mode}] typed: {got[:200]}")
        print(f"[ref ] {ref[:200]}")
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        root.destroy()
    for name, ok, detail in results:
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    print("log:", logf)
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
