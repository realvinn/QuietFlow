"""Tkinter UI: floating status pill + history/dictionary windows.
Everything here must run on the main (tk) thread."""
import sys
import threading
import time
import tkinter as tk
from tkinter import scrolledtext

# ---- dark theme palette (shared across every window) ----
PILL_BG = "#1c1c1e"       # window background
PANEL_BG = "#2c2c2e"      # inputs, lists, text areas
HOVER_BG = "#3a3a3c"      # secondary buttons
LINE_BG = "#3a3a3c"       # subtle separators
PILL_FG = "#f2f2f7"       # primary text
MUTED_FG = "#8e8e93"      # hints, captions
ACCENT_REC = "#ff453a"
ACCENT_PROC = "#0a84ff"
ACCENT_OK = "#30d158"
TRANSPARENT = "#abcdef"   # chroma key for rounded corners
UI_FONT = "Segoe UI"


def style_optionmenu(om, small=False):
    """Make a tk.OptionMenu match the dark theme (the stdlib default is light gray)."""
    size = 9 if small else 10
    om.configure(bg=PANEL_BG, fg=PILL_FG, activebackground=ACCENT_PROC,
                 activeforeground="white", highlightthickness=0, borderwidth=0,
                 relief="flat", font=(UI_FONT, size), cursor="hand2", anchor="w",
                 direction="below", padx=10, pady=4)
    try:
        om["menu"].configure(bg=PANEL_BG, fg=PILL_FG, activebackground=ACCENT_PROC,
                             activeforeground="white", borderwidth=0,
                             font=(UI_FONT, size))
    except Exception:
        pass
    return om


def make_button(parent, text, command, primary=False, ok=False, small=False):
    """A flat themed button. primary = blue, ok = green, default = subtle gray."""
    bg = ACCENT_OK if ok else (ACCENT_PROC if primary else HOVER_BG)
    fg = "white" if (primary or ok) else PILL_FG
    weight = "bold" if (primary or ok) else "normal"
    return tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                     activebackground=(ACCENT_OK if ok else ACCENT_PROC),
                     activeforeground="white", font=(UI_FONT, 9 if small else 10, weight),
                     borderwidth=0, relief="flat", cursor="hand2",
                     padx=16 if small else 22, pady=4 if small else 6)


def active_work_area(win, with_flag: bool = False):
    """(left, top, right, bottom) usable area of the monitor the user is on.

    With `with_flag=True`, returns ((rect), is_true_work_area). The flag matters
    because the fallback rect is the FULL screen, which includes the taskbar/Dock
    — callers that trimmed their own clearance because "rcWork already excludes
    the taskbar" would otherwise place windows underneath it off-Windows.

    `winfo_screenwidth()` reports the PRIMARY monitor only and always implies an
    origin of (0, 0). On a multi-monitor desktop both assumptions are wrong -- on
    a 3640x1920 virtual desktop whose second monitor starts at (2560, -394), a
    "bottom-center" pill computed from the primary size lands on the wrong screen
    entirely. We resolve the monitor holding the foreground window (the app the
    text is about to be inserted into) and use its WORK area, which also excludes
    the taskbar properly instead of guessing with a hardcoded margin.
    """
    fallback = (0, 0, win.winfo_screenwidth(), win.winfo_screenheight())

    def out(rect, ok):
        return (rect, ok) if with_flag else rect

    if sys.platform != "win32":
        return out(fallback, False)
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 2)  # NEAREST
        if not hmon:
            return out(fallback, False)

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return out(fallback, False)
        r = mi.rcWork
        if r.right <= r.left or r.bottom <= r.top:
            return out(fallback, False)
        return out((r.left, r.top, r.right, r.bottom), True)
    except Exception:
        return out(fallback, False)


def place_on_active_monitor(win, w: int, h: int, position: str,
                            bottom_gap: int = 24, set_size: bool = True,
                            stack: int = 0) -> None:
    """Position a w x h window by keyword on the monitor the user is actually on.

    Shared by the status pill and the answer panel, which previously carried two
    copies of this seven-branch math with slightly different constants.

    `set_size=False` emits a position-only geometry, for windows that size
    themselves to their content.

    `stack` pushes the window clear of the pill, AWAY from the nearest edge, in
    every position. Only the bottom case used to be offset, so in top-*, center
    and the side positions the answer panel landed on exactly the same pixels as
    the pill and covered it completely.
    """
    (left, top, right, bottom), real_work_area = active_work_area(win, with_flag=True)
    sw, sh = right - left, bottom - top
    pos = str(position or "bottom-center").lower()
    margin = 24
    # A true rcWork already excludes the taskbar. The fallback rect does NOT, so
    # it needs the old hand-rolled clearance back or the window lands under it.
    edge_gap = bottom_gap if real_work_area else max(bottom_gap, 70)
    if "left" in pos:
        x = left + margin
    elif "right" in pos:
        x = right - w - margin
    else:
        x = left + (sw - w) // 2
    if "top" in pos:
        y = top + margin + 36 + stack        # stack downward, away from the top edge
    elif pos == "center":
        # Both windows centre on the same axis, so a fixed offset is not enough —
        # the taller one still straddles the other. Lift by half this window's
        # height as well so it clears the pill entirely.
        y = top + (sh - h) // 2 - (stack + h // 2 if stack else 0)
    else:  # bottom (default)
        y = bottom - h - edge_gap - stack    # stack upward, away from the bottom edge
    geom = f"{w}x{h}+{int(x)}+{int(y)}" if set_size else f"+{int(x)}+{int(y)}"
    win.geometry(geom)


