"""Tests for app/secrets.py — cross-machine key sync via a private gist.

Hermetic: a fake `gh` is injected everywhere, so nothing here needs the GitHub
CLI, a network, an account, or the real .env. No test asserts on a key VALUE
beyond the fakes defined in this file.
"""
# Make `python tests/test_x.py` work, not just `python -m unittest discover`.
# Every test file here carries an `if __name__ == "__main__"` block promising
# direct execution, but running one directly puts tests/ on sys.path instead of
# the repo root, so `import app` failed in all of them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import tempfile
import unittest
from pathlib import Path

from app import secrets

FAKE_GROQ = "gsk_FAKEKEYFORTESTSONLY0123456789abcdef"
FAKE_OR = "sk-or-FAKEKEYFORTESTSONLY0123456789"


def fake_gh(responses):
    """Build a `gh` stub. `responses` maps a substring of the argv to (code, out, err).

    Records every call it receives on `.calls` so tests can assert that the fast
    path really made no calls at all.
    """
    def gh(args, timeout=30, stdin=None):
        gh.calls.append((list(args), stdin))
        joined = " ".join(args)
        for needle, result in responses.items():
            if needle in joined:
                return result
        return (1, "", f"unexpected gh call: {joined}")
    gh.calls = []
    return gh


GIST_LIST = "api gists --paginate"
GIST_READ = "gists/GID123"
AUTH = "auth status"


class TestParsing(unittest.TestCase):
    def test_parse_env_handles_real_world_shapes(self):
        got = secrets.parse_env(
            "# a comment\n"
            "\n"
            'export GROQ_API_KEY="abc"\n'
            "  OPENROUTER_API_KEY = def  \n"
            "MALFORMED\n"
            "EMPTY=\n"
        )
        self.assertEqual(got["GROQ_API_KEY"], "abc")
        self.assertEqual(got["OPENROUTER_API_KEY"], "def")
        self.assertEqual(got["EMPTY"], "")
        self.assertNotIn("MALFORMED", got)

    def test_redact_never_reveals_the_middle_and_stays_ascii(self):
        out = secrets.redact(FAKE_GROQ)
        self.assertNotIn(FAKE_GROQ, out)
        self.assertIn("...", out)
        self.assertIn(str(len(FAKE_GROQ)), out)
        out.encode("ascii")  # raises if we ever reintroduce a smart ellipsis

    def test_redact_short_and_empty_values(self):
        self.assertEqual(secrets.redact(""), "(empty)")
        self.assertEqual(secrets.redact("   "), "(empty)")
        self.assertIn("set", secrets.redact("abc"))
        self.assertNotIn("abc", secrets.redact("abc"))


class TestRequiredKeys(unittest.TestCase):
    def test_offline_needs_no_cloud_key(self):
        self.assertEqual(secrets.required_keys({"offline_mode": True}), [])

    def test_default_provider_needs_only_groq(self):
        self.assertEqual(secrets.required_keys({"llm_provider": "ollama"}), ["GROQ_API_KEY"])

    def test_openrouter_provider_also_needs_its_own_key(self):
        self.assertEqual(secrets.required_keys({"llm_provider": "openrouter"}),
                         ["GROQ_API_KEY", "OPENROUTER_API_KEY"])

    def test_provider_match_is_case_insensitive(self):
        self.assertIn("OPENROUTER_API_KEY", secrets.required_keys({"llm_provider": "OpenRouter"}))


class TestSyncGuards(unittest.TestCase):
    """The cheap refusals — none of these may touch `gh`."""

    def test_offline_mode_makes_zero_calls(self):
        gh = fake_gh({})
        changed, msg = secrets.sync_into_env({"offline_mode": True}, gh=gh, env={}, write=False)
        self.assertFalse(changed)
        self.assertEqual(gh.calls, [])
        self.assertIn("Offline", msg)

    def test_sync_disabled_makes_zero_calls(self):
        gh = fake_gh({})
        changed, _ = secrets.sync_into_env({"secrets_sync": False}, gh=gh, env={}, write=False)
        self.assertFalse(changed)
        self.assertEqual(gh.calls, [])

    def test_key_already_present_makes_zero_calls(self):
        """The common case: every launch on a working machine must be free."""
        gh = fake_gh({})
        changed, msg = secrets.sync_into_env(
            {"llm_provider": "ollama"}, gh=gh, env={"GROQ_API_KEY": FAKE_GROQ}, write=False)
        self.assertFalse(changed)
        self.assertEqual(gh.calls, [], "startup must not hit the network when the key is present")
        self.assertIn("already present", msg)

    def test_blank_optional_key_does_not_trigger_a_fetch(self):
        """An empty OPENROUTER key is normal and must not cost a round trip."""
        gh = fake_gh({})
        changed, _ = secrets.sync_into_env(
            {"llm_provider": "ollama"}, gh=gh,
            env={"GROQ_API_KEY": FAKE_GROQ, "OPENROUTER_API_KEY": ""}, write=False)
        self.assertFalse(changed)
        self.assertEqual(gh.calls, [])


