"""The only window SQF has: a small always-on-top pill at the bottom of the screen (QuietFlow's look, one file).

Idle it is a tiny chip showing the mode. While dictating it grows to show what is being heard. It never takes keyboard
focus (clicking it must not move the cursor away from the document you are dictating into). Left-click switches the mode,
right-click opens the menu. Everything here runs on the Tk main thread.
"""
from __future__ import annotations

import time
import tkinter as tk
import tkinter.font as tkfont

from . import osio

BG, FG, MUTED = "#1c1c1e", "#f2f2f7", "#8e8e93"
REC, PROC, OK, WARN = "#ff453a", "#0a84ff", "#30d158", "#ff9f0a"
EDGE = "#3a3a3c"
KEY = "#abcdef"                   # chroma key: the corners outside the rounded pill are made transparent
FONT = "Helvetica Neue" if osio.IS_MAC else "Segoe UI"
FS_BIG, FS_SMALL = (13, 11) if osio.IS_MAC else (10, 9)   # Tk on a Mac sizes fonts at 72 ppi


def tail_fit(text: str, font, max_px: int) -> str:
    """The END of `text` that fits in max_px (the newest words matter), with a leading ellipsis when cut."""
    text = " ".join(text.split())
    if font.measure(text) <= max_px:
        return text
    lo, hi = 0, len(text)
    while lo < hi:                                      # shortest suffix that fits (binary search on the start index)
        mid = (lo + hi) // 2
        if font.measure("…" + text[mid:]) <= max_px:
            hi = mid
        else:
            lo = mid + 1
    return "…" + text[lo:]


