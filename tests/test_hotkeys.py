"""HotkeyEngine state machine, driven with fake key events and a fake clock (no real keyboard hook)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqf.hotkeys import HotkeyEngine, canon  # noqa: E402


class Ev:
    def __init__(self, name, kind):
        self.name, self.event_type = name, kind


class Rig:
    """An engine plus a log of what it fired and a clock the test advances."""

    def __init__(self, combo=("ctrl", "windows"), mode="hold", exclude=("alt", "shift"), **kw):
        self.t = 1000.0
        self.log = []
        self.eng = HotkeyEngine(combo, mode, lambda: self.log.append("start"), lambda: self.log.append("stop"),
                                lambda: self.log.append("cancel"), exclude=exclude, clock=lambda: self.t, **kw)

    def down(self, *names):
        for n in names:
            self.eng._event(Ev(n, "down"))

    def up(self, *names):
        for n in names:
            self.eng._event(Ev(n, "up"))

    def wait(self, s):
        self.t += s


class Hold(unittest.TestCase):
    def test_hold_to_talk_then_release_stops(self):
        r = Rig()
        r.down("ctrl", "windows")
        r.wait(1.5)
        r.up("windows", "ctrl")
        self.assertEqual(r.log, ["start", "stop"])

    def test_a_quick_tap_is_discarded(self):
        r = Rig()
        r.down("ctrl", "windows")
        r.wait(0.1)
        r.up("windows", "ctrl")
        self.assertEqual(r.log, ["start", "cancel"])

    def test_double_tap_locks_hands_free_until_pressed_again(self):
        r = Rig()
        r.down("ctrl", "windows"); r.wait(0.1); r.up("windows", "ctrl")        # tap 1
        r.wait(0.2)
        r.down("ctrl", "windows")                                              # tap 2 within 0.4 s: lock
        self.assertTrue(r.eng.locked)
        r.wait(0.1); r.up("windows", "ctrl")
        r.wait(5.0)
        self.assertEqual(r.log, ["start", "cancel", "start"])                  # releasing does NOT stop a locked session
        r.down("ctrl", "windows")
        self.assertEqual(r.log[-1], "stop")
        self.assertFalse(r.eng.active)

    def test_slow_second_tap_is_not_a_double_tap(self):
        r = Rig()
        r.down("ctrl", "windows"); r.wait(0.1); r.up("windows", "ctrl")
        r.wait(1.0)
        r.down("ctrl", "windows")
        self.assertFalse(r.eng.locked)

    def test_escape_cancels_an_active_session(self):
        r = Rig()
        r.down("ctrl", "windows"); r.wait(1.0)
        r.down("esc")
        self.assertEqual(r.log, ["start", "cancel"])
        self.assertFalse(r.eng.active)

    def test_escape_does_nothing_when_idle(self):
        r = Rig()
        r.down("esc")
        self.assertEqual(r.log, [])


class Toggle(unittest.TestCase):
    def test_press_starts_press_stops_release_is_ignored(self):
        r = Rig(mode="toggle")
        r.down("ctrl", "windows"); r.wait(0.2); r.up("windows", "ctrl")
        r.wait(8.0)
        self.assertEqual(r.log, ["start"])                                    # still going: the keys were let go
        r.down("ctrl", "windows"); r.up("windows", "ctrl")
        self.assertEqual(r.log, ["start", "stop"])

    def test_set_mode_resets_a_half_finished_gesture(self):
        r = Rig(mode="toggle")
        r.down("ctrl", "windows"); r.up("windows", "ctrl")
        self.assertTrue(r.eng.active)
        r.eng.set_mode("hold")
        self.assertFalse(r.eng.active)
        self.assertEqual(r.eng.mode, "hold")

    def test_reset_lets_the_next_press_start_again(self):
        r = Rig(mode="toggle")
        r.down("ctrl", "windows"); r.up("windows", "ctrl")
        r.eng.reset()                                                          # e.g. the app found no microphone
        r.down("ctrl", "windows")
        self.assertEqual(r.log, ["start", "start"])


class Exclusion(unittest.TestCase):
    def test_excluded_key_held_first_blocks_the_combo(self):
        r = Rig()
        r.down("alt", "ctrl", "windows")
        self.assertEqual(r.log, [])

    def test_releasing_the_excluded_key_while_the_combo_is_held_starts_it(self):
        r = Rig()
        r.down("alt", "ctrl", "windows")
        r.up("alt")
        self.assertEqual(r.log, ["start"])

    def test_dictate_and_mode_engines_do_not_fire_each_other(self):
        dictate = Rig(("ctrl", "windows"), "hold", exclude=("alt", "shift"))
        mode = Rig(("alt", "windows"), "toggle", exclude=("ctrl", "shift"))
        for key in ("alt", "windows"):                                         # Alt+Win = switch mode
            dictate.down(key); mode.down(key)
        self.assertEqual((dictate.log, mode.log), ([], ["start"]))
        for key in ("windows", "alt"):
            dictate.up(key); mode.up(key)
        for key in ("ctrl", "windows"):                                        # Ctrl+Win = dictate
            dictate.down(key); mode.down(key)
        self.assertEqual((dictate.log, mode.log), (["start"], ["start"]))


class Names(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(canon("Left Windows"), "windows")
        self.assertEqual(canon("right ctrl"), "ctrl")
        self.assertEqual(canon("win"), "windows")
        self.assertEqual(canon("ALT GR"), "alt")
        self.assertEqual(canon(None), "")

    def test_right_hand_keys_count_as_the_combo(self):
        r = Rig()
        r.down("right ctrl", "right windows"); r.wait(1.0); r.up("right windows", "right ctrl")
        self.assertEqual(r.log, ["start", "stop"])


if __name__ == "__main__":
    unittest.main()