def _no_activate(win) -> None:
    """Stop a window from EVER taking keyboard focus, while keeping it clickable.

    `takefocus=0` only removes widgets from Tk's Tab order; it does nothing about
    Windows activating the whole top-level when you click it. For a dictation tool
    that is a real bug: clicking "Copy" on the answer panel moved focus out of the
    document the user was dictating into, so the next dictation went nowhere.

    WS_EX_NOACTIVATE is the right control here. WS_EX_TRANSPARENT (used by
    HighlightOverlay._click_through) would also prevent focus, but by making the
    window ignore the mouse entirely - which would kill the panel's own buttons.
    No-op off Windows.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        GWL_EXSTYLE, WS_EX_NOACTIVATE = -20, 0x08000000
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not style & WS_EX_NOACTIVATE:
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                                style | WS_EX_NOACTIVATE)
    except Exception:
        pass


_KEY_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "windows": 3}


def hotkey_label(keys) -> str:
    """Human name for a hotkey combo, in canonical modifier order. 'windows' in a
    combo means the OS key, so it reads Win here and Cmd on a Mac (where 'alt'
    reads Option) — matching the aliasing in hotkeys.py."""
    if sys.platform == "darwin":
        names = {"windows": "Cmd", "ctrl": "Ctrl", "alt": "Option", "shift": "Shift"}
    else:
        names = {"windows": "Win", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift"}
    ordered = sorted((str(k).lower() for k in (keys or [])),
                     key=lambda k: _KEY_ORDER.get(k, 9))
    return " + ".join(names.get(k, k.title()) for k in ordered) or "(unset)"


def list_input_devices():
    """[(index, 'i: Name'), …] for every input-capable device. Empty if unavailable."""
    try:
        import sounddevice as sd
        out = []
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                out.append((i, f"{i}: {d['name'][:38]}"))
        return out
    except Exception:
        return []


class Overlay:
    """Small always-on-top pill at the bottom of the screen (Wispr Flow style)."""

    def __init__(self, root: tk.Tk, position: str = "bottom-center"):
        self.root = root
        self.position = position
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-transparentcolor", TRANSPARENT)
        except tk.TclError:
            pass
        self.win.configure(bg=TRANSPARENT)

        self.w, self.h = 220, 44
        self.canvas = tk.Canvas(self.win, width=self.w, height=self.h,
                                bg=TRANSPARENT, highlightthickness=0)
        self.canvas.pack()
        self._hide_job = None
        self._font = None
        self.win.withdraw()

    def _fit_width(self, label: str):
        import tkinter.font as tkfont
        if self._font is None:
            self._font = tkfont.Font(family="Segoe UI", size=11)
        self.w = max(180, self._font.measure(label) + 64)
        self.canvas.configure(width=self.w)

    def _rounded(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.canvas.create_polygon(pts, smooth=True, **kw)

    def _place(self):
        # bottom_gap 24 (not the old 70): active_work_area already excludes the
        # taskbar, so the extra 46px was compensating for a measurement we now
        # make correctly.
        place_on_active_monitor(self.win, self.w, self.h, self.position,
                                bottom_gap=24)

    def _draw(self, dot_color: str, label: str, pulse: bool = False, resize: bool = True):
        if resize:
            self._fit_width(label)
        self.canvas.delete("all")
        self._rounded(2, 2, self.w - 2, self.h - 2, 20, fill=PILL_BG, outline="#3a3a3c")
        self.canvas.create_oval(16, self.h // 2 - 5, 26, self.h // 2 + 5,
                                fill=dot_color, outline="")
        self.canvas.create_text(36, self.h // 2, text=label, anchor="w",
                                fill=PILL_FG, font=("Segoe UI", 11))
        if pulse:
            self._pulse_state = getattr(self, "_pulse_state", True)

    def _cancel_hide(self):
        if self._hide_job:
            try:
                self.root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None

    def show_listening(self, locked: bool = False):
        self._cancel_hide()
        self._cancel_anim()
        self._listen_locked = locked
        self._listen_start = time.time()
        self._anim_tick = 0
        # Draw once at a fixed width so the timer/dots don't make the pill jiggle.
        tail = "hotkey/Esc to finish" if locked else "Esc to cancel"
        self._draw(ACCENT_REC, f"Listening...  0:00  ({tail})")
        self._place()
        self.win.deiconify()
        self.win.attributes("-topmost", True)
        self._anim_job = self.root.after(450, self._anim)

    def _anim(self):
        try:
            if self.win.state() == "withdrawn":
                return
        except Exception:
            return
        self._anim_tick = getattr(self, "_anim_tick", 0) + 1
        el = int(time.time() - getattr(self, "_listen_start", time.time()))
        mm, ss = divmod(el, 60)
        dots = "." * (1 + (self._anim_tick % 3))
        tail = "hotkey/Esc to finish" if getattr(self, "_listen_locked", False) else "Esc to cancel"
        self._draw(ACCENT_REC, f"Listening{dots:<3} {mm}:{ss:02d}  ({tail})", resize=False)
        self._anim_job = self.root.after(450, self._anim)

    def _cancel_anim(self):
        job = getattr(self, "_anim_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._anim_job = None

    def show_transcribing(self):
        self._cancel_hide()
        self._cancel_anim()
        self._draw(ACCENT_PROC, "Transcribing…")
        self._place()
        self.win.deiconify()

    def show_formatting(self):
        self._cancel_hide()
        self._cancel_anim()
        self._draw(ACCENT_PROC, "Formatting…")
        self._place()
        self.win.deiconify()

    # Back-compat alias
    def show_processing(self):
        self.show_transcribing()

    def flash(self, message: str, ok: bool = True, ms: int = 1100):
        self._cancel_hide()
        self._cancel_anim()
        self._draw(ACCENT_OK if ok else ACCENT_REC, message)
        self._place()
        self.win.deiconify()
        self._hide_job = self.root.after(ms, self.hide)

    def hide(self):
        self._cancel_hide()
        self._cancel_anim()
        self.win.withdraw()


class AnswerBox:
    """The Ask feature's answer panel. Answers are the LLM speaking — they get
    their own box rather than being typed into the user's document. The box keeps
    the running conversation; asking again (same hotkey) appends a follow-up, and
    Ask+Shift or the 'New chat' button starts fresh.

    Frameless and always-on-top, but it NEVER takes keyboard focus: the user's
    cursor must stay wherever they were working. Esc is handled by a global hook
    in main.py (a queue 'hide_answer' command), not by Tk key bindings.
    """

    MIN_LINES = 3
    MAX_LINES = 18

    def __init__(self, root: tk.Tk, cfg: dict, on_new_chat=None):
        self.root = root
        self.cfg = cfg  # live reference — position/hotkeys are read at show time
        self.on_new_chat = on_new_chat
        self.visible = False
        self._last_answer = ""

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=PILL_BG, highlightthickness=1,
                           highlightbackground=LINE_BG)

        head = tk.Frame(self.win, bg=PILL_BG)
        head.pack(fill="x", padx=12, pady=(8, 0))
        tk.Label(head, text="✦ Answer", bg=PILL_BG, fg=ACCENT_PROC,
                 font=(UI_FONT, 9, "bold")).pack(side="left")
        for txt, cb in (("✕", self.hide), ("New chat", self._new_chat),
                        ("Copy", self._copy)):
            tk.Button(head, text=txt, command=cb, bg=PILL_BG, fg=MUTED_FG,
                      activebackground=HOVER_BG, activeforeground=PILL_FG,
                      font=(UI_FONT, 9), borderwidth=0, relief="flat",
                      cursor="hand2", padx=8, pady=0, takefocus=0).pack(side="right")

        self.text = tk.Text(self.win, bg=PILL_BG, fg=PILL_FG, wrap="word",
                            font=(UI_FONT, 10), borderwidth=0, highlightthickness=0,
                            width=58, height=self.MIN_LINES, padx=12, pady=8,
                            cursor="arrow", takefocus=0)
        self.text.tag_configure("q", foreground=MUTED_FG,
                                font=(UI_FONT, 9, "italic"), spacing1=8)
        self.text.tag_configure("a", foreground=PILL_FG, spacing1=2)
        self.text.configure(state="disabled")
        self.text.pack(fill="both", expand=True)

        self.hint = tk.Label(self.win, text="", bg=PILL_BG, fg=MUTED_FG,
                             font=(UI_FONT, 8), anchor="w")
        self.hint.pack(fill="x", padx=12, pady=(0, 6))
        self.win.withdraw()

    def show(self, question: str, answer_text: str):
        self._last_answer = answer_text
        self.text.configure(state="normal")
        if self.text.index("end-1c") != "1.0":
            self.text.insert("end", "\n")
        if (question or "").strip():
            self.text.insert("end", "You: " + question.strip() + "\n", "q")
        self.text.insert("end", answer_text.strip() + "\n", "a")
        if self.text.winfo_width() <= 1:
            # Never been mapped: the wrap width isn't real yet, so displaylines
            # would count ~every character as a line and the first box opens
            # huge. Map once fully transparent, let Tk lay it out, then measure.
            try:
                self.win.attributes("-alpha", 0.0)
            except tk.TclError:
                pass
            self._place()
            self.win.deiconify()
            # Full update(): the widget only learns its real width from the
            # window manager's map/configure events, which idletasks skip.
            self.win.update()
        self._fit()
        self.text.see("end")
        self.text.configure(state="disabled")
        self.hint.configure(text=self._hint_text())
        self._place()
        self.win.deiconify()
        try:
            self.win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        self.win.attributes("-topmost", True)
        # Re-applied on every show: the ex-style has to be set while the window is
        # mapped, and Tk can rebuild the native window across withdraw/deiconify.
        _no_activate(self.win)
        self.visible = True

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._last_answer = ""

    def hide(self):
        self.win.withdraw()
        self.visible = False

    # ---- internals ----
    def _fit(self):
        """Grow with the conversation, up to a cap; the widget scrolls past it."""
        try:
            self.text.update_idletasks()
            lines = self.text.count("1.0", "end", "displaylines")
            lines = int(lines[0] if isinstance(lines, (tuple, list)) else lines)
        except Exception:
            lines = self.MAX_LINES
        self.text.configure(height=max(self.MIN_LINES, min(self.MAX_LINES, lines)))

    def _place(self):
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        # bottom_gap 84 keeps the panel clear of the status pill below it
        # (pill height ~44 + its own 24 gap + breathing room), measured from the
        # work area rather than the raw screen height.
        # stack=60 lifts the panel clear of the pill (~44px tall + its 24px gap)
        # in EVERY position, not just at the bottom.
        place_on_active_monitor(
            self.win, w, h, self.cfg.get("answer_box_position", "bottom-center"),
            bottom_gap=24, set_size=False, stack=60)

    def _hint_text(self) -> str:
        ask = self.cfg.get("ask_hotkey") or []
        parts = []
        if ask:
            parts.append(f"{hotkey_label(ask)} follow-up")
            if "shift" not in {str(k).lower() for k in ask}:
                parts.append(f"{hotkey_label(list(ask) + ['shift'])} new chat")
        parts.append("Esc close")
        return "  ·  ".join(parts)

    def _copy(self):
        try:
            import pyperclip
            pyperclip.copy(self._last_answer)
            self.hint.configure(text="Copied ✓")
            self.win.after(1200, lambda: self.hint.configure(text=self._hint_text()))
        except Exception:
            pass

    def _new_chat(self):
        self.clear()
        self._fit()
        self.hide()
        if self.on_new_chat:
            self.on_new_chat()


class HighlightOverlay:
    """Temporary highlight boxes drawn over the screen for 'where is …?' answers.

    The model marks regions as percentages of the screenshot; we map them back to
    the captured monitor's pixels. The window is fully click-through on Windows
    (chroma key + WS_EX_TRANSPARENT) and auto-dismisses. On platforms without a
    chroma key it refuses to show — an opaque fullscreen window would be worse
    than no highlights.
    """

    def __init__(self, root: tk.Tk):
        self.root = root
        self.win = None
        self._hide_job = None

    def show(self, regions_pct, rect, duration_ms: int = 7000) -> bool:
        """regions_pct: [(x, y, w, h) as 0-100 percents]; rect: captured screen
        rect in pixels (left, top, right, bottom). Returns True if shown."""
        self.hide()
        if not regions_pct or not rect:
            return False
        left, top, right, bottom = rect
        rw, rh = right - left, bottom - top
        if rw <= 0 or rh <= 0:
            return False
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-transparentcolor", TRANSPARENT)
        except tk.TclError:
            win.destroy()
            return False
        win.configure(bg=TRANSPARENT)
        win.geometry(f"{rw}x{rh}+{left}+{top}")
        cv = tk.Canvas(win, width=rw, height=rh, bg=TRANSPARENT, highlightthickness=0)
        cv.pack(fill="both", expand=True)
        for (x, y, w, h) in regions_pct:
            x1, y1 = int(x / 100 * rw), int(y / 100 * rh)
            x2 = x1 + max(12, int(w / 100 * rw))
            y2 = y1 + max(12, int(h / 100 * rh))
            cv.create_rectangle(x1 - 3, y1 - 3, x2 + 3, y2 + 3,
                                outline="#7a201a", width=2)
            cv.create_rectangle(x1, y1, x2, y2, outline=ACCENT_REC, width=3)
        self.win = win
        win.update_idletasks()
        self._click_through(win)
        self._hide_job = self.root.after(int(duration_ms), self.hide)
        return True

    @staticmethod
    def _click_through(win):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
            GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT = -20, 0x80000, 0x20
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)
        except Exception:
            pass

    def hide(self):
        if self._hide_job:
            try:
                self.root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None


class HistoryWindow:
    def __init__(self, root: tk.Tk, store):
        self.store = store
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — History")
        self.win.geometry("680x520")
        self.win.minsize(480, 360)
        self.win.configure(bg=PILL_BG)

        tk.Label(self.win, text="Double-click copies · Del key deletes",
                 bg=PILL_BG, fg="#8e8e93", font=("Segoe UI", 9)).pack(pady=(8, 2))
        frame = tk.Frame(self.win, bg=PILL_BG)
        frame.pack(fill="both", expand=True, padx=10, pady=(4, 0))

        self.listbox = tk.Listbox(frame, bg="#2c2c2e", fg=PILL_FG,
                                  selectbackground=ACCENT_PROC, font=("Segoe UI", 10),
                                  activestyle="none", borderwidth=0)
        sb = tk.Scrollbar(frame, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)
        self.listbox.bind("<Double-Button-1>", lambda e: self._copy())
        self.listbox.bind("<Delete>", lambda e: self._delete())

        bar = tk.Frame(self.win, bg=PILL_BG)
        bar.pack(fill="x", padx=10, pady=8)
        for label, cmd in (("Copy", self._copy), ("Edit", self._edit),
                           ("Delete", self._delete)):
            tk.Button(bar, text=label, command=cmd, bg="#3a3a3c", fg=PILL_FG,
                      activebackground=ACCENT_PROC, activeforeground="white",
                      font=("Segoe UI", 10), borderwidth=0, padx=18, pady=4,
                      cursor="hand2").pack(side="left", padx=(0, 8))

        self._reload()

    def _reload(self):
        self.entries = self.store.recent(200)
        self.listbox.delete(0, "end")
        for e in self.entries:
            ts = e.get("ts", "")[:19].replace("T", "  ")
            text = e.get("text", "").replace("\n", " ⏎ ")
            tm = e.get("timings") or {}
            tot = f"  [{tm['total']:.1f}s]" if tm.get("total") else ""
            mark = " ✎" if e.get("edited") else ""
            self.listbox.insert("end", f"{ts}{tot}{mark}   {text[:90]}")
        if not self.entries:
            self.listbox.insert("end", "  (no dictations yet)")

    def _selected(self):
        sel = self.listbox.curselection()
        if sel and self.entries and sel[0] < len(self.entries):
            return self.entries[sel[0]]
        return None

    def _flash_title(self, msg):
        self.win.title(f"QuietFlow — History  ({msg})")
        self.win.after(1200, lambda: self.win.title("QuietFlow — History"))

    def _copy(self):
        import pyperclip
        e = self._selected()
        if e:
            pyperclip.copy(e.get("text", ""))
            self._flash_title("copied!")

    def _delete(self):
        e = self._selected()
        if e is not None and self.store.delete_history(e["_line"]):
            self._reload()
            self._flash_title("deleted")

    def _edit(self):
        e = self._selected()
        if e is None:
            return
        dlg = tk.Toplevel(self.win)
        dlg.title("Edit dictation")
        dlg.geometry("520x260")
        dlg.configure(bg=PILL_BG)
        txt = scrolledtext.ScrolledText(dlg, bg="#2c2c2e", fg=PILL_FG,
                                        insertbackground=PILL_FG,
                                        font=("Segoe UI", 11), borderwidth=0)
        txt.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        txt.insert("1.0", e.get("text", ""))

        def save():
            new_text = txt.get("1.0", "end").rstrip("\n")
            if self.store.edit_history(e["_line"], new_text):
                self._reload()
                self._flash_title("saved")
            dlg.destroy()

        tk.Button(dlg, text="Save", command=save, bg=ACCENT_PROC, fg="white",
                  font=("Segoe UI", 10, "bold"), borderwidth=0, padx=24, pady=6,
                  cursor="hand2").pack(pady=(0, 12))


class DictionaryWindow:
    def __init__(self, root: tk.Tk, store):
        self.store = store
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Dictionary")
        self.win.geometry("420x460")
        self.win.minsize(360, 320)
        self.win.configure(bg=PILL_BG)

        tk.Label(self.win,
                 text="One term per line (names, jargon, acronyms).\n"
                      "These bias both transcription and formatting.",
                 bg=PILL_BG, fg="#8e8e93", font=("Segoe UI", 9), justify="left"
                 ).pack(pady=(10, 4), padx=12, anchor="w")

        self.text = scrolledtext.ScrolledText(self.win, bg="#2c2c2e", fg=PILL_FG,
                                              insertbackground=PILL_FG,
                                              font=("Consolas", 11), borderwidth=0)
        self.text.pack(fill="both", expand=True, padx=12, pady=4)
        self.text.insert("1.0", "\n".join(self.store.dictionary_terms()))

        btn = tk.Button(self.win, text="Save", command=self._save,
                        bg=ACCENT_PROC, fg="white", font=("Segoe UI", 10, "bold"),
                        borderwidth=0, padx=24, pady=6, cursor="hand2")
        btn.pack(pady=10)

    def _save(self):
        terms = [t.strip() for t in self.text.get("1.0", "end").splitlines() if t.strip()]
        self.store.save_dictionary(terms)
        self.win.title("QuietFlow — Dictionary  (saved!)")
        self.win.after(1200, lambda: self.win.title("QuietFlow — Dictionary"))


class StatsWindow:
    """Per-stage timing breakdown: see exactly where the seconds go."""

    BAR_W = 26

    def __init__(self, root: tk.Tk, store):
        from app.store import summarize_timings
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Performance")
        self.win.geometry("560x420")
        self.win.configure(bg=PILL_BG)

        entries = store.recent(200)
        summary = summarize_timings(entries)

        text = tk.Text(self.win, bg="#2c2c2e", fg=PILL_FG, font=("Consolas", 10),
                       borderwidth=0, padx=14, pady=12, wrap="none")
        text.pack(fill="both", expand=True, padx=10, pady=10)

        if summary is None:
            text.insert("end", "No timed dictations yet.\n\n"
                               "Dictate a few times, then reopen this window.")
        else:
            avg, share = summary["avg"], summary["share"]
            names = {"stt": "Transcription (Groq)", "llm": "Formatting (LLM)  ",
                     "insert": "Insertion         "}
            text.insert("end", f"Last {summary['count']} dictations — average "
                               f"{avg['total']:.2f}s end-to-end\n\n")
            for s in ("stt", "llm", "insert"):
                bar = "█" * max(1, round(share[s] * self.BAR_W))
                text.insert("end", f"{names[s]}  {avg[s]:6.2f}s  {bar} {share[s]*100:4.0f}%\n")
            verdict = {"stt": "Groq transcription is your bottleneck — check your network; "
                              "try a pinned language instead of auto.",
                       "llm": "LLM formatting is your bottleneck — try a lighter model, "
                              "the groq provider, or check GPU offload in Ollama.",
                       "insert": "Text insertion is your bottleneck — odd; try "
                                 "insert_mode 'paste'."}[summary["bottleneck"]]
            text.insert("end", f"\n{verdict}\n\n")
            text.insert("end", "Recent dictations (newest first):\n")
            text.insert("end", f"{'time':<10}{'stt':>7}{'llm':>7}{'ins':>7}{'total':>8}  llm used\n")
            shown = 0
            for e in entries:
                tm = e.get("timings") or {}
                if not tm.get("total"):
                    continue
                ts = e.get("ts", "")[11:19]
                used = "yes" if tm.get("llm_used") else ("ERR" if tm.get("llm_error") else "no")
                text.insert("end",
                            f"{ts:<10}{tm.get('stt', 0):>6.2f}s{tm.get('llm', 0):>6.2f}s"
                            f"{tm.get('insert', 0):>6.2f}s{tm['total']:>7.2f}s  {used}\n")
                shown += 1
                if shown >= 25:
                    break
        text.configure(state="disabled")


class CorrectionsWindow:
    """Teach QuietFlow names and spellings: lines of  heard => should be"""

    def __init__(self, root: tk.Tk, store):
        self.store = store
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Corrections")
        self.win.geometry("460x480")
        self.win.minsize(400, 340)
        self.win.configure(bg=PILL_BG)

        tk.Label(self.win,
                 text="One per line:   what it heard  =>  what you meant\n"
                      "e.g.   shiv on => Siobhan       pie torch => PyTorch\n"
                      "Applied on every dictation, and the right-hand side also\n"
                      "biases transcription so it gets heard correctly next time.",
                 bg=PILL_BG, fg="#8e8e93", font=("Segoe UI", 9), justify="left"
                 ).pack(pady=(10, 4), padx=12, anchor="w")

        self.text = scrolledtext.ScrolledText(self.win, bg="#2c2c2e", fg=PILL_FG,
                                              insertbackground=PILL_FG,
                                              font=("Consolas", 11), borderwidth=0)
        self.text.pack(fill="both", expand=True, padx=12, pady=4)
        lines = [f"{k} => {v}" for k, v in self.store.corrections().items()]
        self.text.insert("1.0", "\n".join(lines))

        tk.Button(self.win, text="Save", command=self._save, bg=ACCENT_PROC,
                  fg="white", font=("Segoe UI", 10, "bold"), borderwidth=0,
                  padx=24, pady=6, cursor="hand2").pack(pady=10)

    def _save(self):
        mapping = {}
        for line in self.text.get("1.0", "end").splitlines():
            if "=>" in line:
                wrong, _, right = line.partition("=>")
            elif "->" in line:
                wrong, _, right = line.partition("->")
            else:
                continue
            wrong, right = wrong.strip(), right.strip()
            if wrong and right:
                mapping[wrong] = right
        self.store.save_corrections(mapping)
        self.win.title(f"QuietFlow — Corrections  (saved {len(mapping)})")
        self.win.after(1400, lambda: self.win.title("QuietFlow — Corrections"))


class SnippetsWindow:
    """Voice macros: lines of  trigger phrase  =>  text to insert."""

    def __init__(self, root: tk.Tk, store):
        self.store = store
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Snippets")
        self.win.geometry("540x500")
        self.win.minsize(440, 340)
        self.win.configure(bg=PILL_BG)

        tk.Label(self.win,
                 text="One per line:   trigger phrase  =>  text to insert\n"
                      "Say the trigger while dictating. Use \\n for a line break.\n"
                      "e.g.   my address => 1 Example St\\nSpringfield",
                 bg=PILL_BG, fg="#8e8e93", font=("Segoe UI", 9), justify="left"
                 ).pack(pady=(10, 4), padx=12, anchor="w")

        self.text = scrolledtext.ScrolledText(self.win, bg="#2c2c2e", fg=PILL_FG,
                                              insertbackground=PILL_FG,
                                              font=("Consolas", 11), borderwidth=0)
        self.text.pack(fill="both", expand=True, padx=12, pady=4)
        lines = []
        for k, v in self.store.snippets().items():
            lines.append(k + " => " + v.replace("\n", "\\n"))
        self.text.insert("1.0", "\n".join(lines))

        tk.Button(self.win, text="Save", command=self._save, bg=ACCENT_PROC,
                  fg="white", font=("Segoe UI", 10, "bold"), borderwidth=0,
                  padx=24, pady=6, cursor="hand2").pack(pady=10)

    def _save(self):
        mapping = {}
        for line in self.text.get("1.0", "end").splitlines():
            sep = "=>" if "=>" in line else ("->" if "->" in line else None)
            if not sep:
                continue
            trig, _, exp = line.partition(sep)
            trig = trig.strip()
            exp = exp.strip().replace("\\n", "\n")
            if trig and exp:
                mapping[trig] = exp
        self.store.save_snippets(mapping)
        self.win.title(f"QuietFlow — Snippets  (saved {len(mapping)})")
        self.win.after(1400, lambda: self.win.title("QuietFlow — Snippets"))


class SettingsWindow:
    """Edit every QuietFlow setting without hand-editing config.json.

    Grouped into scrollable sections; a fixed Save bar stays pinned at the
    bottom. The save logic round-trips each value back to its real type
    (ints stay ints, hotkeys stay lists) and keeps the old value on bad input.
    """

    PROVIDERS = ["ollama", "groq", "openrouter"]
    STRENGTHS = ["verbatim", "light", "standard", "concise", "polished"]
    HOTKEY_MODES = ["hold", "toggle"]
    INSERT_MODES = ["auto", "paste", "type"]
    POSITIONS = ["bottom-center", "bottom-left", "bottom-right",
                 "top-center", "top-left", "top-right", "center"]
    LOCAL_MODELS = ["tiny", "base", "small", "medium"]
    STT_ENGINES = ["auto", "faster-whisper", "onnx"]
    STT_MODES = ["cloud", "offline", "custom"]

    def __init__(self, root: tk.Tk, cfg: dict, on_save):
        self.cfg = cfg
        self.on_save = on_save
        self.vars = {}
        self.dev_map = {}

        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Settings")
        self.win.geometry("600x680")
        self.win.minsize(520, 480)
        self.win.configure(bg=PILL_BG)

        head = tk.Frame(self.win, bg=PILL_BG)
        head.pack(fill="x", padx=20, pady=(16, 8))
        tk.Label(head, text="Settings", bg=PILL_BG, fg=PILL_FG,
                 font=(UI_FONT, 16, "bold")).pack(anchor="w")
        tk.Label(head, text="Everything from config.json, editable here.",
                 bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 9)).pack(anchor="w")

        # Fixed footer first, so the Save button never scrolls away.
        footer = tk.Frame(self.win, bg=PILL_BG)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, bg=LINE_BG, height=1).pack(fill="x")
        self.status = tk.Label(footer, text="Hotkey, provider & audio changes "
                               "apply after a restart.", bg=PILL_BG, fg=MUTED_FG,
                               font=(UI_FONT, 8))
        self.status.pack(side="left", padx=20, pady=12)
        make_button(footer, "Save", self._save, primary=True).pack(
            side="right", padx=20, pady=10)
        make_button(footer, "Test formatting", self._test_formatting).pack(
            side="right", padx=(0, 4), pady=10)

        # Scrollable body.
        body = tk.Frame(self.win, bg=PILL_BG)
        body.pack(side="top", fill="both", expand=True)
        self.canvas = tk.Canvas(body, bg=PILL_BG, highlightthickness=0)
        sb = tk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=PILL_BG)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>",
                        lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._win_id, width=e.width))
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))
        # <Leave> won't fire if the window is destroyed while the pointer is still
        # over it, which would leave a dead global wheel binding that breaks scroll
        # everywhere. Drop it on destroy too.
        self.win.bind("<Destroy>", self._drop_wheel)
        self.inner.grid_columnconfigure(0, minsize=190)
        self.inner.grid_columnconfigure(2, weight=1)
        self._row = 0

        self._section("Formatting & models")
        self._dropdown("Provider", "llm_provider", self.PROVIDERS)
        self._groq_key_row()
        self._key_sync_row()
        self._entry("Formatting model", "llm_model", hint="'auto' or a model id")
        self._entry("Answer model", "answer_model", hint="for the Ask hotkey")
        self._entry("Vision model", "vision_model",
                    hint="vision-capable (llama3.1 can't see images)")
        self._dropdown("Cleanup strength", "cleanup_strength", self.STRENGTHS,
                       hint="Verbatim keeps everything → Polished rewrites into tight prose")
        self._check("Format with the LLM", "format_with_llm",
                    hint="off = raw transcripts")
        self._entry("STT model", "stt_model")
        self._entry("Language", "language", hint="'auto' or en, es, fr…")
        self._entry("Ollama URL", "ollama_url")
        self._entry("Ollama keep-alive", "ollama_keep_alive", hint="e.g. 30m")
        self._entry("LLM timeout (s)", "llm_timeout_seconds", kind="int")

        self._section("Hotkeys & input")
        self._entry("Dictation hotkey", "hotkey", kind="keys", hint="e.g. ctrl, windows")
        self._entry("Ask hotkey", "ask_hotkey", kind="keys",
                    hint="+ Shift held = new conversation")
        self._entry("Ask + screen hotkey", "ask_screen_hotkey", kind="keys")
        self._dropdown("Hotkey mode", "hotkey_mode", self.HOTKEY_MODES,
                       hint="hold = push-to-talk")
        self._dropdown("Insert mode", "insert_mode", self.INSERT_MODES)
        self._device_dropdown("Microphone", "input_device")
        self._check("Restore clipboard after paste", "restore_clipboard")

        self._section("Behavior")
        self._dropdown("Overlay position", "overlay_position", self.POSITIONS)
        self._dropdown("Answer display", "answer_display", ["box", "insert"],
                       hint="box = pop-up panel; insert = type at cursor")
        self._dropdown("Answer box position", "answer_box_position", self.POSITIONS)
        self._check("Highlight answers on screen", "screen_highlights",
                    hint="screen asks can point at regions")
        self._entry("Your name (email sign-off)", "user_name")
        self._check("Show timings on the pill", "show_timings")
        self._check("Email mode (keyword + auto)", "email_mode_enabled")
        self._check("Auto-format email in mail apps", "email_auto")
        self._check("Raw text in terminals", "terminal_raw")
        self._check("Voice snippets", "snippets_enabled")
        self._check("Screenshot questions (vision)", "vision_enabled")
        self._check("Sound cues", "sound_cues")
        self._entry("Typing speed (WPM)", "typing_wpm", kind="int",
                    hint="for 'time saved' stats")

        self._section("Audio & recording")
        self._check("Speech gate (VAD)", "vad_enabled", hint="drops silent clips")
        self._entry("VAD threshold", "vad_threshold", kind="float",
                    hint="0–1, higher = stricter")
        self._entry("VAD min speech (ms)", "vad_min_speech_ms", kind="int")
        self._entry("Silence floor (RMS)", "silence_rms", kind="int")
        self._entry("Sample rate (Hz)", "sample_rate", kind="int")
        self._entry("Max recording (s)", "max_recording_seconds", kind="int")
        self._entry("Min recording (s)", "min_recording_seconds", kind="float")
        self._entry("Double-tap lock (s)", "double_tap_seconds", kind="float",
                    hint="0 disables")
        self._entry("Tap max (s)", "tap_max_seconds", kind="float")

        self._section("Offline & local STT")
        self._dropdown("STT mode", "stt_mode", self.STT_MODES,
                       hint="cloud = Groq; offline = on-device; custom = your HTTP endpoint")
        self._entry("Custom STT URL", "stt_custom_url",
                    hint='POST audio/wav → {"text": "..."}')
        self._check("Offline mode — local Whisper + Ollama, no cloud", "offline_mode",
                    hint="fully private; overrides custom STT")
        self._dropdown("Local STT engine", "local_stt_engine", self.STT_ENGINES)
        self._dropdown("Local model size", "local_stt_model", self.LOCAL_MODELS)
        self._entry("ONNX model override", "local_stt_onnx_model",
                    hint="blank = Whisper by size")
        self._check("Cloud fallback → local Whisper", "stt_local_fallback",
                    hint="when Groq is down")
        self._hardware_row()

        self._section("Updates")
        self._check("Auto-update", "auto_update")
        self._entry("Update check (min)", "update_check_minutes", kind="int",
                    hint="0 disables")
        self._entry("Update branch", "update_branch")

    # ---- Groq key (goes to .env, not config.json) ----
    def _groq_key_row(self):
        from app import config as _cfg
        has = bool(_cfg.groq_api_key())
        r = tk.Frame(self.inner, bg=PILL_BG)
        r.grid(row=self._row, column=0, columnspan=3, sticky="we", pady=1)
        tk.Label(r, text="Groq API key", bg=PILL_BG, fg=PILL_FG, font=(UI_FONT, 10),
                 width=22, anchor="w").pack(side="left")
        self.groq_key_var = tk.StringVar()
        tk.Entry(r, textvariable=self.groq_key_var, show="•", bg=PANEL_BG, fg=PILL_FG,
                 insertbackground=PILL_FG, relief="flat", width=26).pack(side="left")
        tk.Label(r, text=("set — paste to replace" if has else "not set — needed for online"),
                 bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8)).pack(side="left", padx=(8, 0))
        self._row += 1

    def _write_env_key(self, key: str):
        """Persist the Groq key to .env.

        Delegates to secrets.write_local_keys so there is one .env writer in the
        codebase rather than three subtly different ones: this path used to drop
        `export `-prefixed lines on the floor and left the file world-readable.
        """
        from app import secrets as _secrets
        _secrets.write_local_keys({"GROQ_API_KEY": key})

    # ---- cross-machine key sync (app/secrets.py) ----
    def _key_sync_row(self):
        bar = tk.Frame(self.inner, bg=PILL_BG)
        bar.grid(row=self._row, column=0, columnspan=3, sticky="w", pady=(8, 2))
        make_button(bar, "Sync keys to GitHub", self._push_keys, small=True).pack(side="left")
        make_button(bar, "Pull keys now", self._pull_keys, small=True).pack(
            side="left", padx=(8, 0))
        self._row += 1
        self.sync_label = tk.Label(
            self.inner,
            text="Keeps your API keys in a private GitHub gist, so a new laptop with "
                 "`gh auth login` already done picks them up on first run.",
            bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8), justify="left",
            anchor="w", wraplength=540)
        self.sync_label.grid(row=self._row, column=0, columnspan=3, sticky="w",
                             padx=(2, 0), pady=(0, 2))
        self._row += 1

    def _sync_busy(self, text):
        self.sync_label.configure(text=text, fg=MUTED_FG)
        self.win.update_idletasks()

    def _sync_done(self, ok, msg):
        try:
            self.win.after(0, lambda: self.sync_label.configure(
                text=msg, fg=ACCENT_OK if ok else ACCENT_REC))
        except Exception:
            pass  # window closed while the network call was in flight

    def _push_keys(self):
        """Upload this machine's keys to the private gist (explicit user action)."""
        self._sync_busy("Uploading to a private gist…")

        def work():
            from app import config as _cfg
            from app import secrets as _secrets
            try:
                if not _secrets.gh_can_gist():
                    self._sync_done(False, "The GitHub CLI needs the 'gist' scope. Run:  "
                                           "gh auth refresh -h github.com -s gist")
                    return
                keys = {k: v for k, v in _secrets.current_env_keys().items() if v}
                gid, msg = _secrets.push(keys, self.cfg.get("secrets_gist_id") or None)
                if gid:
                    self.cfg["secrets_gist_id"] = gid
                    _cfg.save_config(self.cfg)
                self._sync_done(bool(gid), msg)
            except Exception as e:
                self._sync_done(False, f"{type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _pull_keys(self):
        """Force-pull keys from the gist, overwriting what this machine has."""
        self._sync_busy("Fetching from your GitHub account…")

        def work():
            from app import config as _cfg
            from app import secrets as _secrets
            try:
                if self.cfg.get("offline_mode"):
                    # force=True bypasses the local-wins rule (that is the point of
                    # the button) but must NOT bypass offline mode, which is a
                    # promise of zero network calls.
                    self._sync_done(False, "Offline mode is on - turn it off to sync keys.")
                    return
                changed, msg = _secrets.sync_into_env(self.cfg, force=True, budget_seconds=45)
                if changed:
                    _cfg.load_env(override=True)
                    _cfg.save_config(self.cfg)  # persists a newly discovered gist id
                self._sync_done(changed, msg)
            except Exception as e:
                self._sync_done(False, f"{type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    # ---- offline / hardware ----
    def _hardware_row(self):
        bar = tk.Frame(self.inner, bg=PILL_BG)
        bar.grid(row=self._row, column=0, columnspan=3, sticky="w", pady=(8, 2))
        make_button(bar, "Check my hardware", self._check_hardware, small=True).pack(side="left")
        make_button(bar, "Install engine", self._install_engine, small=True).pack(
            side="left", padx=(8, 0))
        self._row += 1
        self.hw_label = tk.Label(self.inner, text="Detects CPU / RAM / GPU and suggests an "
                                 "engine + model size for this machine.", bg=PILL_BG,
                                 fg=MUTED_FG, font=(UI_FONT, 8), justify="left",
                                 anchor="w", wraplength=540)
        self.hw_label.grid(row=self._row, column=0, columnspan=3, sticky="w",
                           padx=(2, 0), pady=(0, 2))
        self._row += 1

    def _check_hardware(self):
        try:
            from app import hardware
            rec = hardware.recommend()
        except Exception as e:
            self.hw_label.configure(text=f"Hardware check failed: {type(e).__name__}",
                                    fg=ACCENT_REC)
            return
        if "local_stt_engine" in self.vars:
            self.vars["local_stt_engine"][1].set(rec["engine"])
        if "local_stt_model" in self.vars:
            self.vars["local_stt_model"][1].set(rec["recommended_size"])
        self.hw_label.configure(
            text=rec["summary"] + "\nInstall:  pip install " + rec["pip"], fg=ACCENT_OK)

    def _install_engine(self):
        engine = (self.vars["local_stt_engine"][1].get()
                  if "local_stt_engine" in self.vars else "auto")
        if engine == "auto":
            engine = "faster-whisper"
        self.hw_label.configure(text=f"Installing {engine}… this can take a minute.",
                                fg=MUTED_FG)
        self.win.update_idletasks()

        def work():
            try:
                from app import local_stt
                ok, msg = local_stt.install(engine)
            except Exception as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            try:
                self.win.after(0, lambda: self.hw_label.configure(
                    text=msg, fg=ACCENT_OK if ok else ACCENT_REC))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    # ---- scrolling ----
    def _wheel(self, e):
        try:
            self.canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        except Exception:
            pass

    # ---- row builders ----
    def _section(self, title):
        if self._row:
            tk.Frame(self.inner, bg=LINE_BG, height=1).grid(
                row=self._row, column=0, columnspan=3, sticky="ew",
                pady=(16, 0), padx=(2, 14))
            self._row += 1
        tk.Label(self.inner, text=title.upper(), bg=PILL_BG, fg=ACCENT_PROC,
                 font=(UI_FONT, 9, "bold")).grid(row=self._row, column=0, columnspan=3,
                                                 sticky="w", pady=(10, 4), padx=(2, 0))
        self._row += 1

    def _label(self, text, hint=None):
        tk.Label(self.inner, text=text, bg=PILL_BG, fg=PILL_FG, font=(UI_FONT, 10),
                 anchor="w").grid(row=self._row, column=0, sticky="w", pady=3, padx=(2, 8))
        if hint:
            tk.Label(self.inner, text=hint, bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8),
                     anchor="w").grid(row=self._row, column=2, sticky="w", padx=(10, 0))

    def _entry(self, label, key, kind="str", hint=None):
        self._label(label, hint)
        val = self.cfg.get(key, "")
        if kind == "keys" and isinstance(val, list):
            val = ", ".join(val)
        var = tk.StringVar(value="" if val is None else str(val))
        self.vars[key] = (kind, var)
        tk.Entry(self.inner, textvariable=var, bg=PANEL_BG, fg=PILL_FG,
                 insertbackground=PILL_FG, font=(UI_FONT, 10), width=22,
                 relief="flat").grid(row=self._row, column=1, sticky="w",
                                     pady=3, padx=(8, 0), ipady=3)
        self._row += 1

    def _dropdown(self, label, key, options, hint=None):
        self._label(label, hint)
        var = tk.StringVar(value=str(self.cfg.get(key, options[0])))
        self.vars[key] = ("str", var)
        om = tk.OptionMenu(self.inner, var, *options)
        style_optionmenu(om)
        om.configure(width=19)
        om.grid(row=self._row, column=1, sticky="w", pady=3, padx=(8, 0))
        self._row += 1

    def _device_dropdown(self, label, key):
        devices = list_input_devices()
        default = "(system default)"
        self.dev_map = {default: None}
        names = [default]
        for idx, nm in devices:
            self.dev_map[nm] = idx
            names.append(nm)
        cur = self.cfg.get(key)
        current = default
        if cur is not None:
            match = next((nm for nm, idx in self.dev_map.items() if idx == cur), None)
            if match is None:  # configured device isn't enumerable right now — preserve it
                match = f"{cur}: (saved device)"
                self.dev_map[match] = cur
                names.append(match)
            current = match
        self._label(label, None if devices else "no mics detected")
        var = tk.StringVar(value=current)
        self.vars[key] = ("device", var)
        om = tk.OptionMenu(self.inner, var, *names)
        style_optionmenu(om)
        om.configure(width=19)
        om.grid(row=self._row, column=1, sticky="w", pady=3, padx=(8, 0))
        self._row += 1

    def _check(self, label, key, hint=None):
        var = tk.BooleanVar(value=bool(self.cfg.get(key, False)))
        self.vars[key] = ("bool", var)
        tk.Checkbutton(self.inner, text=label, variable=var, bg=PILL_BG, fg=PILL_FG,
                       selectcolor=PANEL_BG, activebackground=PILL_BG,
                       activeforeground=PILL_FG, font=(UI_FONT, 10), anchor="w"
                       ).grid(row=self._row, column=0, columnspan=2, sticky="w", pady=2)
        if hint:
            tk.Label(self.inner, text=hint, bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8),
                     anchor="w").grid(row=self._row, column=2, sticky="w", padx=(10, 0))
        self._row += 1

    def _drop_wheel(self, event=None):
        if event is not None and event.widget is not self.win:
            return  # a child widget was destroyed, not the window itself
        try:
            self.win.unbind_all("<MouseWheel>")
        except Exception:
            pass

    # ---- test the formatting model without leaving Settings ----
    def _test_formatting(self):
        """Probe the currently-selected provider/model so a broken Ollama or a
        missing/invalid key surfaces here, not silently mid-dictation. Runs the
        already-built pipeline.check_llm on a background thread."""
        self.status.configure(text="Testing formatting…", fg=MUTED_FG)
        cur = dict(self.cfg)
        for k in ("llm_provider", "offline_mode", "llm_model", "ollama_url"):
            if k in self.vars:
                kind, var = self.vars[k]
                v = var.get()
                cur[k] = bool(v) if kind == "bool" else str(v).strip()

        def work():
            try:
                from app import pipeline, config as cfgmod
                provider = ("ollama" if cur.get("offline_mode")
                            else str(cur.get("llm_provider", "ollama")).lower())
                ok, msg = pipeline.check_llm(provider, cur, cfgmod.api_keys())
            except Exception as e:  # never let the probe crash the window
                ok, msg = False, f"test failed ({type(e).__name__})"
            self.win.after(0, lambda: self.status.configure(
                text=("✓ " if ok else "✗ ") + msg, fg=ACCENT_OK if ok else ACCENT_REC))

        threading.Thread(target=work, daemon=True).start()

    # ---- save ----
    def _save(self):
        updates = {}
        for key, (kind, var) in self.vars.items():
            raw = var.get()
            try:
                if kind == "bool":
                    updates[key] = bool(raw)
                elif kind == "keys":
                    updates[key] = [p.strip().lower() for p in
                                    str(raw).replace("+", ",").split(",") if p.strip()]
                elif kind == "int":
                    s = str(raw).strip()
                    updates[key] = int(round(float(s))) if s else self.cfg.get(key)
                elif kind == "float":
                    s = str(raw).strip()
                    updates[key] = float(s) if s else self.cfg.get(key)
                elif kind == "device":
                    updates[key] = self.dev_map.get(str(raw))
                else:
                    updates[key] = str(raw).strip()
            except (ValueError, TypeError):
                updates[key] = self.cfg.get(key)  # bad input → keep the old value
        # Groq key lives in .env, not config.json — write it if the user typed one.
        newkey = getattr(self, "groq_key_var", None)
        if newkey is not None and newkey.get().strip():
            try:
                self._write_env_key(newkey.get().strip())
                from app import config as _cfg
                # override=True is load-bearing: GROQ_API_KEY is already in
                # os.environ from startup, and python-dotenv will NOT replace an
                # existing value. Without it the new key was written to .env and
                # then ignored until the next restart, so rotating a key looked
                # like it saved but changed nothing.
                if not self._write_env_key(newkey.get().strip()):
                    self.status.configure(
                        text="Couldn't save the key - see the log.", fg=ACCENT_REC)
                    return
                _cfg.load_env(override=True)
            except Exception as e:
                self.status.configure(text=f"Couldn't save key: {e}", fg=ACCENT_REC)
                return
        self.on_save(updates)
        self.status.configure(text="Saved ✓", fg=ACCENT_OK)
        self.win.after(900, self.win.destroy)