class Pill:
    def __init__(self, root: tk.Tk, position: str = "bottom-center", show: str = "idle", on_click=None, menu=None):
        self.root, self.position, self.show = root, position, show
        self.on_click, self.menu = on_click, menu
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self._key = "systemTransparent" if osio.IS_MAC else KEY       # colour that is see-through outside the rounded pill
        try:
            if osio.IS_MAC:
                self.win.attributes("-transparent", True)
            else:
                self.win.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        self.win.configure(bg=self._key)
        self.k = max(1.0, root.winfo_fpixels("1i") / 96.0)            # display scale (1.0 at 100 %)
        self.font = tkfont.Font(family=FONT, size=FS_BIG)
        self.small = tkfont.Font(family=FONT, size=FS_SMALL)
        self.canvas = tk.Canvas(self.win, width=10, height=10, bg=self._key, highlightthickness=0, cursor="hand2")
        self.canvas.pack()
        self.canvas.bind("<Button-1>", lambda e: self.on_click and self.on_click())
        self.canvas.bind("<Button-3>", self._popup)
        self.win.update_idletasks()
        osio.no_activate(self.win)
        self._s = {"kind": "idle", "mode": "stream", "locked": False, "hint": "", "caption": "", "started": 0.0,
                   "endpoint": "", "text": "", "dot": MUTED}
        self._flash = None                                            # (text, ok, until)
        self._tick_job = None
        self._pulse = False
        self.win.withdraw()

    # ---------------------------------------------------------------- states
    def idle(self, mode: str) -> None:
        self._s.update(kind="idle", mode=mode, caption="", text="", dot=MUTED)
        self._stop_tick()
        self._render()

    def listening(self, mode: str, hint: str, locked: bool = False) -> None:
        self._s.update(kind="listening", mode=mode, hint=hint, locked=locked, caption="", started=time.monotonic(),
                       endpoint="", text="", dot=REC)
        self._start_tick()
        self._render()

    def set_hint(self, hint: str, locked: bool) -> None:
        self._s.update(hint=hint, locked=locked)
        self._render()

    def set_endpoint(self, name: str) -> None:
        self._s["endpoint"] = name
        self._render()

    def caption(self, text: str) -> None:
        self._s["caption"] = text
        self._render()

    def finishing(self) -> None:
        self._s.update(kind="finishing", text="Finishing…", dot=PROC)
        self._stop_tick()
        self._render()

    def status(self, text: str, warn: bool = True) -> None:
        """A standing message while a session is running (e.g. reconnecting)."""
        self._s.update(text=text, dot=WARN if warn else REC)
        self._render()

    def clear_status(self) -> None:
        if self._s["text"] and self._s["kind"] == "listening":
            self._s.update(text="", dot=REC)
            self._render()

    def flash(self, text: str, ok: bool = True, ms: int = 1600) -> None:
        self._flash = (text, ok, time.monotonic() + ms / 1000.0)
        self._render()
        self.root.after(ms + 30, self._render)

    # ---------------------------------------------------------------- drawing
    def _label(self) -> tuple[str, str]:
        """(main text, caption) for the current state."""
        s = self._s
        name = "Streaming" if s["mode"] == "stream" else "Listening"
        if s["kind"] == "idle":
            return ("STREAM" if s["mode"] == "stream" else "CHUNK"), ""
        if s["kind"] == "finishing":
            return s["text"], ""
        el = int(time.monotonic() - s["started"])
        if s["text"]:
            return s["text"], s["caption"]
        ep = f" · {s['endpoint']}" if s["endpoint"] else ""
        return f"{name} {el // 60}:{el % 60:02d}{ep}  ({s['hint']})", s["caption"]

    def _render(self) -> None:
        now = time.monotonic()
        if self._flash and now >= self._flash[2]:
            self._flash = None
        s, k = self._s, self.k
        idle = s["kind"] == "idle" and not self._flash
        if self.show == "off" or (self.show == "active" and idle):
            self.win.withdraw()
            return
        if self._flash:
            text, ok, _ = self._flash
            main, cap, dot, big = text, "", (OK if ok else WARN), True
        else:
            main, cap = self._label()
            dot = s["dot"] if not (s["kind"] == "listening" and not s["text"]) else (REC if self._pulse else "#a3302a")
            big = not idle
        font = self.font if big else self.small
        h = int((40 if big else 24) * k)
        pad = int(14 * k)
        text_w = font.measure(main)
        cap_px = int(380 * k)
        cap = tail_fit(cap, self.small, cap_px) if (cap and big) else ""
        w = pad * 2 + int(14 * k) + text_w + (int(14 * k) + self.small.measure(cap) if cap else 0)
        cv = self.canvas
        cv.config(width=w, height=h)
        cv.delete("all")
        pts = [h // 2, 2, w - h // 2, 2, w - 2, 2, w - 2, h // 2, w - 2, h - 2, w - h // 2, h - 2, h // 2, h - 2, 2, h - 2, 2, h // 2, 2, 2]
        cv.create_polygon(pts, smooth=True, fill=BG, outline=EDGE)
        r = int((5 if big else 4) * k)
        cv.create_oval(pad, h // 2 - r, pad + 2 * r, h // 2 + r, fill=dot, outline="")
        x = pad + 2 * r + int(8 * k)
        cv.create_text(x, h // 2, text=main, anchor="w", fill=FG if big else MUTED, font=font)
        if cap:
            cv.create_text(x + text_w + int(14 * k), h // 2, text=cap, anchor="w", fill=MUTED, font=self.small)
        left, top, right, bottom = osio.work_area_of_foreground((0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight()))
        gap = int(18 * k)
        if "left" in self.position:
            x0 = left + gap
        elif "right" in self.position:
            x0 = right - w - gap
        else:
            x0 = left + (right - left - w) // 2
        y0 = top + gap if "top" in self.position else bottom - h - gap
        self.win.geometry(f"{w}x{h}+{int(x0)}+{int(y0)}")
        try:
            self.win.attributes("-alpha", 1.0 if big else 0.62)
        except tk.TclError:
            pass
        if self.win.state() == "withdrawn":
            self.win.deiconify()
            osio.no_activate(self.win)
        self.win.attributes("-topmost", True)

    def _start_tick(self) -> None:
        self._stop_tick()
        self._tick()

    def _stop_tick(self) -> None:
        if self._tick_job is not None:
            try:
                self.root.after_cancel(self._tick_job)
            except tk.TclError:
                pass
            self._tick_job = None

    def _tick(self) -> None:
        if self._s["kind"] != "listening":
            self._tick_job = None
            return
        self._pulse = not self._pulse
        self._render()
        self._tick_job = self.root.after(500, self._tick)

    # ---------------------------------------------------------------- menu
    def _popup(self, event) -> None:
        if not self.menu:
            return
        m = tk.Menu(self.win, tearoff=0, bg="#2c2c2e", fg=FG, activebackground=PROC, activeforeground="white", bd=0)
        for item in self.menu():
            if item is None:
                m.add_separator()
            else:
                label, cb = item
                m.add_command(label=label, command=cb)
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def destroy(self) -> None:
        self._stop_tick()
        try:
            self.win.destroy()
        except tk.TclError:
            pass
