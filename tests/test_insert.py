"""Tests for app/insert.py — text insertion, terminal safety, clipboard restore.

This module had zero coverage despite owning `prepare_terminal_text`, the guard
that stops a dictation from executing itself as a shell command. Hermetic: the
`keyboard` and `pyperclip` modules are stubbed, so nothing here touches a real
clipboard, keyboard, or foreground window.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
# Every test file here carries an `if __name__ == "__main__"` block promising
# direct execution, but running one directly puts tests/ on sys.path instead of
# the repo root, so `import app` failed in all of them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import sys
import tempfile
import time
import types
import unittest
from pathlib import Path


class _Clip:
    """A stand-in clipboard that records everything ever written to it."""

    def __init__(self, initial=""):
        self.value = initial
        self.writes = []

    def paste(self):
        return self.value

    def copy(self, s):
        self.value = s
        self.writes.append(s)


def _install_stubs():
    """insert.py imports keyboard/pyperclip at module scope, so stub before import."""
    if "keyboard" not in sys.modules:
        sys.modules["keyboard"] = types.SimpleNamespace(
            send=lambda *a, **k: None, write=lambda *a, **k: None,
            is_pressed=lambda *a, **k: False)
    if "pyperclip" not in sys.modules:
        sys.modules["pyperclip"] = types.SimpleNamespace(
            paste=lambda: "", copy=lambda s: None)


_install_stubs()
from app import insert  # noqa: E402


class TestPrepareTerminalText(unittest.TestCase):
    """Newlines in a shell EXECUTE the line. This function is a safety control."""

    def test_newline_becomes_a_space_so_nothing_auto_executes(self):
        self.assertEqual(insert.prepare_terminal_text("rm -rf /\nyes"), "rm -rf / yes")

    def test_every_newline_flavour_is_flattened(self):
        for raw in ("a\nb", "a\r\nb", "a\rb"):
            self.assertNotIn("\n", insert.prepare_terminal_text(raw))
            self.assertNotIn("\r", insert.prepare_terminal_text(raw))

    def test_blank_lines_collapse_rather_than_leaving_double_spaces(self):
        self.assertEqual(insert.prepare_terminal_text("one\n\n\ntwo"), "one two")

    def test_surrounding_whitespace_is_trimmed(self):
        self.assertEqual(insert.prepare_terminal_text("  hello  \n  world  "), "hello world")

    def test_empty_and_whitespace_only_input(self):
        self.assertEqual(insert.prepare_terminal_text(""), "")
        self.assertEqual(insert.prepare_terminal_text("\n\n  \n"), "")

    def test_a_trailing_newline_cannot_survive_to_press_enter(self):
        """The whole point: no output may end in a newline."""
        for raw in ("echo hi\n", "echo hi\r\n", "echo hi\n\n"):
            self.assertFalse(insert.prepare_terminal_text(raw).endswith(("\n", "\r")))


class TestPasteIsNonBlocking(unittest.TestCase):
    """The clipboard restore is required for correctness but must not be on the
    critical path — it used to add a flat 300 ms to every single dictation."""

    def setUp(self):
        self.clip = _Clip("ORIGINAL")
        self.sent = []
        self._old_clip, self._old_kb = insert.pyperclip, insert.keyboard
        self._old_settle = insert.PASTE_SETTLE_SECONDS
        insert.pyperclip = self.clip
        insert.keyboard = types.SimpleNamespace(
            # Record the clipboard AT THE MOMENT Ctrl+V is sent: that is what the
            # target application would actually receive.
            send=lambda k: self.sent.append((k, self.clip.value)),
            write=lambda *a, **k: None,
            is_pressed=lambda *a, **k: False)
        insert.PASTE_SETTLE_SECONDS = 0.05
        # Reset the module's paste bookkeeping. Without this a timer left running
        # by a previous test can satisfy this one's assertion, which made at least
        # one test pass for the wrong reason.
        insert._paste_seq = 0
        insert._pending_previous = None

    def tearDown(self):
        # Let any in-flight restore finish against THIS test's fake clipboard,
        # rather than leaking into the next test.
        time.sleep(insert.PASTE_SETTLE_SECONDS + 0.12)
        insert.pyperclip, insert.keyboard = self._old_clip, self._old_kb
        insert.PASTE_SETTLE_SECONDS = self._old_settle
        insert._paste_seq = 0
        insert._pending_previous = None

    def _keys(self):
        return [k for k, _ in self.sent]

    def test_paste_returns_without_waiting_for_the_restore(self):
        t0 = time.perf_counter()
        insert._paste("DICTATED", restore_clipboard=True)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, insert.PASTE_SETTLE_SECONDS + 0.04,
                        "paste blocked on the clipboard-restore delay")

    def test_our_text_is_on_the_clipboard_when_ctrl_v_is_sent(self):
        insert._paste("DICTATED", restore_clipboard=True)
        self.assertEqual(self.sent[-1], ("ctrl+v", "DICTATED"),
                         "the target would have pasted the wrong thing")

    def test_previous_clipboard_is_restored_after_the_settle_delay(self):
        insert._paste("DICTATED", restore_clipboard=True)
        time.sleep(insert.PASTE_SETTLE_SECONDS + 0.15)
        self.assertEqual(self.clip.value, "ORIGINAL")

    def test_restore_is_skipped_entirely_when_not_requested(self):
        insert._paste("DICTATED", restore_clipboard=False)
        time.sleep(insert.PASTE_SETTLE_SECONDS + 0.15)
        self.assertEqual(self.clip.value, "DICTATED")

    def test_a_second_paste_is_not_clobbered_by_the_first_restore(self):
        """Two quick dictations: the first restore must not overwrite the second."""
        insert._paste("FIRST", restore_clipboard=True)
        self.clip.value = "SECOND"          # a second paste lands mid-settle
        time.sleep(insert.PASTE_SETTLE_SECONDS + 0.15)
        self.assertEqual(self.clip.value, "SECOND")

    def test_a_clipboard_that_raises_does_not_break_insertion(self):
        boom = types.SimpleNamespace(
            paste=lambda: (_ for _ in ()).throw(RuntimeError("clipboard locked")),
            copy=lambda s: None)
        insert.pyperclip = boom
        insert._paste("DICTATED", restore_clipboard=True)   # must not raise
        self.assertIn("ctrl+v", self._keys())


class TestInsertTextRouting(unittest.TestCase):
    def setUp(self):
        self.typed, self.pasted = [], []
        self._orig = (insert._type, insert._paste, insert.is_terminal_focused,
                      insert._wait_keys_released)
        insert._type = lambda t: self.typed.append(t)
        insert._paste = lambda t, r: self.pasted.append(t)
        insert._wait_keys_released = lambda *a, **k: None

    def tearDown(self):
        (insert._type, insert._paste, insert.is_terminal_focused,
         insert._wait_keys_released) = self._orig

    def test_empty_text_does_nothing(self):
        insert.insert_text("", mode="paste")
        self.assertEqual((self.typed, self.pasted), ([], []))

    def test_explicit_type_mode_always_types(self):
        insert.is_terminal_focused = lambda: False
        insert.insert_text("hello", mode="type")
        self.assertEqual(self.typed, ["hello"])

    def test_explicit_paste_mode_pastes_even_in_a_terminal(self):
        insert.is_terminal_focused = lambda: True
        insert.insert_text("hello", mode="paste")
        self.assertEqual(self.pasted, ["hello"])

    def test_auto_mode_types_flattened_text_into_a_terminal(self):
        insert.is_terminal_focused = lambda: True
        insert.insert_text("git status\nrm -rf /", mode="auto")
        self.assertEqual(self.typed, ["git status rm -rf /"])
        self.assertEqual(self.pasted, [])

    def test_auto_mode_pastes_everywhere_else(self):
        insert.is_terminal_focused = lambda: False
        insert.insert_text("hello\nworld", mode="auto")
        self.assertEqual(self.pasted, ["hello\nworld"])
        self.assertEqual(self.typed, [])


if __name__ == "__main__":
    unittest.main()


class TestOverlappingDictations(unittest.TestCase):
    """Back-to-back dictations inside one settle window.

    Two regressions lived here. An older restore timer could fire between a newer
    paste's copy() and its Ctrl+V, so the target pasted the user's OLD clipboard
    instead of the dictation. And the second paste snapshotted the FIRST
    DICTATION'S text as "the user's clipboard", so the real one was lost for good.
    """

    def setUp(self):
        self.clip = _Clip("ORIGINAL")
        self.sent = []
        self._old = (insert.pyperclip, insert.keyboard, insert.PASTE_SETTLE_SECONDS)
        insert.pyperclip = self.clip
        insert.keyboard = types.SimpleNamespace(
            send=lambda k: self.sent.append((k, self.clip.value)),
            write=lambda *a, **k: None, is_pressed=lambda *a, **k: False)
        insert.PASTE_SETTLE_SECONDS = 0.12
        insert._paste_seq = 0
        insert._pending_previous = None

    def tearDown(self):
        time.sleep(0.3)
        insert.pyperclip, insert.keyboard, insert.PASTE_SETTLE_SECONDS = self._old
        insert._paste_seq = 0
        insert._pending_previous = None

    def _settle(self):
        time.sleep(insert.PASTE_SETTLE_SECONDS * 3)

    def test_second_paste_delivers_its_own_text_not_the_old_clipboard(self):
        insert._paste("HELLO", True)
        time.sleep(insert.PASTE_SETTLE_SECONDS * 0.6)   # inside the first window
        insert._paste("HELLO", True)                    # same text: the hard case
        self.assertEqual(self.sent[-1], ("ctrl+v", "HELLO"))

    def test_the_users_real_clipboard_survives_two_quick_dictations(self):
        insert._paste("ONE", True)
        time.sleep(insert.PASTE_SETTLE_SECONDS * 0.6)
        insert._paste("TWO", True)
        self._settle()
        self.assertEqual(self.clip.value, "ORIGINAL",
                         "the second dictation restored the first one's text")

    def test_a_burst_of_dictations_still_restores_exactly_once(self):
        for i in range(4):
            insert._paste(f"D{i}", True)
            time.sleep(insert.PASTE_SETTLE_SECONDS * 0.35)
        self.assertEqual(self.sent[-1], ("ctrl+v", "D3"))
        self._settle()
        self.assertEqual(self.clip.value, "ORIGINAL")

    def test_an_exception_after_the_copy_still_restores(self):
        insert.keyboard = types.SimpleNamespace(
            send=lambda k: (_ for _ in ()).throw(RuntimeError("input blocked")),
            write=lambda *a, **k: None, is_pressed=lambda *a, **k: False)
        with self.assertRaises(RuntimeError):
            insert._paste("DICTATED", True)
        self._settle()
        self.assertEqual(self.clip.value, "ORIGINAL",
                         "the old code restored from a finally: that guarantee was lost")

    def test_an_unreadable_clipboard_is_not_wiped(self):
        """pyperclip returns "" for an image or a file list. Writing "" back would
        destroy it, so we leave the dictation instead - that is recoverable."""
        self.clip.value = ""
        insert._paste("DICTATED", True)
        self._settle()
        self.assertEqual(self.clip.value, "DICTATED")

    def test_something_the_user_copies_mid_settle_is_respected(self):
        insert._paste("DICTATED", True)
        time.sleep(insert.PASTE_SETTLE_SECONDS * 0.4)
        self.clip.value = "USER COPIED THIS"
        self._settle()
        self.assertEqual(self.clip.value, "USER COPIED THIS")
