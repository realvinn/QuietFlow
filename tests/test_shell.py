"""Tests for app/shell.py — the bridge to the native (Tauri) overlay.

Hermetic: the child process is faked, so nothing here builds Rust, spawns a
window, or needs the shell to exist. The contract under test is that the native
overlay is a *drop-in* for the Tk one and that its failure modes never reach the
dictation path.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import json
import tempfile
import unittest
from pathlib import Path

from app import shell


class FakePipe:
    """Stands in for proc.stdin. Records every line written."""

    def __init__(self, explode=False):
        self.lines = []
        self.closed = False
        self.explode = explode

    def write(self, data):
        if self.explode:
            raise BrokenPipeError("shell went away")
        self.lines.append(data.decode("utf-8").strip())

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def messages(self):
        return [json.loads(line) for line in self.lines]


class FakeProc:
    def __init__(self, explode=False):
        self.stdin = FakePipe(explode)
        self.killed = False
        self.waited = False

    def wait(self, timeout=None):
        self.waited = True

    def kill(self):
        self.killed = True


def attached(explode=False, position="bottom-center"):
    """A NativeOverlay wired to a fake child process."""
    ov = shell.NativeOverlay(exe=Path("fake.exe"), position=position)
    ov.proc = FakeProc(explode)
    return ov


class TestInterfaceParity(unittest.TestCase):
    """It must implement exactly what main.py calls on ui.Overlay — a missing
    method would only surface as an AttributeError mid-dictation."""

    REQUIRED = ("show_listening", "show_transcribing", "show_formatting",
                "show_processing", "flash", "hide")

    def test_implements_every_method_main_calls(self):
        for name in self.REQUIRED:
            self.assertTrue(callable(getattr(shell.NativeOverlay, name, None)),
                            f"NativeOverlay is missing {name}()")

    def test_signatures_match_the_tk_overlay(self):
        import inspect
        from app.ui import Overlay
        for name in self.REQUIRED:
            native = inspect.signature(getattr(shell.NativeOverlay, name))
            tk = inspect.signature(getattr(Overlay, name))
            self.assertEqual(list(native.parameters), list(tk.parameters),
                             f"{name}() signature drifted from ui.Overlay")


class TestProtocol(unittest.TestCase):
    def test_each_call_emits_one_json_line_with_a_state(self):
        ov = attached()
        ov.show_listening()
        ov.show_transcribing()
        ov.show_formatting()
        ov.show_processing()
        ov.flash("Inserted", ok=True)
        ov.hide()
        msgs = ov.proc.stdin.messages()
        self.assertEqual(len(msgs), 6)
        self.assertEqual([m["state"] for m in msgs],
                         ["recording", "processing", "processing", "processing",
                          "done", "hidden"])

    def test_lines_are_newline_delimited_and_single_line(self):
        ov = attached()
        ov.flash("a message\nwith an embedded newline")
        for line in ov.proc.stdin.lines:
            self.assertNotIn("\n", line, "a payload newline would split one message into two")

    def test_position_travels_with_every_message(self):
        ov = attached(position="top-right")
        ov.show_listening()
        self.assertEqual(ov.proc.stdin.messages()[0]["position"], "top-right")

    def test_locked_recording_is_distinguishable(self):
        ov = attached()
        ov.show_listening(locked=True)
        self.assertIn("locked", ov.proc.stdin.messages()[0]["label"].lower())

    def test_failure_flash_maps_to_error_not_done(self):
        ov = attached()
        ov.flash("Ollama down", ok=False)
        m = ov.proc.stdin.messages()[0]
        self.assertEqual(m["state"], "error")
        self.assertIs(m["ok"], False)

    def test_long_messages_are_bounded(self):
        ov = attached()
        ov.flash("x" * 500)
        self.assertLessEqual(len(ov.proc.stdin.messages()[0]["label"]), 80)

    def test_level_updates_are_marked_so_they_do_not_reset_the_timer(self):
        ov = attached()
        ov.level(0.5)
        m = ov.proc.stdin.messages()[0]
        self.assertTrue(m["levelOnly"])
        self.assertEqual(m["level"], 0.5)


class TestFailureModes(unittest.TestCase):
    """The UI dying must never propagate into the dictation path."""

    def test_a_broken_pipe_never_raises_and_marks_it_dead(self):
        ov = attached(explode=True)
        ov.show_listening()            # must not raise
        self.assertFalse(ov.available())
        ov.flash("still fine")         # subsequent calls are no-ops
        ov.hide()

    def test_calls_before_start_are_no_ops(self):
        ov = shell.NativeOverlay(exe=Path("fake.exe"))
        ov.show_listening()
        ov.flash("hello")
        ov.hide()                      # no proc yet: must not raise

    def test_unavailable_when_no_binary_exists(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(shell.find_shell(Path(d)))

    def test_start_returns_false_when_there_is_no_binary(self):
        """exe=None means "auto-discover", so this has to suppress discovery --
        on a machine where desktop/ HAS been built, find_shell() would succeed."""
        orig = shell.find_shell
        shell.find_shell = lambda root=None: None
        try:
            ov = shell.NativeOverlay(exe=None)
            self.assertFalse(ov.available())
            self.assertFalse(ov.start())
        finally:
            shell.find_shell = orig

    def test_stop_closes_stdin_so_the_child_exits_on_eof(self):
        ov = attached()
        proc = ov.proc
        ov.stop()
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.waited)
        self.assertIsNone(ov.proc)

    def test_stop_is_safe_to_call_twice(self):
        ov = attached()
        ov.stop()
        ov.stop()


class TestFactory(unittest.TestCase):
    def test_tk_is_honoured_without_touching_the_native_path(self):
        calls = []

        class FakeOverlay:
            def __init__(self, root, position):
                calls.append(position)

        import app.ui as ui
        orig = ui.Overlay
        ui.Overlay = FakeOverlay
        try:
            shell.make_overlay(None, {"ui_shell": "tk", "overlay_position": "top-left"})
        finally:
            ui.Overlay = orig
        self.assertEqual(calls, ["top-left"])

    def test_auto_falls_back_to_tk_when_the_shell_is_not_built(self):
        import app.ui as ui
        made = []

        class FakeOverlay:
            def __init__(self, root, position):
                made.append("tk")

        orig_overlay, orig_find = ui.Overlay, shell.find_shell
        ui.Overlay = FakeOverlay
        shell.find_shell = lambda root=None: None
        try:
            shell.make_overlay(None, {"ui_shell": "auto"})
        finally:
            ui.Overlay, shell.find_shell = orig_overlay, orig_find
        self.assertEqual(made, ["tk"], "auto must fall back when nothing is built")


if __name__ == "__main__":
    unittest.main()