class ShortcutsWindow:
    """Read-only cheat sheet. Surfaces the hotkeys, gestures, and voice commands
    that otherwise live only in the README — built from the live config so the
    hotkeys shown always match what's actually bound."""

    def __init__(self, root, cfg):
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Shortcuts & tips")
        self.win.geometry("470x540")
        self.win.configure(bg=PILL_BG)

        fmt = hotkey_label

        wrap = tk.Frame(self.win, bg=PILL_BG)
        wrap.pack(fill="both", expand=True, padx=22, pady=16)
        tk.Label(wrap, text="Shortcuts & tips", bg=PILL_BG, fg=PILL_FG,
                 font=(UI_FONT, 15, "bold")).pack(anchor="w")

        def section(title):
            tk.Label(wrap, text=title.upper(), bg=PILL_BG, fg=ACCENT_PROC,
                     font=(UI_FONT, 9, "bold")).pack(anchor="w", pady=(14, 3))

        def row(term, desc):
            r = tk.Frame(wrap, bg=PILL_BG)
            r.pack(fill="x", anchor="w", pady=1)
            tk.Label(r, text=term, bg=PILL_BG, fg=PILL_FG, font=(UI_FONT, 10, "bold"),
                     width=18, anchor="w").pack(side="left")
            tk.Label(r, text=desc, bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 10),
                     anchor="w", justify="left", wraplength=270).pack(
                         side="left", fill="x", expand=True)

        section("Hold to talk")
        row(fmt(cfg.get("hotkey", ["ctrl", "windows"])),
            "Dictate — release to insert. Double-tap to lock hands-free.")
        ask = cfg.get("ask_hotkey")
        if ask:
            row(fmt(ask), "Ask a question — the answer pops up in its own box; "
                          "ask again to follow up in the same conversation")
            if "shift" not in {str(k).lower() for k in ask}:
                row(fmt(list(ask) + ["shift"]),
                    "Ask in a NEW chat (forgets the conversation)")
        if cfg.get("ask_screen_hotkey"):
            row(fmt(cfg.get("ask_screen_hotkey")),
                "Ask about your screen — 'where is …?' answers can highlight "
                "regions on screen")
        row("Esc", "Cancel recording / dismiss the answer box")

        section("Say while dictating")
        row('"new email …"', 'Force email formatting (or "compose email …")')
        row('"answer this …"', "Ask a question on the dictation key")
        row('"new line"', 'Insert a line break ("new paragraph" for a blank line)')

        section("From the tray icon")
        row("History", "Copy, edit, or delete past dictations")
        row("Dictionary", "Names, jargon, and acronyms to spell consistently")
        row("Corrections", "Teach it how a word should be heard/spelled")
        row("Snippets", "Expand a spoken trigger into canned text")
        row("Cleanup strength", "Verbatim → Light → Standard → Concise → Polished")

        make_button(wrap, "Close", self.win.destroy, primary=True).pack(
            anchor="e", pady=(18, 0))


