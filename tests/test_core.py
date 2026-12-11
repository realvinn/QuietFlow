"""Headless unit tests for QuietFlow's pure logic (no audio/GUI/network).

Run from the repo root:  python3 -m unittest discover -s tests -t .
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
# Every test file here carries an `if __name__ == "__main__"` block promising
# direct execution, but running one directly puts tests/ on sys.path instead of
# the repo root, so `import app` failed in all of them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import unittest

from app import intents, pipeline
from app.context import WindowInfo, classify_window
from app.pipeline import (STRENGTHS, STRENGTH_ORDER, build_answer_messages,
                          fallback_cleanup, apply_voice_commands, looks_like_answer,
                          resolve_answer_model, resolve_vision_model, too_compressed,
                          omits_numbers, _email_system, _cleanup_system)


class TestIntents(unittest.TestCase):
    def test_plain_transcribe(self):
        it = intents.resolve("hello there this is a test", context="generic")
        self.assertEqual(it.kind, "transcribe")
        self.assertFalse(it.raw_terminal)

    def test_email_keyword(self):
        it = intents.resolve("new email hey john thanks for the update", context="generic")
        self.assertEqual(it.kind, "email")
        self.assertEqual(it.text, "hey john thanks for the update")

    def test_bare_email_word_is_not_a_command(self):
        # "Email is down again" must be dictated verbatim, not turned into an email.
        it = intents.resolve("email is down again today", context="generic")
        self.assertEqual(it.kind, "transcribe")
        self.assertEqual(it.text, "email is down again today")

    def test_write_an_email(self):
        it = intents.resolve("write an email to the team about Friday", context="generic")
        self.assertEqual(it.kind, "email")
        self.assertEqual(it.text, "to the team about Friday")

    def test_emailing_is_not_a_command(self):
        # "emailing" must NOT match the "email" command (word boundary).
        it = intents.resolve("emailing the client later today", context="generic")
        self.assertEqual(it.kind, "transcribe")

    def test_answer_keyword(self):
        it = intents.resolve("answer this what is the capital of France", context="generic")
        self.assertEqual(it.kind, "answer")
        self.assertEqual(it.text, "what is the capital of France")
        self.assertFalse(it.screenshot)

    def test_bare_answer_word_is_not_a_command(self):
        # "Answer the phone" must be dictated verbatim, not sent to the Ask model.
        it = intents.resolve("answer the phone if it rings", context="generic")
        self.assertEqual(it.kind, "transcribe")
        self.assertEqual(it.text, "answer the phone if it rings")

    def test_bare_question_word_is_not_a_command(self):
        it = intents.resolve("question everything you read online", context="generic")
        self.assertEqual(it.kind, "transcribe")

    def test_screen_keyword(self):
        it = intents.resolve("look at my screen what does this error mean")
        self.assertEqual(it.kind, "answer")
        self.assertTrue(it.screenshot)
        self.assertEqual(it.text, "what does this error mean")

    def test_forced_answer(self):
        it = intents.resolve("how do I sort a list in python", forced="answer")
        self.assertEqual(it.kind, "answer")
        self.assertFalse(it.screenshot)

    def test_forced_answer_with_spoken_screen(self):
        it = intents.resolve("look at my screen and explain it", forced="answer")
        self.assertEqual(it.kind, "answer")
        self.assertTrue(it.screenshot)

    def test_forced_answer_screen(self):
        it = intents.resolve("what is this", forced="answer_screen")
        self.assertEqual(it.kind, "answer")
        self.assertTrue(it.screenshot)

    def test_terminal_forces_raw(self):
        it = intents.resolve("git status please", context="terminal")
        self.assertEqual(it.kind, "transcribe")
        self.assertTrue(it.raw_terminal)

    def test_mail_context_auto_email(self):
        it = intents.resolve("hi team quick update", context="mail")
        self.assertEqual(it.kind, "email")
        self.assertEqual(it.source, "context")

    def test_email_disabled(self):
        cfg = {"email_mode_enabled": False}
        it = intents.resolve("new email hey there", context="mail", cfg=cfg)
        self.assertEqual(it.kind, "transcribe")


class TestContext(unittest.TestCase):
    def test_gmail_in_chrome(self):
        info = WindowInfo("Inbox (12) - user@example.com - Gmail - Google Chrome", "chrome.exe")
        self.assertEqual(classify_window(info), "mail")

    def test_youtube_in_chrome_is_browser(self):
        self.assertEqual(classify_window(WindowInfo("YouTube - Google Chrome", "chrome.exe")), "browser")

    def test_outlook_web(self):
        self.assertEqual(classify_window(WindowInfo("Mail - Jane Doe - Outlook", "msedge.exe")), "mail")

    def test_outlook_desktop(self):
        self.assertEqual(classify_window(WindowInfo("Inbox", "outlook.exe")), "mail")

    def test_terminal(self):
        self.assertEqual(classify_window(WindowInfo("Windows PowerShell", "powershell.exe")), "terminal")
        self.assertEqual(classify_window(WindowInfo("", "WindowsTerminal.exe")), "terminal")

    def test_code(self):
        self.assertEqual(classify_window(WindowInfo("main.py - QuietFlow - Visual Studio Code", "code.exe")), "code")

    def test_generic(self):
        self.assertEqual(classify_window(WindowInfo("Untitled - Notepad", "notepad.exe")), "generic")


class TestCleanupGuard(unittest.TestCase):
    def test_too_compressed_standard(self):
        raw = ("so basically what I want to say is that the quarterly numbers came in "
               "really strong and we beat our targets across every region")
        self.assertTrue(too_compressed(raw, "Numbers were good.", "standard"))
        self.assertFalse(too_compressed(raw, raw, "standard"))

    def test_short_input_not_judged(self):
        self.assertFalse(too_compressed("hello there", "Hi.", "standard"))

    def test_polished_allows_compression(self):
        raw = ("um so I think that maybe we could possibly consider perhaps looking into "
               "the option of doing the thing at some point in the near future")
        # Polished is allowed to tighten hard.
        self.assertFalse(too_compressed(raw, "We should consider doing this soon.", "polished"))

    def test_fallback_cleanup(self):
        self.assertEqual(fallback_cleanup("um hello uh world"), "Hello world.")

    def test_voice_commands(self):
        self.assertEqual(apply_voice_commands("line one new line line two"), "line one\nline two")
        self.assertEqual(apply_voice_commands("first point new paragraph second point"),
                         "first point\n\nsecond point")

    def test_voice_commands_leave_literal_usage_alone(self):
        # A determiner before the phrase marks it as literal content, not a command.
        self.assertEqual(apply_voice_commands("draw a new line on the chart"),
                         "draw a new line on the chart")
        self.assertEqual(apply_voice_commands("start a new paragraph in chapter two"),
                         "start a new paragraph in chapter two")
        self.assertEqual(apply_voice_commands("comment on each new line of the file"),
                         "comment on each new line of the file")

    def test_omits_numbers(self):
        self.assertTrue(omits_numbers("meet at 3:30 in room 204", "Let's meet in the room."))
        self.assertFalse(omits_numbers("meet at 3:30 in room 204",
                                       "Let's meet at 3:30 in room 204."))
        self.assertFalse(omits_numbers("no numbers here at all", "None here."))
        # thousands separators normalize: 4,500 == 4500
        self.assertFalse(omits_numbers("it costs 4,500 dollars", "It costs 4500 dollars."))
        self.assertTrue(omits_numbers("it costs 4,500 dollars", "It costs a lot."))

    def test_answer_leak_detection(self):
        self.assertTrue(looks_like_answer("what time is it", "It is currently 3:00 PM."))
        self.assertFalse(looks_like_answer("what time is it", "What time is it?"))


class TestAnswerPayload(unittest.TestCase):
    def test_text_message(self):
        msgs = build_answer_messages("what is 2 plus 2")
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["content"], "what is 2 plus 2")

    def test_vision_message(self):
        msgs = build_answer_messages("what is this", image_b64="QUJD")
        content = msgs[1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,QUJD"))

    def test_model_resolution(self):
        """Asserts the resolution RULE, not a model name.

        This test used to hardcode "meta-llama/llama-4-scout-17b-16e-instruct".
        Groq retired that model on 2026-07-17 and the test kept passing, because a
        literal that matches a literal proves nothing about whether the model still
        exists. Pinning names here is how the deprecation went unnoticed; the
        liveness check now lives in tests/test_secrets.py against a KNOWN_DEAD set.
        """
        from app.pipeline import DEFAULT_ANSWER_MODELS, DEFAULT_VISION_MODELS
        # No override -> the shipped default for that provider.
        self.assertEqual(resolve_answer_model("groq", {}), DEFAULT_ANSWER_MODELS["groq"])
        self.assertEqual(resolve_vision_model("groq", {}), DEFAULT_VISION_MODELS["groq"])
        self.assertEqual(resolve_vision_model("openrouter", {}), DEFAULT_VISION_MODELS["openrouter"])
        # An explicit config value always wins over the default.
        self.assertEqual(resolve_answer_model("groq", {"answer_model": "x"}), "x")
        self.assertEqual(resolve_vision_model("groq", {"vision_model": "y"}), "y")
        # "auto" means "use the default", not a literal model called "auto".
        self.assertEqual(resolve_answer_model("groq", {"answer_model": "auto"}),
                         DEFAULT_ANSWER_MODELS["groq"])


class TestPrompts(unittest.TestCase):
    def test_strengths(self):
        self.assertEqual(STRENGTH_ORDER, ["verbatim", "light", "standard", "concise", "polished"])
        for lv in STRENGTH_ORDER:
            self.assertIn(lv, STRENGTHS)
        # min_ratio should fall as we go more aggressive
        ratios = [STRENGTHS[lv]["min_ratio"] for lv in STRENGTH_ORDER]
        self.assertEqual(ratios, sorted(ratios, reverse=True))

    def test_email_system_signature(self):
        self.assertIn("Alex Example", _email_system("Alex Example")["content"])
        self.assertIn("without inventing a name", _email_system("")["content"])

    def test_cleanup_system_has_strength_text(self):
        sys_std = _cleanup_system("standard")["content"]
        self.assertIn("never summarize", sys_std.lower() if False else sys_std)
        self.assertIn("never drop", sys_std)


class TestSnippets(unittest.TestCase):
    def setUp(self):
        from app import snippets
        self.s = snippets

    def test_full_match(self):
        m = {"my address": "1 Example St\nSpringfield"}
        self.assertEqual(self.s.expand_full("My address.", m), "1 Example St\nSpringfield")
        self.assertEqual(self.s.expand_full("my  address", m), "1 Example St\nSpringfield")

    def test_full_no_match(self):
        self.assertIsNone(self.s.expand_full("something else", {"my address": "x"}))

    def test_inline(self):
        m = {"my email": "me@example.com"}
        out, used = self.s.expand_inline("please cc my email on that", m)
        self.assertEqual(out, "please cc me@example.com on that")
        self.assertTrue(used)

    def test_inline_longest_first(self):
        m = {"sig": "S", "signature block": "Best,\nMe"}
        out, used = self.s.expand_inline("add signature block here", m)
        self.assertEqual(out, "add Best,\nMe here")
        self.assertTrue(used)

    def test_inline_none(self):
        out, used = self.s.expand_inline("nothing here", {"trigger": "x"})
        self.assertEqual(out, "nothing here")
        self.assertFalse(used)


class TestStats(unittest.TestCase):
    def setUp(self):
        from app import stats
        self.stats = stats
        self.entries = [
            {"ts": "2026-06-18T10:00:00", "text": "one two three four five",
             "timings": {"total": 1.0, "stt": 0.5, "llm": 0.4, "insert": 0.1, "kind": "transcribe"}},
            {"ts": "2026-06-18T11:00:00", "text": "what is the capital",
             "timings": {"total": 2.0, "stt": 0.6, "llm": 1.3, "insert": 0.1, "kind": "answer"}},
            {"ts": "2026-06-17T09:00:00", "text": "older entry here now",
             "timings": {"total": 1.5, "stt": 0.5, "llm": 0.9, "insert": 0.1, "kind": "transcribe"}},
        ]

    def test_totals(self):
        s = self.stats.compute(self.entries)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["total_words"], 5 + 4 + 4)
        self.assertGreater(s["time_saved_s"], 0)
        self.assertEqual(s["kinds"].get("answer"), 1)
        self.assertEqual(s["kinds"].get("transcribe"), 2)

    def test_by_day_window(self):
        s = self.stats.compute(self.entries)
        self.assertEqual(len(s["by_day"]), 14)  # always a 14-day window

    def test_render_html(self):
        html = self.stats.render_html(self.stats.compute(self.entries))
        self.assertIn("<html", html)
        self.assertIn("QuietFlow usage", html)
        self.assertIn("time saved", html)
        self.assertIn("Words per day", html)

    def test_empty(self):
        s = self.stats.compute([])
        self.assertEqual(s["total"], 0)
        html = self.stats.render_html(s)  # must not crash on empty
        self.assertIn("<html", html)


class TestCalibrate(unittest.TestCase):
    def setUp(self):
        import struct
        from app import calibrate
        self.cal = calibrate
        self.tone = lambda amp, n=8000: struct.pack("<%dh" % n, *([amp, -amp] * (n // 2)))

    def test_rms_and_level(self):
        self.assertLess(self.cal.rms(self.tone(40)), 60)
        self.assertGreater(self.cal.level_0_100(self.cal.rms(self.tone(6000))), 0)
        self.assertEqual(self.cal.level_0_100(0), 0)

    def test_threshold_buckets(self):
        self.assertEqual(self.cal.recommend_threshold(30), 0.40)
        self.assertEqual(self.cal.recommend_threshold(200), 0.60)
        self.assertEqual(self.cal.recommend_threshold(1000), 0.75)

    def test_assess(self):
        noise = self.cal.rms(self.tone(40))
        good = self.tone(6000)
        a = self.cal.assess(noise, self.cal.rms(good), self.cal.peak(good))
        self.assertTrue(a["snr_ok"])
        self.assertFalse(a["clipping"])
        clip = self.tone(32760)
        self.assertTrue(self.cal.assess(noise, self.cal.rms(clip), self.cal.peak(clip))["clipping"])

    def test_wav_body(self):
        self.assertEqual(self.cal.wav_body(b"RIFF" + b"x" * 40 + b"\x01\x02"), b"\x01\x02")


class TestTextbox(unittest.TestCase):
    def setUp(self):
        from app import textbox
        self.tb = textbox

    def test_password(self):
        self.assertTrue(self.tb.classify("EditControl", True, "Edit")["password"])
        self.assertEqual(self.tb.classify("PasswordBox", False, "")["kind"], "password")

    def test_document_multiline(self):
        d = self.tb.classify("DocumentControl", False, "")
        self.assertEqual(d["kind"], "document")
        self.assertTrue(d["multiline"])

    def test_edit_singleline(self):
        e = self.tb.classify("EditControl", False, "Edit", multiline=False)
        self.assertEqual(e["kind"], "edit")
        self.assertFalse(e["multiline"])

    def test_unknown(self):
        u = self.tb.classify("ButtonControl", False, "Button")
        self.assertEqual(u["kind"], "unknown")
        self.assertIsNone(u["editable"])

    def test_inspect_safe_offwindows(self):
        out = self.tb.inspect()
        self.assertIn("password", out)
        self.assertFalse(out["password"])


class TestPlatformInfo(unittest.TestCase):
    def test_os(self):
        from app import platform_info as pi
        self.assertIn(pi.os_name(), ("windows", "macos", "linux", "other"))
        self.assertIsInstance(pi.is_windows(), bool)
        self.assertIn("python.org", pi.WIN_PY_INSTALLER)
        self.assertTrue(pi.python_install_hint())


class TestCalibrateSilenceFloor(unittest.TestCase):
    def test_recommends_floor_between_noise_and_speech(self):
        from app import calibrate
        a = calibrate.assess(noise_rms=40, speech_rms=600, speech_peak=8000)
        self.assertIsNotNone(a["silence_rms"])
        self.assertGreater(a["silence_rms"], 40)   # above the room noise floor
        self.assertLess(a["silence_rms"], 600)     # below actual speech

    def test_no_recommendation_when_snr_poor(self):
        from app import calibrate
        a = calibrate.assess(noise_rms=300, speech_rms=350, speech_peak=4000)
        self.assertIsNone(a["silence_rms"])        # too noisy to trust the numbers


if __name__ == "__main__":
    unittest.main()
