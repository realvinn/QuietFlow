"""Regression tests for app/secrets.py's .env writer.

.env is a secrets file. A partial rewrite loses credentials that may not exist
anywhere else, so everything here is a data-loss regression, not a cosmetic one.
Kept separate from test_secrets.py because these are about file handling rather
than the gist protocol.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import tempfile
import unittest
from pathlib import Path

from app import secrets


class TestEnvWriterSurvivesRealWorldFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self._orig = secrets.ENV_PATH
        secrets.ENV_PATH = self.path

    def tearDown(self):
        secrets.ENV_PATH = self._orig
        self.tmp.cleanup()

    def test_a_non_utf8_byte_does_not_destroy_the_file(self):
        """An editor saving an accented character as cp1252 used to wipe every
        other key in the file -- and write_local_keys still returned True."""
        self.path.write_bytes(
            b"# Andr\xe9's machine\n"
            b"GROQ_API_KEY=OLD\n"
            b"OPENROUTER_API_KEY=KEEP_ME\n"
            b"MY_OTHER=secret\n")
        self.assertTrue(secrets.write_local_keys({"GROQ_API_KEY": "NEW"}))
        after = self.path.read_bytes()
        self.assertIn(b"KEEP_ME", after, "an unrelated API key was destroyed")
        self.assertIn(b"MY_OTHER=secret", after, "an unmanaged variable was destroyed")
        self.assertIn(b"GROQ_API_KEY=NEW", after)
        self.assertNotIn(b"GROQ_API_KEY=OLD", after)

    def test_a_utf8_bom_does_not_duplicate_the_key(self):
        self.path.write_bytes(b"\xef\xbb\xbfGROQ_API_KEY=OLD\n")
        secrets.write_local_keys({"GROQ_API_KEY": "NEW"})
        after = self.path.read_bytes()
        self.assertEqual(after.count(b"GROQ_API_KEY"), 1,
                         "a BOM produced a second key line, stranding the old key")
        self.assertNotIn(b"OLD", after)

    def test_export_prefix_and_indentation_survive_a_rewrite(self):
        self.path.write_bytes(b"export GROQ_API_KEY=OLD\n  OPENROUTER_API_KEY = OLD2\n")
        secrets.write_local_keys({"GROQ_API_KEY": "NEW", "OPENROUTER_API_KEY": "NEW2"})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("export GROQ_API_KEY=NEW", text,
                      "dropping `export ` changes how a sourced .env behaves")
        self.assertIn("  OPENROUTER_API_KEY=NEW2", text)

    def test_crlf_line_endings_are_preserved(self):
        self.path.write_bytes(b"GROQ_API_KEY=OLD\r\nMY=x\r\n")
        secrets.write_local_keys({"GROQ_API_KEY": "NEW"})
        raw = self.path.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n\n", raw, "line endings got mangled")
        self.assertIn(b"MY=x", raw)

    def test_duplicate_assignments_collapse_to_one(self):
        self.path.write_bytes(b"GROQ_API_KEY=A\nGROQ_API_KEY=B\n")
        secrets.write_local_keys({"GROQ_API_KEY": "NEW"})
        raw = self.path.read_bytes()
        self.assertEqual(raw.count(b"GROQ_API_KEY"), 1)
        self.assertNotIn(b"=A", raw)
        self.assertNotIn(b"=B", raw)

    def test_comments_and_blank_lines_are_untouched(self):
        self.path.write_bytes(
            b"# top comment\n\nGROQ_API_KEY=OLD\n\n# trailing note\n")
        secrets.write_local_keys({"GROQ_API_KEY": "NEW"})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# top comment", text)
        self.assertIn("# trailing note", text)

    def test_local_keys_reads_a_cp1252_file(self):
        self.path.write_bytes(b"# caf\xe9\nGROQ_API_KEY=VALUE\n")
        self.assertEqual(secrets.local_keys().get("GROQ_API_KEY"), "VALUE",
                         "a non-UTF-8 .env made the UI report the key as unset")

    def test_a_value_containing_an_equals_sign_round_trips(self):
        self.path.write_bytes(b"GROQ_API_KEY=abc=def==\n")
        self.assertEqual(secrets.local_keys().get("GROQ_API_KEY"), "abc=def==")

    def test_writing_when_env_does_not_exist_yet(self):
        self.assertFalse(self.path.exists())
        self.assertTrue(secrets.write_local_keys({"GROQ_API_KEY": "NEW"}))
        self.assertIn("GROQ_API_KEY=NEW", self.path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