class TestSyncHappyPath(unittest.TestCase):
    def test_fresh_machine_pulls_the_key(self):
        gh = fake_gh({
            AUTH: (0, "logged in", ""),
            GIST_LIST: (0, "GID123\n", ""),
            GIST_READ: (0, f"GROQ_API_KEY={FAKE_GROQ}\n", ""),
        })
        env, cfg = {}, {"llm_provider": "ollama"}
        changed, msg = secrets.sync_into_env(cfg, gh=gh, env=env, write=False)
        self.assertTrue(changed, msg)
        self.assertEqual(env["GROQ_API_KEY"], FAKE_GROQ)
        self.assertEqual(cfg["secrets_gist_id"], "GID123",
                         "the discovered gist id must be cached for next launch")

    def test_cached_gist_id_skips_the_discovery_call(self):
        gh = fake_gh({
            AUTH: (0, "logged in", ""),
            GIST_READ: (0, f"GROQ_API_KEY={FAKE_GROQ}\n", ""),
        })
        changed, msg = secrets.sync_into_env(
            {"secrets_gist_id": "GID123"}, gh=gh, env={}, write=False)
        self.assertTrue(changed, msg)
        self.assertFalse(any(GIST_LIST in " ".join(a) for a, _ in gh.calls),
                         "a cached id must skip the paginated list call")

    def test_local_key_wins_over_the_gist(self):
        """A deliberately machine-specific key is never silently overwritten."""
        gh = fake_gh({
            AUTH: (0, "logged in", ""),
            GIST_READ: (0, f"GROQ_API_KEY={FAKE_GROQ}\nOPENROUTER_API_KEY={FAKE_OR}\n", ""),
        })
        env = {"GROQ_API_KEY": "local-machine-key"}
        changed, _ = secrets.sync_into_env(
            {"secrets_gist_id": "GID123", "llm_provider": "openrouter"},
            gh=gh, env=env, write=False)
        self.assertTrue(changed)
        self.assertEqual(env["GROQ_API_KEY"], "local-machine-key")
        self.assertEqual(env["OPENROUTER_API_KEY"], FAKE_OR)

    def test_force_overwrites_local(self):
        gh = fake_gh({
            AUTH: (0, "logged in", ""),
            GIST_READ: (0, f"GROQ_API_KEY={FAKE_GROQ}\n", ""),
        })
        env = {"GROQ_API_KEY": "stale"}
        changed, _ = secrets.sync_into_env(
            {"secrets_gist_id": "GID123"}, force=True, gh=gh, env=env, write=False)
        self.assertTrue(changed)
        self.assertEqual(env["GROQ_API_KEY"], FAKE_GROQ)


