"""Real-OS typing check. Opens its own small window, makes sure IT is the foreground window, types into its Text box
through SQF's real Typist + SendInput path and compares. If the window cannot get the foreground (you are using
another window) it prints SKIP and types nothing anywhere: keystrokes never go to any other program.

  python -m tests.manual_type_probe
"""
import ctypes
import sys
import time
import tkinter as tk

from sqf import osio
from sqf.typist import Typist

TEXT = "Hello, world. Café über 中文 مرحبا \U0001F600 “quoted” don't 100% #1 & <b> \\ / ~"
LONG = " ".join(f"word{i}" for i in range(400))


def top_hwnd(w: tk.Misc) -> int:
    return ctypes.windll.user32.GetParent(w.winfo_id()) or w.winfo_id()


def main() -> int:
    if not osio.IS_WIN:
        print("SKIP: Windows only")
        return 0
    root = tk.Tk()
    root.title("SQF type probe")
    root.geometry("700x300+200+200")
    box = tk.Text(root, wrap="word")
    box.pack(fill="both", expand=True)
    root.update()
    ok = False
    for _ in range(40):                                   # ~4 s to get the foreground
        root.attributes("-topmost", True)
        root.focus_force()
        box.focus_force()
        root.update()
        if ctypes.windll.user32.GetForegroundWindow() in (top_hwnd(root), root.winfo_id()):
            ok = True
            break
        time.sleep(0.1)
    if not ok:
        print("SKIP: the probe window could not become the foreground window; nothing was typed.")
        root.destroy()
        return 0
    results = []

    def pump(seconds):
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            time.sleep(0.01)

    typist = Typist(guard_fn=None, smart_space_s=0)
    typist.start()
    # 1: unicode + punctuation
    typist.push(TEXT, True)
    pump(2.0)
    got = box.get("1.0", "end-1c")
    results.append(("unicode/punctuation", got == TEXT, got if got != TEXT else ""))
    # 2: long text, in order, no loss
    box.delete("1.0", "end")
    typist.push(LONG, True)
    pump(6.0)
    got = box.get("1.0", "end-1c")
    results.append(("400 words in order", got == LONG, f"{len(got)} of {len(LONG)} chars" if got != LONG else ""))
    # 3: newlines/tabs become spaces, never Enter
    box.delete("1.0", "end")
    typist.push("line one\nline two\tend", True)
    pump(1.0)
    got = box.get("1.0", "end-1c")
    results.append(("newline->space", got == "line one line two end", repr(got)))
    # 4: held modifier delays typing until released (simulated through mods_fn)
    box.delete("1.0", "end")
    held = {"on": True}
    t2 = Typist(mods_fn=lambda *a: {"ctrl"} if held["on"] else set(), smart_space_s=0)
    t2.start()
    t2.push("after release", True)
    pump(0.8)
    before = box.get("1.0", "end-1c")
    held["on"] = False
    pump(1.0)
    after = box.get("1.0", "end-1c")
    results.append(("waits for modifiers", before == "" and after == "after release", f"before={before!r} after={after!r}"))
    typist.stop()
    t2.stop()
    root.destroy()
    bad = [r for r in results if not r[1]]
    for name, passed, detail in results:
        print(("PASS " if passed else "FAIL ") + name + (f"  {detail}" if detail else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