class SetupWizard:
    """First-run helper: choose Cloud or Offline, set it up, test the mic.

    Cloud   -> paste a Groq key (or leave blank to skip and set it later).
    Offline -> survey the machine, recommend an engine + model size, install it
               here, and point you at Ollama. on_done gets a result dict the app
               applies (key/provider, or offline_mode/engine/model).
    """

    PROVIDERS = ["groq", "ollama", "openrouter"]
    ENGINES = ["auto", "faster-whisper", "onnx"]
    SIZES = ["tiny", "base", "small", "medium"]

    def __init__(self, root: tk.Tk, cfg: dict, env_path, on_done):
        self.cfg = cfg
        self.env_path = env_path
        self.on_done = on_done
        self.win = tk.Toplevel(root)
        self.win.title("Welcome to QuietFlow")
        self.win.geometry("500x560")
        self.win.minsize(460, 520)
        self.win.configure(bg=PILL_BG)
        self.win.attributes("-topmost", True)

        tk.Label(self.win, text="Welcome to QuietFlow", bg=PILL_BG, fg=PILL_FG,
                 font=(UI_FONT, 16, "bold")).pack(pady=(18, 2))
        tk.Label(self.win, text="Pick how it runs — you can change this any time.",
                 bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 9)).pack(pady=(0, 12))

        self.mode = tk.StringVar(value="offline" if cfg.get("offline_mode") else "cloud")
        modebar = tk.Frame(self.win, bg=PILL_BG)
        modebar.pack(fill="x", padx=24)
        for val, text in (("cloud", "Cloud (Groq) — fastest, needs a free key"),
                          ("offline", "Offline (local) — private, runs on your PC")):
            tk.Radiobutton(modebar, text=text, variable=self.mode, value=val,
                           command=self._switch_mode, bg=PILL_BG, fg=PILL_FG,
                           selectcolor=PANEL_BG, activebackground=PILL_BG,
                           activeforeground=PILL_FG, font=(UI_FONT, 10), anchor="w"
                           ).pack(fill="x", pady=1)

        langbar = tk.Frame(self.win, bg=PILL_BG)
        langbar.pack(fill="x", padx=24, pady=(8, 0))
        tk.Label(langbar, text="Language", bg=PILL_BG, fg=PILL_FG,
                 font=(UI_FONT, 10)).pack(side="left")
        self.lang_var = tk.StringVar(value=str(cfg.get("language", "auto")))
        tk.Entry(langbar, textvariable=self.lang_var, width=8, bg=PANEL_BG, fg=PILL_FG,
                 insertbackground=PILL_FG, relief="flat").pack(side="left", padx=(8, 6))
        tk.Label(langbar, text="'auto', or a code like en, es, fr", bg=PILL_BG, fg=MUTED_FG,
                 font=(UI_FONT, 8)).pack(side="left")

        self.body = tk.Frame(self.win, bg=PILL_BG)
        self.body.pack(fill="both", expand=True, padx=24, pady=(10, 0))
        self._build_cloud()
        self._build_offline()

        self.mic_lbl = tk.Label(self.win, text="", bg=PILL_BG, fg=MUTED_FG,
                                font=(UI_FONT, 9))
        self.mic_lbl.pack(fill="x", padx=24)
        bar = tk.Frame(self.win, bg=PILL_BG)
        bar.pack(pady=12)
        make_button(bar, "Test microphone", self._test_mic).pack(side="left", padx=6)
        make_button(bar, "Save & start", self._save, ok=True).pack(side="left", padx=6)

        self._switch_mode()

    # ---- panels ----
    def _build_cloud(self):
        self.cloud = tk.Frame(self.body, bg=PILL_BG)
        tk.Label(self.cloud, text="Groq API key  (console.groq.com/keys)", bg=PILL_BG,
                 fg=PILL_FG, font=(UI_FONT, 10), anchor="w").pack(fill="x")
        self.key_var = tk.StringVar(value="")
        tk.Entry(self.cloud, textvariable=self.key_var, show="*", bg=PANEL_BG, fg=PILL_FG,
                 insertbackground=PILL_FG, font=(UI_FONT, 10), relief="flat"
                 ).pack(fill="x", pady=(2, 2), ipady=3)
        tk.Label(self.cloud, text="Leave blank to skip — paste it later in Settings or .env.",
                 bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8), anchor="w").pack(fill="x", pady=(0, 10))
        tk.Label(self.cloud, text="Formatting provider", bg=PILL_BG, fg=PILL_FG,
                 font=(UI_FONT, 10), anchor="w").pack(fill="x")
        self.prov_var = tk.StringVar(value=str(self.cfg.get("llm_provider", "groq")))
        om = tk.OptionMenu(self.cloud, self.prov_var, *self.PROVIDERS)
        style_optionmenu(om)
        om.pack(fill="x", pady=(2, 6))

    def _build_offline(self):
        self.offline = tk.Frame(self.body, bg=PILL_BG)
        tk.Label(self.offline, text="Runs fully on your PC: local Whisper for speech + "
                 "Ollama Gemma 4 for formatting. Nothing leaves the machine.",
                 bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 9), anchor="w", justify="left",
                 wraplength=440).pack(fill="x")
        make_button(self.offline, "Check my hardware", self._check_hw, small=True).pack(
            anchor="w", pady=(10, 4))
        self.hw_lbl = tk.Label(self.offline, text="Detects CPU / RAM / GPU and picks a model "
                               "size that fits.", bg=PILL_BG, fg=MUTED_FG, font=(UI_FONT, 8),
                               anchor="w", justify="left", wraplength=440)
        self.hw_lbl.pack(fill="x")
        row = tk.Frame(self.offline, bg=PILL_BG)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text="Engine", bg=PILL_BG, fg=PILL_FG, font=(UI_FONT, 10)).pack(side="left")
        self.eng_var = tk.StringVar(value=str(self.cfg.get("local_stt_engine", "auto")))
        eom = tk.OptionMenu(row, self.eng_var, *self.ENGINES)
        style_optionmenu(eom)
        eom.configure(width=13)
        eom.pack(side="left", padx=(8, 16))
        tk.Label(row, text="Size", bg=PILL_BG, fg=PILL_FG, font=(UI_FONT, 10)).pack(side="left")
        self.size_var = tk.StringVar(value=str(self.cfg.get("local_stt_model", "base")))
        som = tk.OptionMenu(row, self.size_var, *self.SIZES)
        style_optionmenu(som)
        som.configure(width=9)
        som.pack(side="left", padx=(8, 0))
        make_button(self.offline, "Download / install engine", self._install, small=True).pack(
            anchor="w", pady=(10, 4))
        self.dl_lbl = tk.Label(self.offline, text="Also install Ollama, then run:  "
                               "ollama pull gemma3:4b", bg=PILL_BG, fg=MUTED_FG,
                               font=(UI_FONT, 8), anchor="w", justify="left", wraplength=440)
        self.dl_lbl.pack(fill="x")

    def _switch_mode(self):
        for w in self.body.winfo_children():
            w.pack_forget()
        panel = self.offline if self.mode.get() == "offline" else self.cloud
        panel.pack(fill="both", expand=True)

    # ---- offline actions ----
    def _check_hw(self):
        try:
            from app import hardware
            rec = hardware.recommend()
        except Exception as e:
            self.hw_lbl.configure(text=f"Hardware check failed: {type(e).__name__}", fg=ACCENT_REC)
            return
        self.eng_var.set(rec["engine"])
        self.size_var.set(rec["recommended_size"])
        self.hw_lbl.configure(text=rec["summary"], fg=ACCENT_OK)

    def _install(self):
        engine = self.eng_var.get()
        if engine == "auto":
            engine = "faster-whisper"
        self.dl_lbl.configure(text=f"Installing {engine}… this can take a minute.", fg=MUTED_FG)
        self.win.update_idletasks()

        result = {}

        def work():
            try:
                from app import local_stt
                ok, msg = local_stt.install(engine)
            except Exception as e:
                ok, msg = False, f"{type(e).__name__}: {e}"
            result["r"] = (msg + "  The Whisper model downloads on your first dictation.",
                           ACCENT_OK if ok else ACCENT_REC)

        # Same reason as _test_mic: the wizard runs inside wait_window before
        # mainloop() exists, where a cross-thread after() raises. The try/except
        # here stopped the crash but not the symptom -- the label simply never
        # updated, so a minutes-long install looked like it did nothing.
        def poll():
            if "r" in result:
                text, fg = result["r"]
                try:
                    self.dl_lbl.configure(text=text, fg=fg)
                except Exception:
                    pass
                return
            try:
                if self.win.winfo_exists():
                    self.win.after(200, poll)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        self.win.after(200, poll)

    # ---- shared ----
    def _test_mic(self):
        """Record ~0.8s and report the level.

        The result is handed back through a dict polled from the MAIN thread, not
        by calling `after()` from the worker. That distinction matters here more
        than anywhere else in the app: the first-run wizard runs inside
        `wait_window` *before* `mainloop()` has ever been entered, and a
        cross-thread `after()` in that state raises "main thread is not in main
        loop". The exception killed the worker, so the very first button a new
        user presses on a new machine silently never reported anything.
        """
        self.mic_lbl.configure(text="Listening for 1 second…", fg=MUTED_FG)
        result = {}

        def work():
            try:
                import numpy as np
                import sounddevice as sd
                rec = sd.rec(int(0.8 * 16000), samplerate=16000, channels=1, dtype="int16")
                sd.wait()  # ~0.8s — off the Tk thread so the wizard doesn't freeze
                level = float(np.sqrt(np.mean(np.square(rec.astype("float32")))))
                if level > 60:
                    result["r"] = (f"Microphone works (level {level:.0f}).", ACCENT_OK)
                else:
                    result["r"] = ("Very quiet — speak up or check the mic.", ACCENT_REC)
            except Exception as e:
                result["r"] = (f"Mic test failed: {type(e).__name__}", ACCENT_REC)

        def poll():
            if "r" in result:
                text, fg = result["r"]
                try:
                    self.mic_lbl.configure(text=text, fg=fg)
                except Exception:
                    pass          # wizard closed while the mic was still recording
                return
            try:
                if self.win.winfo_exists():
                    self.win.after(120, poll)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        self.win.after(120, poll)   # scheduled from the main thread: always safe

    def _save(self):
        lang = self.lang_var.get().strip() or "auto"
        if self.mode.get() == "offline":
            self.on_done({"offline": True, "engine": self.eng_var.get(),
                          "model": self.size_var.get(), "language": lang})
            self.win.destroy()
            return
        key = self.key_var.get().strip()
        provider = self.prov_var.get().strip()
        if key:
            try:
                self._write_env(key)
            except Exception as e:
                self.mic_lbl.configure(text=f"Couldn't write .env: {e}", fg=ACCENT_REC)
                return
        self.on_done({"offline": False, "key": key, "provider": provider, "language": lang})
        self.win.destroy()

    def _write_env(self, key: str) -> bool:
        """Persist the Groq key the wizard collected.

        This was a THIRD hand-rolled .env writer with the same flaws as the other
        two: a single non-UTF-8 byte destroyed every other line in the file, and
        the freshly created secrets file was left with default permissions. It is
        the .env that actually gets created on a new machine, so it is the one
        that most needed the hardening. Now there really is one writer.
        """
        from pathlib import Path

        from app import secrets as _secrets
        return _secrets.write_local_keys({"GROQ_API_KEY": key},
                                         path=Path(self.env_path))