class TestSyncFailureModes(unittest.TestCase):
    def test_gh_not_installed_degrades_quietly(self):
        gh = fake_gh({AUTH: (127, "", "gh not installed")})
        changed, msg = secrets.sync_into_env({}, gh=gh, env={}, write=False)
        self.assertFalse(changed)
        self.assertIn("gh auth login", msg)

    def test_no_gist_on_the_account(self):
        gh = fake_gh({AUTH: (0, "ok", ""), GIST_LIST: (0, "\n", "")})
        changed, msg = secrets.sync_into_env({}, gh=gh, env={}, write=False)
        self.assertFalse(changed)
        self.assertIn("No synced keys", msg)

    def test_gist_exists_but_file_is_missing(self):
        gh = fake_gh({AUTH: (0, "ok", ""), GIST_READ: (0, "null", "")})
        changed, msg = secrets.sync_into_env(
            {"secrets_gist_id": "GID123"}, gh=gh, env={}, write=False)
        self.assertFalse(changed)
        self.assertIn("No synced keys", msg)

    def test_exhausted_budget_gives_up_instead_of_hanging(self):
        gh = fake_gh({AUTH: (0, "ok", "")})
        changed, msg = secrets.sync_into_env(
            {"secrets_gist_id": "GID123"}, gh=gh, env={}, write=False, budget_seconds=0)
        self.assertFalse(changed)
        self.assertIsInstance(msg, str)

    def test_budget_is_passed_down_as_a_shrinking_timeout(self):
        seen = []

        def gh(args, timeout=30, stdin=None):
            seen.append(timeout)
            return (0, "ok", "") if AUTH in " ".join(args) else (0, "null", "")

        secrets.sync_into_env({"secrets_gist_id": "GID123"}, gh=gh, env={},
                              write=False, budget_seconds=5)
        self.assertTrue(seen, "gh should have been called")
        self.assertTrue(all(t <= 5 for t in seen),
                        f"no sub-call may exceed the whole budget: {seen}")


class TestPush(unittest.TestCase):
    def test_creates_a_secret_gist(self):
        gh = fake_gh({
            GIST_LIST: (0, "", ""),
            "gists -X POST": (0, '{"id": "NEWGID"}', ""),
        })
        gid, msg = secrets.push({"GROQ_API_KEY": FAKE_GROQ}, gh=gh)
        self.assertEqual(gid, "NEWGID", msg)
        post = [(a, s) for a, s in gh.calls if "POST" in " ".join(a)][0]
        self.assertIn('"public": false', post[1],
                      "the gist must never be created public")
        self.assertIn(FAKE_GROQ, post[1])

    def test_updates_an_existing_gist_instead_of_creating_a_second(self):
        gh = fake_gh({
            GIST_LIST: (0, "GID123\n", ""),
            "gists/GID123 -X PATCH": (0, "{}", ""),
        })
        gid, msg = secrets.push({"GROQ_API_KEY": FAKE_GROQ}, gh=gh)
        self.assertEqual(gid, "GID123", msg)
        self.assertFalse(any("POST" in " ".join(a) for a, _ in gh.calls))

    def test_refuses_to_push_nothing(self):
        gh = fake_gh({})
        gid, msg = secrets.push({"GROQ_API_KEY": "  "}, gh=gh)
        self.assertIsNone(gid)
        self.assertEqual(gh.calls, [])
        self.assertIn("No keys", msg)

    def test_unmanaged_keys_are_never_uploaded(self):
        gh = fake_gh({
            GIST_LIST: (0, "", ""),
            "gists -X POST": (0, '{"id": "NEWGID"}', ""),
        })
        secrets.push({"GROQ_API_KEY": FAKE_GROQ, "MY_PRIVATE_TOKEN": "nope"}, gh=gh)
        post = [(a, s) for a, s in gh.calls if "POST" in " ".join(a)][0]
        self.assertNotIn("nope", post[1])
        self.assertNotIn("MY_PRIVATE_TOKEN", post[1])


