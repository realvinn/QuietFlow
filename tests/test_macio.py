"""macOS backend (sqf/macio.py). Nothing here types into a window: key events are captured instead of posted, the
autostart plist goes to a temp folder, and the single-instance lock lives in a temp HOME. Skipped off macOS."""
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from sqf import macio  # noqa: E402

MAC = sys.platform == "darwin"


class Chunks(unittest.TestCase):                     # pure Python, runs everywhere
    def test_pieces_rebuild_the_text_and_respect_both_limits(self):
        text = "héllo wörld 😀 " * 7 + "😀" * 15 + "日本語のテキスト" * 3
        parts = list(macio._chunks(text))
        self.assertEqual("".join(parts), text)
        for p in parts:
            self.assertLessEqual(len(p), 16)
            self.assertLessEqual(len(p.encode("utf-16-le")) // 2, macio.MAX_UNITS)

    def test_emoji_pair_is_never_split(self):
        for p in macio._chunks("😀" * 30):
            self.assertEqual(len(p) * 2, len(p.encode("utf-16-le")) // 2)    # whole code points only

    def test_empty_and_short(self):
        self.assertEqual(list(macio._chunks("")), [])
        self.assertEqual(list(macio._chunks("hi")), ["hi"])


class Autostart(unittest.TestCase):                  # plist files in a temp folder: pure Python, runs everywhere
    CMD = '"/opt/py thon/bin/python" "/Applications/x y/sqf.pyw"'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agents = Path(self._tmp.name) / "LaunchAgents"
        self.plist = self.agents / "io.github.realvinn.sqf.plist"
        patcher = mock.patch.object(macio, "LAUNCH_AGENT", self.plist)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _write(self, name, data):
        self.agents.mkdir(parents=True, exist_ok=True)
        with open(self.agents / name, "wb") as f:
            plistlib.dump(data, f)
        return self.agents / name

    def _old_install(self, label="com.example.sqf"):
        """What an older SQF wrote: the same plist under another `<something>.sqf` label."""
        return self._write(f"{label}.plist", {"Label": label, "ProgramArguments": ["/usr/bin/python3", "/x/sqf.pyw"],
                                              "RunAtLoad": True, "ProcessType": "Interactive"})

    def test_label_and_file_name(self):
        self.assertEqual(macio.AGENT_LABEL, "io.github.realvinn.sqf")
        self.assertEqual(Path(str(macio.LAUNCH_AGENT)).name, "io.github.realvinn.sqf.plist")

    def test_plist_roundtrip(self):
        self.assertFalse(macio.autostart_enabled())
        self.assertTrue(macio.set_autostart(self.CMD))
        self.assertTrue(macio.autostart_enabled())
        with open(self.plist, "rb") as f:
            data = plistlib.load(f)
        self.assertEqual(data["Label"], "io.github.realvinn.sqf")
        self.assertEqual(data["ProgramArguments"], ["/opt/py thon/bin/python", "/Applications/x y/sqf.pyw"])
        self.assertTrue(data["RunAtLoad"])
        self.assertTrue(macio.set_autostart(None))
        self.assertFalse(macio.autostart_enabled())
        self.assertTrue(macio.set_autostart(None))                # removing twice is fine
        self.assertFalse(macio.set_autostart('"unbalanced'))      # bad command: False, no exception, no file
        self.assertFalse(self.plist.exists())

    def test_turning_on_migrates_an_old_install(self):
        old = self._old_install()
        self.assertTrue(macio.autostart_enabled())                # the old entry still starts SQF at login
        self.assertTrue(macio.set_autostart(self.CMD))
        self.assertFalse(old.exists())
        self.assertTrue(self.plist.exists())
        self.assertEqual(sorted(p.name for p in self.agents.iterdir()), ["io.github.realvinn.sqf.plist"])

    def test_turning_off_removes_an_old_install_too(self):
        old = self._old_install()
        self.assertTrue(macio.set_autostart(None))
        self.assertFalse(old.exists())
        self.assertFalse(macio.autostart_enabled())

    def test_frozen_app_entry_is_recognised(self):
        old = self._write("com.example.sqf.plist", {"Label": "com.example.sqf",
                                                     "ProgramArguments": ["/Applications/SQF.app/Contents/MacOS/SQF"]})
        self.assertTrue(macio.set_autostart(None))
        self.assertFalse(old.exists())

    def test_other_agents_are_left_alone(self):
        keep = [
            self._write("com.other.sqf.plist", {"Label": "com.other.sqf", "ProgramArguments": ["/usr/bin/other"]}),
            self._write("com.example.notsqf.plist", {"Label": "com.example.notsqf", "ProgramArguments": ["/x/sqf.pyw"]}),
            self._write("com.renamed.sqf.plist", {"Label": "com.different.sqf", "ProgramArguments": ["/x/sqf.pyw"]}),
            self._write("com.list.sqf.plist", ["not", "a", "dict"]),
        ]
        (self.agents / "com.broken.sqf.plist").write_bytes(b"not a plist")
        self.assertFalse(macio.autostart_enabled())
        self.assertTrue(macio.set_autostart(self.CMD))
        self.assertTrue(macio.set_autostart(None))
        for p in keep + [self.agents / "com.broken.sqf.plist"]:
            self.assertTrue(p.exists(), p.name)


@unittest.skipUnless(MAC, "macOS only")
class Typing(unittest.TestCase):
    def _capture(self, text):
        import Quartz
        posted = []

        def fake_post(tap, ev):
            n, s = Quartz.CGEventKeyboardGetUnicodeString(ev, 40, None, None)
            posted.append((s, Quartz.CGEventGetFlags(ev)))
        with mock.patch.object(macio, "_trusted", return_value=True), mock.patch.object(Quartz, "CGEventPost", fake_post):
            ok = macio.type_text(text, pause=0)
        return ok, posted

    def test_refused_cleanly_without_accessibility(self):
        import Quartz
        with mock.patch.object(macio, "_trusted", return_value=False), \
                mock.patch.object(Quartz, "CGEventPost", side_effect=AssertionError("must not post")):
            self.assertFalse(macio.type_text("hello"))
            self.assertTrue(macio.type_text(""))                 # nothing to type is not a failure

    def test_unicode_is_posted_as_down_up_pairs_without_modifiers(self):
        text = "Hello, wörld 😀 日本語 " * 5
        ok, posted = self._capture(text)
        self.assertTrue(ok)
        self.assertEqual(len(posted) % 2, 0)
        self.assertEqual("".join(s for s, _ in posted[0::2]), text)        # key-down events carry the text
        self.assertEqual([s for s, _ in posted[1::2]], [s for s, _ in posted[0::2]])
        mods = sum(macio._FLAGS.values())
        for s, flags in posted:
            self.assertEqual(flags & mods, 0)                                # no modifier bits
            self.assertLessEqual(len(s.encode("utf-16-le")) // 2, macio.MAX_UNITS)


@unittest.skipUnless(MAC, "macOS only")
class System(unittest.TestCase):
    def test_modifiers_down_is_a_subset_of_the_names_asked(self):
        got = macio.modifiers_down(("ctrl", "alt", "win", "shift"))
        self.assertIsInstance(got, set)
        self.assertLessEqual(got, {"ctrl", "alt", "win", "shift"})

    def test_work_area_is_a_sane_rectangle(self):
        left, top, right, bottom = macio.work_area_of_foreground()
        self.assertTrue(all(isinstance(v, int) for v in (left, top, right, bottom)))
        self.assertGreater(right - left, 300)
        self.assertGreater(bottom - top, 300)

    def test_password_check_is_false(self):
        self.assertFalse(macio.password_focused())

    def test_permission_report_lines(self):
        lines = macio.permission_report()
        self.assertTrue(lines and all(isinstance(x, str) for x in lines))
        self.assertTrue(any(x.startswith("Accessibility") for x in lines))

    def test_single_instance_across_two_processes(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from sqf import macio\n"
                "print(macio.acquire_single_instance('t.lock'), flush=True)\n"
                "sys.stdin.readline()")                      # hold the lock until the parent closes our stdin
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            first = subprocess.Popen([sys.executable, "-c", code, ROOT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     env=env, text=True)
            try:
                self.assertEqual(first.stdout.readline().strip(), "True")
                second = subprocess.run([sys.executable, "-c", code.replace("sys.stdin.readline()", ""), ROOT],
                                        capture_output=True, text=True, env=env, timeout=30, stdin=subprocess.DEVNULL)
                self.assertEqual(second.stdout.strip(), "False")        # the lock is held by the first
                first.stdin.close()
                first.wait(timeout=15)
                third = subprocess.run([sys.executable, "-c", code.replace("sys.stdin.readline()", ""), ROOT],
                                       capture_output=True, text=True, env=env, timeout=30, stdin=subprocess.DEVNULL)
                self.assertEqual(third.stdout.strip(), "True")          # released when the holder exited
            finally:
                first.kill()
                first.stdout.close()

    def test_key_names_match_what_the_hotkey_engine_expects(self):
        from pynput import keyboard as kb
        want = {kb.Key.ctrl: "ctrl", kb.Key.ctrl_r: "ctrl", kb.Key.cmd: "windows", kb.Key.cmd_r: "windows",
                kb.Key.alt: "alt", kb.Key.alt_r: "alt", kb.Key.alt_gr: "alt", kb.Key.shift: "shift", kb.Key.esc: "esc"}
        for key, name in want.items():
            self.assertEqual(macio._key_name(key), name, key)
        self.assertEqual(macio._key_name(kb.KeyCode.from_char("A")), "a")
        self.assertEqual(macio._key_name(kb.KeyCode.from_vk(0)), "")

    def test_two_key_hooks_start_together_without_a_listener_dying(self):
        import threading
        import time
        errors = []
        old = threading.excepthook
        threading.excepthook = lambda a: errors.append(repr(a.exc_value))      # pynput lazy-import race: KeyError
        try:
            unhooks = [macio.hook_keys(lambda e: None), macio.hook_keys(lambda e: None)]
            time.sleep(0.5)
            for u in unhooks:
                u()
        finally:
            threading.excepthook = old
        self.assertEqual(errors, [])

    def test_prepare_process_then_tk_does_not_crash_and_hides_the_dock_icon(self):
        # NSApplication must not exist before Tk makes its own subclass (else: "-[NSApplication macOSVersion]" abort)
        code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                "from sqf import macio; macio.prepare_process()\n"
                "import tkinter as tk; r = tk.Tk(); r.withdraw(); r.update()\n"
                "from AppKit import NSApp; print('policy', NSApp.activationPolicy()); r.destroy()")
        try:
            out = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            self.skipTest("Tk could not start here (no window server?)")
        self.assertEqual(out.returncode, 0, out.stderr[-400:])
        self.assertIn("policy 1", out.stdout)                           # 1 = accessory (no Dock icon, no menu bar)


if __name__ == "__main__":
    unittest.main()
