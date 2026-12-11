"""Tests for the overlay geometry helpers in app/ui.py.

`active_work_area` / `place_on_active_monitor` replaced two hand-rolled copies of
the same position math and shipped with no coverage. These need a real Tk root
(they measure and move actual windows), so they skip cleanly on a headless box.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import unittest

try:
    import tkinter as tk
    _root = tk.Tk()
    _root.withdraw()
    HAVE_TK = True
except Exception:                       # no display / no Tk build
    _root = None
    HAVE_TK = False

POSITIONS = ["bottom-center", "bottom-left", "bottom-right",
             "top-center", "top-left", "top-right", "center"]


def _rect(win):
    """(left, top, right, bottom) from a Tk geometry string."""
    win.update_idletasks()
    geom = win.geometry()
    wh, x, y = geom.split("+")[0], int(geom.split("+")[1]), int(geom.split("+")[2])
    w, h = (int(v) for v in wh.split("x"))
    return (x, y, x + w, y + h)


def _overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


@unittest.skipUnless(HAVE_TK, "needs a Tk display")
class TestActiveWorkArea(unittest.TestCase):
    def test_returns_a_sane_non_empty_rect(self):
        from app.ui import active_work_area
        left, top, right, bottom = active_work_area(_root)
        self.assertGreater(right, left)
        self.assertGreater(bottom, top)

    def test_with_flag_reports_whether_it_is_a_real_work_area(self):
        """The flag drives taskbar clearance — the fallback rect is the FULL
        screen, so a caller that trims its own margin would land underneath."""
        from app.ui import active_work_area
        rect, is_real = active_work_area(_root, with_flag=True)
        self.assertEqual(len(rect), 4)
        self.assertIsInstance(is_real, bool)

    def test_work_area_fits_within_the_virtual_desktop(self):
        """Deliberately NOT compared against winfo_screenheight(): that reports
        the PRIMARY monitor only, which is the bug this helper exists to fix. On
        this machine the active monitor is 1872px tall against a 1440px primary,
        so the naive assertion fails on correct behaviour. The virtual desktop is
        the real bound.
        """
        import sys
        from app.ui import active_work_area
        left, top, right, bottom = active_work_area(_root)
        if sys.platform != "win32":
            self.skipTest("virtual-desktop metrics are Windows-specific")
        import ctypes
        gsm = ctypes.windll.user32.GetSystemMetrics
        vx, vy, vw, vh = gsm(76), gsm(77), gsm(78), gsm(79)
        self.assertGreaterEqual(left, vx - 1)
        self.assertGreaterEqual(top, vy - 1)
        self.assertLessEqual(right, vx + vw + 1)
        self.assertLessEqual(bottom, vy + vh + 1)


@unittest.skipUnless(HAVE_TK, "needs a Tk display")
class TestPlacement(unittest.TestCase):
    def setUp(self):
        self.win = tk.Toplevel(_root)
        self.win.overrideredirect(True)
        self.win.geometry("220x44")

    def tearDown(self):
        try:
            self.win.destroy()
        except Exception:
            pass

    def test_every_position_lands_inside_the_active_monitor(self):
        from app.ui import active_work_area, place_on_active_monitor
        left, top, right, bottom = active_work_area(self.win)
        for pos in POSITIONS:
            place_on_active_monitor(self.win, 220, 44, pos)
            x1, y1, x2, y2 = _rect(self.win)
            self.assertGreaterEqual(x1, left - 1, pos)
            self.assertLessEqual(x2, right + 1, pos)
            self.assertGreaterEqual(y1, top - 1, pos)
            self.assertLessEqual(y2, bottom + 1, pos)

    def test_left_and_right_actually_differ(self):
        from app.ui import place_on_active_monitor
        place_on_active_monitor(self.win, 220, 44, "bottom-left")
        left_x = _rect(self.win)[0]
        place_on_active_monitor(self.win, 220, 44, "bottom-right")
        right_x = _rect(self.win)[0]
        self.assertLess(left_x, right_x)

    def test_top_and_bottom_actually_differ(self):
        from app.ui import place_on_active_monitor
        place_on_active_monitor(self.win, 220, 44, "top-center")
        top_y = _rect(self.win)[1]
        place_on_active_monitor(self.win, 220, 44, "bottom-center")
        bottom_y = _rect(self.win)[1]
        self.assertLess(top_y, bottom_y)

    def test_bottom_placement_clears_the_bottom_edge(self):
        from app.ui import active_work_area, place_on_active_monitor
        bottom = active_work_area(self.win)[3]
        place_on_active_monitor(self.win, 220, 44, "bottom-center")
        self.assertLessEqual(_rect(self.win)[3], bottom,
                             "the pill hangs off the bottom of the work area")

    def test_stack_moves_the_window_away_from_its_edge(self):
        """`stack` is what keeps the answer panel off the pill."""
        from app.ui import place_on_active_monitor
        place_on_active_monitor(self.win, 220, 44, "bottom-center", stack=0)
        plain = _rect(self.win)[1]
        place_on_active_monitor(self.win, 220, 44, "bottom-center", stack=60)
        stacked = _rect(self.win)[1]
        self.assertLess(stacked, plain, "stack did not lift the window")

        place_on_active_monitor(self.win, 220, 44, "top-center", stack=0)
        plain_top = _rect(self.win)[1]
        place_on_active_monitor(self.win, 220, 44, "top-center", stack=60)
        stacked_top = _rect(self.win)[1]
        self.assertGreater(stacked_top, plain_top, "stack must push DOWN from the top")

    def test_set_size_false_leaves_the_size_alone(self):
        from app.ui import place_on_active_monitor
        self.win.geometry("300x120")
        self.win.update_idletasks()
        place_on_active_monitor(self.win, 300, 120, "center", set_size=False)
        x1, y1, x2, y2 = _rect(self.win)
        self.assertEqual((x2 - x1, y2 - y1), (300, 120))


@unittest.skipUnless(HAVE_TK, "needs a Tk display")
class TestPillAndAnswerNeverCollide(unittest.TestCase):
    """The answer panel used to land on exactly the same pixels as the pill in
    every non-bottom position, hiding it completely."""

    def setUp(self):
        from app.ui import AnswerBox, Overlay
        self.ov = Overlay(_root, "bottom-center")
        self.ab = AnswerBox(_root, {"answer_box_position": "bottom-center"})

    def tearDown(self):
        for w in (getattr(self.ab, "win", None), getattr(self.ov, "win", None)):
            try:
                w.destroy()
            except Exception:
                pass

    def _check_all_positions(self, answer_text):
        self.ab.show("question?", answer_text)
        _root.update()
        for pos in POSITIONS:
            self.ov.position = pos
            self.ov._place()
            self.ab.cfg["answer_box_position"] = pos
            self.ab._place()
            _root.update_idletasks()
            self.assertFalse(_overlap(_rect(self.ov.win), _rect(self.ab.win)),
                             f"answer panel covers the pill at {pos}")

    def test_short_answer_never_covers_the_pill(self):
        self._check_all_positions("a short answer")

    def test_tall_answer_never_covers_the_pill(self):
        self._check_all_positions("\n".join(f"line {i}" for i in range(14)))


@unittest.skipUnless(HAVE_TK, "needs a Tk display")
class TestScreenCaptureRect(unittest.TestCase):
    """screen.py owns the active-monitor privacy crop and the rect that maps
    answer highlights back to real pixels."""

    def test_capture_rect_matches_the_captured_image(self):
        import io
        from app import screen
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow unavailable")
        data = screen.capture_jpeg()
        if not data:
            self.skipTest("no display to capture")
        rect = screen.last_capture_rect()
        self.assertIsNotNone(rect)
        img = Image.open(io.BytesIO(data))
        rw, rh = rect[2] - rect[0], rect[3] - rect[1]
        self.assertGreater(rw, 0)
        self.assertGreater(rh, 0)
        # The image is downscaled, so compare aspect rather than exact pixels.
        self.assertAlmostEqual(img.size[0] / img.size[1], rw / rh, places=1)

    def test_capture_is_not_a_black_frame(self):
        """grab(bbox=) without all_screens=True returned pure black for any
        non-primary monitor."""
        import io
        from app import screen
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow unavailable")
        data = screen.capture_jpeg()
        if not data:
            self.skipTest("no display to capture")
        extrema = Image.open(io.BytesIO(data)).convert("RGB").getextrema()
        self.assertFalse(all(lo == 0 and hi == 0 for lo, hi in extrema),
                         "the capture is entirely black")


if __name__ == "__main__":
    unittest.main()