class TestWriteLocalKeys(unittest.TestCase):
    """write_local_keys edits the real ENV_PATH, so each test redirects it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self._orig = secrets.ENV_PATH
        secrets.ENV_PATH = self.path

    def tearDown(self):
        secrets.ENV_PATH = self._orig
        self.tmp.cleanup()

    def test_preserves_comments_and_unmanaged_lines(self):
        self.path.write_text(
            "# my notes\nGROQ_API_KEY=old\nMY_OWN_VAR=keepme\n", encoding="utf-8")
        secrets.write_local_keys({"GROQ_API_KEY": FAKE_GROQ})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# my notes", text)
        self.assertIn("MY_OWN_VAR=keepme", text)
        self.assertIn(f"GROQ_API_KEY={FAKE_GROQ}", text)
        self.assertNotIn("old", text)

    def test_appends_a_key_that_was_not_there(self):
        self.path.write_text("# just a comment\n", encoding="utf-8")
        secrets.write_local_keys({"GROQ_API_KEY": FAKE_GROQ})
        self.assertIn(f"GROQ_API_KEY={FAKE_GROQ}", self.path.read_text(encoding="utf-8"))

    def test_blank_value_never_clobbers_a_working_key(self):
        self.path.write_text(f"GROQ_API_KEY={FAKE_GROQ}\n", encoding="utf-8")
        secrets.write_local_keys({"GROQ_API_KEY": ""})
        self.assertIn(FAKE_GROQ, self.path.read_text(encoding="utf-8"))

    def test_works_when_env_does_not_exist_yet(self):
        self.assertFalse(self.path.exists())
        secrets.write_local_keys({"GROQ_API_KEY": FAKE_GROQ})
        self.assertIn(f"GROQ_API_KEY={FAKE_GROQ}", self.path.read_text(encoding="utf-8"))

    def test_handles_export_prefixed_lines(self):
        self.path.write_text("export GROQ_API_KEY=old\n", encoding="utf-8")
        secrets.write_local_keys({"GROQ_API_KEY": FAKE_GROQ})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn(FAKE_GROQ, text)
        self.assertNotIn("old", text)




class TestModelDefaultsAreLive(unittest.TestCase):
    """Guards the failure that silently broke every dictation for ten days.

    Groq retired llama-3.1-8b-instant and llama-3.3-70b-versatile on 2026-08-16.
    The config pinned the first and _chat_fallback's safety net was the second, so
    both hops 404'd and the app inserted raw, unformatted text every single time
    while reporting success. Nothing caught it because nothing asserted that the
    models we ship actually still exist.

    Add to KNOWN_DEAD whenever Groq announces a shutdown:
    https://console.groq.com/docs/deprecations
    """

    KNOWN_DEAD = {
        "llama-3.1-8b-instant",                      # shut down 2026-08-16
        "llama-3.3-70b-versatile",                   # shut down 2026-08-16
        "qwen/qwen3-32b",                            # shut down 2026-07-17
        "meta-llama/llama-4-scout-17b-16e-instruct",  # shut down 2026-07-17
        "moonshotai/kimi-k2-instruct-0905",          # shut down 2026-04-15
        "llama-3.2-11b-vision-preview",
        "llama-3.2-90b-vision-preview",
        "llama3-8b-8192",
    }

    def test_no_shipped_default_is_a_retired_model(self):
        from app import pipeline
        for label, table in (("cleanup", pipeline.DEFAULT_LLM_MODELS),
                             ("answer", pipeline.DEFAULT_ANSWER_MODELS),
                             ("vision", pipeline.DEFAULT_VISION_MODELS)):
            for provider, model in table.items():
                self.assertNotIn(
                    model, self.KNOWN_DEAD,
                    f"{label} default for {provider} is the retired model {model!r}")

    def test_config_example_does_not_pin_a_retired_model(self):
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        cfg = json.loads((root / "config.example.json").read_text(encoding="utf-8"))
        for key in ("llm_model", "answer_model", "vision_model", "stt_model"):
            self.assertNotIn(cfg.get(key), self.KNOWN_DEAD,
                             f"config.example.json pins retired model in {key}")

    def test_no_default_collapses_its_own_fallback(self):
        """_chat_fallback retries with `default_map[provider]` and SKIPS the retry
        when that equals the model it just tried. So for each path, the default
        must not be the only thing that path would fall back to.

        The first version of this guard compared cleanup vs answer -- a pair
        _chat_fallback never compares -- and therefore sailed past the collapse
        that actually shipped: the Groq VISION default was set to the same string
        as the answer default, making the vision retry dead code.
        """
        from app import pipeline
        for provider in ("groq", "openrouter", "ollama"):
            vision = pipeline.DEFAULT_VISION_MODELS.get(provider)
            answer = pipeline.DEFAULT_ANSWER_MODELS.get(provider)
            if vision is None:
                continue          # "no vision model" is an explicit, handled state
            if vision == "auto":
                # A sentinel, not a model id: resolve_vision_model swaps it for a
                # detected local tag before any request is made, so two "auto"
                # entries are not a collapse.
                continue
            self.assertNotEqual(
                vision, answer,
                f"{provider}: vision and answer defaults are the same string, so "
                "_chat_fallback's retry for screen questions can never fire")


if __name__ == "__main__":
    unittest.main()