class CalibrationWindow:
    """Mic calibration: pick a device, watch a live meter, measure the room
    and your voice, and apply an auto-tuned VAD threshold."""

    def __init__(self, root: tk.Tk, cfg: dict, on_save):
        from app import calibrate
        self.cal = calibrate
        self.cfg = cfg
        self.on_save = on_save
        self.win = tk.Toplevel(root)
        self.win.title("QuietFlow — Mic calibration")
        self.win.geometry("460x420")
        self.win.minsize(420, 380)
        self.win.configure(bg=PILL_BG)

        self._level = 0
        self._stream = None
        self._meter_job = None
        self.noise_rms = None
        self.speech_rms = None
        self.speech_peak = 0
        self.rec_threshold = float(cfg.get("vad_threshold", 0.5))

        # device picker
        self.devices = self._list_inputs()
        tk.Label(self.win, text="Microphone", bg=PILL_BG, fg=PILL_FG,
                 font=("Segoe UI", 10), anchor="w").pack(fill="x", padx=16, pady=(14, 0))
        names = [d[1] for d in self.devices] or ["(default)"]
        cur = cfg.get("input_device")
        default_name = names[0]
        for idx, nm in self.devices:
            if idx == cur:
                default_name = nm
        self.dev_var = tk.StringVar(value=default_name)
        om = tk.OptionMenu(self.win, self.dev_var, *names, command=lambda _v: self._restart_meter())
        style_optionmenu(om)
        om.pack(fill="x", padx=16, pady=(2, 10))

        # live meter
        tk.Label(self.win, text="Live level", bg=PILL_BG, fg="#8e8e93",
                 font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=16)
        self.meter = tk.Canvas(self.win, width=420, height=22, bg="#2c2c2e",
                               highlightthickness=0)
        self.meter.pack(padx=16, pady=(2, 12))

        bar = tk.Frame(self.win, bg=PILL_BG)
        bar.pack(pady=4)
        tk.Button(bar, text="Measure room (stay silent)", command=self._measure_room,
                  bg="#3a3a3c", fg=PILL_FG, font=("Segoe UI", 9), borderwidth=0,
                  padx=12, pady=5, cursor="hand2").pack(side="left", padx=5)
        tk.Button(bar, text="Test my voice (speak)", command=self._measure_voice,
                  bg="#3a3a3c", fg=PILL_FG, font=("Segoe UI", 9), borderwidth=0,
                  padx=12, pady=5, cursor="hand2").pack(side="left", padx=5)

        self.status = tk.Label(self.win, text="Measure the room, then test your voice.",
                               bg=PILL_BG, fg="#8e8e93", font=("Segoe UI", 9),
                               wraplength=420, justify="left")
        self.status.pack(fill="x", padx=16, pady=10)

        tk.Button(self.win, text="Apply", command=self._apply, bg=ACCENT_OK, fg="white",
                  font=("Segoe UI", 10, "bold"), borderwidth=0, padx=28, pady=6,
                  cursor="hand2").pack(pady=(0, 12))

        self.win.bind("<Destroy>", lambda e: self._stop_meter())
        self._start_meter()

    def _list_inputs(self):
        return list_input_devices()

    def _selected_device(self):
        name = self.dev_var.get()
        for idx, nm in self.devices:
            if nm == name:
                return idx
        return None

    # ---- live meter ----
    def _start_meter(self):
        try:
            import numpy as np
            import sounddevice as sd

            def cb(indata, frames, t, status):
                self._level = self.cal.rms(np.asarray(indata, dtype="int16").tobytes())

            self._stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16",
                                          device=self._selected_device(), callback=cb)
            self._stream.start()
        except Exception as e:
            self.status.configure(text=f"Meter unavailable: {type(e).__name__}")
            self._stream = None
        self._tick_meter()

    def _tick_meter(self):
        try:
            pct = self.cal.level_0_100(self._level)
            self.meter.delete("all")
            w = int(420 * pct / 100)
            color = ACCENT_REC if pct > 92 else (ACCENT_OK if pct > 8 else "#3a3a3c")
            self.meter.create_rectangle(0, 0, w, 22, fill=color, outline="")
        except Exception:
            pass
        try:
            if self.win.winfo_exists():
                self._meter_job = self.win.after(80, self._tick_meter)
        except Exception:
            self._meter_job = None

    def _stop_meter(self):
        if self._meter_job:
            try:
                self.win.after_cancel(self._meter_job)
            except Exception:
                pass
            self._meter_job = None
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _restart_meter(self):
        self._stop_meter()
        self._start_meter()

    # ---- measurements ----
    def _record_async(self, seconds, on_done):
        """Free the meter\'s device, record off the tk thread, then resume the meter."""
        self._stop_meter()
        device = self._selected_device()

        def work():
            body, err = None, None
            try:
                import numpy as np
                import sounddevice as sd
                rec = sd.rec(int(seconds * 16000), samplerate=16000, channels=1,
                             dtype="int16", device=device)
                sd.wait()
                body = np.asarray(rec, dtype="int16").tobytes()
            except Exception as e:
                err = e
            try:
                self.win.after(0, lambda: self._after_record(body, err, on_done))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _after_record(self, body, err, on_done):
        try:
            if not self.win.winfo_exists():
                return
        except Exception:
            return
        self._start_meter()  # resume the live meter
        if err is not None or not body:
            self.status.configure(text=f"Recording failed: "
                                       f"{type(err).__name__ if err else 'no audio'}")
            return
        on_done(body)

    def _measure_room(self):
        self.status.configure(text="Listening to the room… stay quiet for 1.2s")
        self._record_async(1.2, self._room_done)

    def _room_done(self, body):
        self.noise_rms = self.cal.rms(body)
        self.status.configure(text=f"Room noise: {self.cal.level_0_100(self.noise_rms)}/100. "
                                   "Now test your voice.")

    def _measure_voice(self):
        self.status.configure(text="Speak normally for 1.5s…")
        self._record_async(1.5, self._voice_done)

    def _voice_done(self, body):
        self.speech_rms = self.cal.rms(body)
        self.speech_peak = self.cal.peak(body)
        noise = self.noise_rms if self.noise_rms is not None else 50.0
        a = self.cal.assess(noise, self.speech_rms, self.speech_peak)
        self.rec_threshold = a["threshold"]
        self.rec_silence_rms = a.get("silence_rms")
        self.status.configure(text=f"{a['verdict']}\nRecommended VAD threshold: {a['threshold']}")

    def _apply(self):
        self._stop_meter()
        updates = {"vad_threshold": self.rec_threshold, "input_device": self._selected_device()}
        sr = getattr(self, "rec_silence_rms", None)
        if sr:
            updates["silence_rms"] = sr  # calibrated energy floor from the measured room/voice
        self.on_save(updates)
        msg = f"Applied — threshold {self.rec_threshold}"
        if sr:
            msg += f", silence floor {sr}"
        self.status.configure(text=msg + ", device set.")
        self.win.after(900, self.win.destroy)


# QuietFlow UI — dark-themed tkinter windows (overhauled settings + dropdowns).
