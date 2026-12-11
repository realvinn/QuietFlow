"""Tests for app/singleton.py — the one-instance-at-a-time guard.

Two instances both bind the SAME global hotkey, so one Ctrl+Win starts two
recordings and two clipboard writes race into the same cursor. Easy to hit by
accident: launch from run.bat, then have the autostart entry fire at login.

Every test takes a PRIVATE mutex name. The first version of this file used the
production name, so the whole suite failed whenever a real QuietFlow happened to
be running — a test that depends on what else is open on the machine is worse
than no test.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app import singleton

# Unique per run, so concurrent test runs cannot collide either.
TEST_MUTEX = f"Global\\QuietFlow-TEST-{_os.getpid()}"


class TestSingleInstanceGuard(unittest.TestCase):
    def tearDown(self):
        singleton.release()

    def test_a_fresh_guard_can_be_taken(self):
        self.assertTrue(singleton.acquire(name=TEST_MUTEX))

    def test_acquire_is_idempotent_for_the_owner(self):
        """CreateMutexW reports ERROR_ALREADY_EXISTS even to the existing owner,
        so a naive implementation makes the app refuse to start against itself."""
        self.assertTrue(singleton.acquire(name=TEST_MUTEX))
        self.assertTrue(singleton.acquire(),
                        "the process that owns the guard was told it was taken")

    def test_a_separate_process_is_refused_while_we_hold_the_lock(self):
        self.assertTrue(singleton.acquire(name=TEST_MUTEX),
                        "could not take the test guard to begin with")
        root = Path(__file__).resolve().parent.parent
        child = subprocess.run(
            [sys.executable, "-c",
             f"from app import singleton; print(singleton.acquire(name=r'{TEST_MUTEX}'))"],
            capture_output=True, text=True, cwd=str(root), timeout=60)
        self.assertEqual(child.stdout.strip(), "False",
                         f"a second instance was not refused (stderr: {child.stderr[:200]})")

    def test_the_guard_is_released_for_the_next_process(self):
        self.assertTrue(singleton.acquire(name=TEST_MUTEX))
        singleton.release()
        root = Path(__file__).resolve().parent.parent
        child = subprocess.run(
            [sys.executable, "-c",
             f"from app import singleton; print(singleton.acquire(name=r'{TEST_MUTEX}'))"],
            capture_output=True, text=True, cwd=str(root), timeout=60)
        self.assertEqual(child.stdout.strip(), "True",
                         "the guard was not released, so a restart would be locked out")

    def test_release_is_safe_to_call_twice(self):
        singleton.acquire(name=TEST_MUTEX)
        singleton.release()
        singleton.release()      # must not raise

    def test_stale_lockfile_from_a_crash_does_not_block_startup(self):
        """The POSIX fallback path: a lock naming a dead PID must be taken over."""
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "quietflow.lock").write_text("999999999", encoding="utf-8")
            self.assertTrue(singleton._acquire_lockfile(data),
                            "a stale lock blocked startup forever")

    def test_a_live_pid_in_the_lockfile_does_block(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "quietflow.lock").write_text(str(_os.getppid()), encoding="utf-8")
            self.assertFalse(singleton._acquire_lockfile(data),
                             "a lock held by a live process was ignored")


if __name__ == "__main__":
    unittest.main()
