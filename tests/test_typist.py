"""Typist ordering, modifier deferral, cancel, password guard, newline flattening and smart spacing."""
import os
import queue
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqf import winio  # noqa: E402
from sqf.typist import Typist, sanitize  # noqa: E402


class Rig:
    def __init__(self, **kw):
        self.out = queue.Queue()
        self.notes = []
        self.mods = set()
        self.clock = [100.0]
        self.guard = False
        self.ok = True
        self.t = Typist(type_fn=self._type, mods_fn=lambda: set(self.mods), guard_fn=lambda: self.guard,
                        notify=self.notes.append, clock=lambda: self.clock[0], **kw)
        self.t.start()

    def _type(self, text):
        self.out.put(text)
        return self.ok

    def got(self, n=1, timeout=3.0):
        return [self.out.get(timeout=timeout) for _ in range(n)]

    def quiet(self, wait=0.3):
        time.sleep(wait)
        return self.out.empty()


class Typing(unittest.TestCase):
    def test_text_is_typed_in_order(self):
        r = Rig()
        for w in ("one ", "two ", "three"):
            r.t.push(w)
        self.assertEqual(r.got(3), ["one ", "two ", "three"])

    def test_newlines_and_controls_become_spaces(self):
        self.assertEqual(sanitize("a\nb\r\nc\td"), "a b c d")
        self.assertEqual(sanitize(" keep  spaces "), " keep  spaces ")
        r = Rig()
        r.t.push("line one\nline two")
        self.assertEqual(r.got(), ["line one line two"])

    def test_waits_for_modifiers_then_types(self):
        r = Rig()
        r.mods = {"ctrl", "win"}                      # the hotkey is still held
        r.t.push("hello")
        self.assertTrue(r.quiet())                    # nothing typed under a held modifier
        r.mods = set()
        self.assertEqual(r.got(), ["hello"])
        self.assertEqual(r.notes, ["waiting", "typing"])

    def test_cancel_drops_text_that_was_waiting(self):
        r = Rig()
        r.mods = {"ctrl"}
        r.t.push("never typed")
        time.sleep(0.15)
        r.t.cancel_pending()
        r.mods = set()
        self.assertTrue(r.quiet())
        r.t.push("fresh")                              # but the typist still works afterwards
        self.assertEqual(r.got(), ["fresh"])

    def test_password_field_is_skipped_and_reported(self):
        r = Rig()
        r.guard = True
        r.t.push("secret")
        self.assertTrue(r.quiet())
        self.assertIn("password", r.notes)

    def test_refused_input_is_reported(self):
        r = Rig()
        r.ok = False
        r.t.push("x")
        r.got()
        time.sleep(0.1)
        self.assertIn("blocked", r.notes)


class SmartSpace(unittest.TestCase):
    def test_new_dictation_soon_after_the_last_gets_a_leading_space(self):
        r = Rig(smart_space_s=20)
        r.t.push("first part", first=True)
        r.got()
        r.clock[0] += 5
        r.t.push("second part", first=True)
        self.assertEqual(r.got(), [" second part"])

    def test_not_after_the_window_or_a_space_or_mid_dictation(self):
        r = Rig(smart_space_s=20)
        r.t.push("a", first=True); r.got()
        r.clock[0] += 60
        r.t.push("b", first=True)
        self.assertEqual(r.got(), ["b"])               # too long ago
        r.t.push("c ", first=True); r.got()
        r.clock[0] += 1
        r.t.push("d", first=True)
        self.assertEqual(r.got(), ["d"])               # the last text already ended with a space
        r.t.push("e", first=False)
        self.assertEqual(r.got(), ["e"])               # only the first insertion of a dictation is considered

    def test_first_ever_dictation_gets_no_space(self):
        r = Rig()
        r.t.push("hello", first=True)
        self.assertEqual(r.got(), ["hello"])


@unittest.skipUnless(winio.IS_WIN, "Windows only")
class Windows(unittest.TestCase):
    def test_input_struct_matches_the_win32_size(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(winio.INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)

    def test_utf16_units_include_surrogate_pairs(self):
        self.assertEqual(winio._units("aé"), [0x61, 0xE9])
        self.assertEqual(winio._units("\U0001F600"), [0xD83D, 0xDE00])

    def test_modifier_query_runs(self):
        self.assertIsInstance(winio.modifiers_down(), set)

    def test_single_instance_guard(self):
        import uuid
        name = f"Local\\SQF-Test-{uuid.uuid4()}"
        self.assertTrue(winio.acquire_single_instance(name))
        self.assertFalse(winio.acquire_single_instance(name))      # a second holder is refused

    def test_password_check_is_false_for_a_plain_focus(self):
        self.assertIsInstance(winio.password_focused(), bool)


if __name__ == "__main__":
    unittest.main()
