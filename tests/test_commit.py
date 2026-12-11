"""Committer: unit tests plus a randomized equivalence check against STOCR's own `/dictate` committer."""
import importlib.util
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from sqf.commit import Committer, sync_index, word_key  # noqa: E402

SERVER_FILE = r"D:\Documents\stocr\dictate_ws.py"


def feed(c, partials, final):
    out = []
    for p in partials:
        d, _ = c.on_partial(p)
        if d:
            out.append(d)
    d, end = c.on_final(final)
    if d:
        out.append(d)
    return "".join(out), end


class LiveMode(unittest.TestCase):
    def test_words_commit_after_agreement_and_holdback(self):
        c = Committer("live", agreement=2, holdback=1)
        self.assertEqual(c.on_partial("hello")[0], "")                 # one hypothesis: nothing is stable yet
        self.assertEqual(c.on_partial("hello world")[0], "hello")      # 'hello' agreed twice and 'world' follows it
        self.assertEqual(c.on_partial("hello world how")[0], " world")
        self.assertEqual(c.on_partial("hello world how are")[0], " how")

    def test_final_completes_phrase_without_retyping(self):
        c = Committer("live")
        typed, end = feed(c, ["hello", "hello world", "hello world how", "hello world how are"], "Hello world, how are you?")
        self.assertEqual(typed, "hello world how are you?")           # tail words carry the rescored punctuation
        self.assertFalse(end["revised"])

    def test_second_phrase_gets_a_separator_first_does_not(self):
        c = Committer("live")
        a, _ = feed(c, ["good", "good morning"], "Good morning.")
        b, _ = feed(c, ["how", "how are", "how are you"], "How are you?")
        self.assertFalse(a.startswith(" "))
        self.assertTrue(b.startswith(" "))
        self.assertEqual((a + b).count("how"), 1)

    def test_rewritten_word_is_never_typed_twice(self):
        c = Committer("live")
        typed, end = feed(c, ["we", "we sin", "we sin a", "we sin a song"], "We sing a song today.")
        self.assertEqual(typed.split().count("a"), 1)
        self.assertEqual(typed.split().count("song"), 1)
        self.assertTrue(typed.endswith("today."))

    def test_empty_final_resets_the_phrase(self):
        c = Committer("live")
        c.on_partial("uh")
        c.on_partial("uh huh")
        d, end = c.on_final("")
        self.assertEqual(d, "")
        self.assertEqual(c.typed, [])

    def test_reconnect_does_not_retype_the_open_phrase(self):
        c = Committer("live")
        got = [c.on_partial(p)[0] for p in ["call", "call my", "call my mum"]]
        c.on_reconnect()                                               # the dead connection's hypotheses are gone
        got += [c.on_partial(p)[0] for p in ["call", "call my", "call my mum", "call my mum now"]]
        d, _ = c.on_final("Call my mum now.")
        got.append(d)
        text = "".join(got)
        self.assertEqual(text.split().count("call"), 1)
        self.assertEqual(text.split().count("mum"), 1)
        self.assertEqual(" ".join(text.split()), "call my mum now.")


class PhraseMode(unittest.TestCase):
    def test_nothing_from_partials_one_delta_per_final(self):
        c = Committer("phrase")
        for p in ("hello", "hello world", "hello world how"):
            self.assertEqual(c.on_partial(p)[0], "")
        d, end = c.on_final("Hello world, how are you?")
        self.assertEqual(d, "Hello world, how are you?")             # rescored text exactly, punctuation included
        d2, _ = c.on_final("Fine thanks.")
        self.assertEqual(d2, " Fine thanks.")                          # later phrases are separated

    def test_reconnect_in_phrase_mode_loses_nothing(self):
        c = Committer("phrase")
        c.on_partial("half a")
        c.on_reconnect()
        c.on_partial("half a sentence")
        self.assertEqual(c.on_final("Half a sentence.")[0], "Half a sentence.")


class Helpers(unittest.TestCase):
    def test_word_key(self):
        self.assertEqual(word_key("Repent,"), "repent")
        self.assertEqual(word_key("don't"), "don't")

    def test_sync_index_prefix(self):
        self.assertEqual(sync_index(["a", "b"], ["a", "b", "c"]), 2)
        self.assertEqual(sync_index([], ["a"]), 0)


def _load_server_module():
    if not os.path.exists(SERVER_FILE):
        return None
    spec = importlib.util.spec_from_file_location("stocr_dictate_ws", SERVER_FILE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["stocr_dictate_ws"] = mod
    spec.loader.exec_module(mod)
    return mod


VOCAB = ("the quick brown fox jumps over lazy dog and then we sing a song about love hope peace today call my mum "
         "please send the invoice to accounts by friday afternoon thanks").split()


def _random_phrase(rng):
    n = rng.randint(2, 14)
    words = [rng.choice(VOCAB) for _ in range(n)]
    partials, prev = [], None
    for k in range(1, n + 1):
        cur = words[:k]
        if rng.random() < 0.3:                                         # the newest word is still half-heard
            cur = cur[:-1] + [cur[-1][: max(1, len(cur[-1]) - rng.randint(1, 3))]]
        if k > 2 and rng.random() < 0.2:                               # the model changes its mind about an earlier word
            j = rng.randint(max(0, k - 3), k - 2)
            cur = cur[:j] + [cur[j] + rng.choice(["s", "g", "d"])] + cur[j + 1:]
        text = " ".join(cur)
        if text != prev:
            partials.append(text)
            prev = text
    final = list(words)
    if rng.random() < 0.3:
        final[rng.randrange(n)] = rng.choice(VOCAB)                    # the rescore disagrees with a word
    final[0] = final[0].capitalize()
    final[-1] += rng.choice([".", "?", ""])
    return partials, " ".join(final)


@unittest.skipUnless(os.path.exists(SERVER_FILE), "stocr repo not present")
class MatchesServer(unittest.TestCase):
    def test_identical_to_dictate_ws_on_random_sessions(self):
        srv = _load_server_module()
        rng = random.Random(1234)
        for mode in ("live", "phrase"):
            for agreement, holdback in ((2, 1), (1, 0), (3, 2)):
                for _ in range(120):
                    ours, theirs = Committer(mode, agreement, holdback), srv.Committer(mode, agreement, holdback)
                    for _ in range(rng.randint(1, 4)):                 # several phrases per session
                        partials, final = _random_phrase(rng)
                        for p in partials:
                            self.assertEqual(ours.on_partial(p), theirs.on_partial(p), (mode, agreement, holdback, p))
                        self.assertEqual(ours.on_final(final), theirs.on_final(final), (mode, agreement, holdback, final))


if __name__ == "__main__":
    unittest.main()
