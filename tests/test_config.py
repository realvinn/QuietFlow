"""Config: no built-in server, the example config, --set-server, and how an empty endpoint list is reported."""
import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sqf import __main__ as cli  # noqa: E402
from sqf import config as cfgmod  # noqa: E402
from sqf.config import EndpointList  # noqa: E402


def _import_app():
    """sqf.app needs tkinter only to build windows; where Python has no Tk, a stub is enough to import it."""
    if importlib.util.find_spec("tkinter") is None and "tkinter" not in sys.modules:
        tk = types.ModuleType("tkinter")
        tk.Tk = object
        tk.font = types.ModuleType("tkinter.font")
        with mock.patch.dict(sys.modules, {"tkinter": tk, "tkinter.font": tk.font}):
            sys.modules.pop("sqf.app", None)
            sys.modules.pop("sqf.pill", None)
            try:
                return importlib.import_module("sqf.app")
            finally:
                sys.modules.pop("sqf.app", None)
                sys.modules.pop("sqf.pill", None)
    return importlib.import_module("sqf.app")


class TempHome(unittest.TestCase):
    """Each test gets its own SQF_HOME, no SQF_KEY and no gateway key file, and the CLI does not touch logging."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        env = {k: v for k, v in os.environ.items() if k not in ("SQF_KEY", "LOCALAPPDATA")}
        env["SQF_HOME"] = str(self.home)
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(cli, "setup_logging")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:                                  # argparse errors
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def saved(self):
        return json.loads((self.home / "config.json").read_text(encoding="utf-8"))


class Defaults(TempHome):
    def test_no_server_is_built_in(self):
        self.assertEqual(cfgmod.DEFAULTS["endpoints"], [])
        self.assertEqual(cfgmod.load()["endpoints"], [])                 # no config file at all

    def test_empty_list_stays_empty(self):
        self.assertEqual(cfgmod.normalize(dict(copy.deepcopy(cfgmod.DEFAULTS), endpoints=[]))["endpoints"], [])
        with self.assertLogs("sqf.config", "WARNING"):                  # every other key is missing too
            self.assertEqual(cfgmod.normalize({})["endpoints"], [])

    def test_invalid_endpoints_are_dropped_not_replaced(self):
        bad = {"endpoints": [{"url": "http://a/stream"}, "ws://b/stream", {"name": "x"}]}
        with self.assertLogs("sqf.config", "WARNING"):
            self.assertEqual(cfgmod.normalize(bad)["endpoints"], [])

    def test_user_endpoints_are_kept_in_order(self):
        eps = [{"name": "a", "url": "ws://192.168.1.50:17892/stream"}, {"name": "b", "url": "wss://speech.example.com/stream"}]
        (self.home / "config.json").write_text(json.dumps({"endpoints": eps}), encoding="utf-8")
        self.assertEqual(cfgmod.load()["endpoints"], eps)

    def test_empty_endpoint_list_object(self):
        eps = EndpointList([])
        self.assertEqual(len(eps), 0)
        self.assertFalse(eps)
        self.assertEqual(eps.order(), [])
        self.assertTrue(EndpointList.single("ws://192.168.1.50:17892/stream"))

    def test_message_names_the_config_file_and_both_fixes(self):
        msg = cfgmod.no_server_message()
        self.assertIn(str(self.home / "config.json"), msg)
        self.assertIn("python -m sqf --set-server ws://", msg)
        self.assertIn("wss://", msg)
        self.assertIn("--set-key", msg)
        self.assertIn("config.example.json", msg)


class Example(unittest.TestCase):
    def setUp(self):
        self.example = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))

    def test_has_every_setting_and_nothing_else(self):
        self.assertEqual(list(self.example), list(cfgmod.DEFAULTS))

    def test_values_are_the_defaults_except_the_placeholder_servers(self):
        for k, v in cfgmod.DEFAULTS.items():
            if k != "endpoints":
                self.assertEqual(self.example[k], v, k)
        self.assertEqual(self.example["endpoints"], [
            {"name": "lan", "url": "ws://192.168.1.50:17892/stream", "timeout": 0.8},
            {"name": "public", "url": "wss://speech.example.com/stream", "timeout": 8.0}])

    def test_it_loads_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text((ROOT / "config.example.json").read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(cfgmod.load(p), self.example)


class SetServer(TempHome):
    LAN = "ws://192.168.1.50:17892/stream"
    PUB = "wss://speech.example.com/stream"

    def test_adds_a_lan_server_and_saves(self):
        code, out, _ = self.cli("--set-server", self.LAN)
        self.assertEqual(code, 0)
        self.assertEqual(self.saved()["endpoints"], [{"name": "lan", "url": self.LAN, "timeout": 0.8}])
        self.assertIn(str(self.home / "config.json"), out)
        self.assertNotIn("--set-key", out)                               # ws:// needs no key
        self.assertEqual(cfgmod.load()["endpoints"][0]["url"], self.LAN)

    def test_appends_in_order_and_asks_for_a_key_for_wss(self):
        self.cli("--set-server", self.LAN)
        code, out, _ = self.cli("--set-server", self.PUB)
        self.assertEqual(code, 0)
        self.assertEqual([(e["name"], e["url"], e["timeout"]) for e in self.saved()["endpoints"]],
                         [("lan", self.LAN, 0.8), ("public", self.PUB, 8.0)])
        self.assertIn("python -m sqf --set-key", out)

    def test_wss_with_a_key_already_set_says_so(self):
        with mock.patch.dict(os.environ, {"SQF_KEY": "k"}):
            code, out, _ = self.cli("--set-server", self.PUB)
        self.assertEqual(code, 0)
        self.assertNotIn("run  python -m sqf --set-key", out)
        self.assertEqual(self.saved()["key"], "")                       # a key from SQF_KEY is not written to the file

    def test_same_url_twice_is_not_duplicated(self):
        self.cli("--set-server", self.LAN)
        code, out, _ = self.cli("--set-server", self.LAN + "  ")
        self.assertEqual(code, 0)
        self.assertIn("already", out)
        self.assertEqual(len(self.saved()["endpoints"]), 1)

    def test_second_server_of_a_kind_gets_a_unique_name(self):
        self.cli("--set-server", self.LAN)
        self.cli("--set-server", "ws://lan2.example.com:17892/stream")
        self.assertEqual([e["name"] for e in self.saved()["endpoints"]], ["lan", "lan2"])

    def test_bad_urls_are_refused_and_nothing_is_written(self):
        for url in ("http://speech.example.com/stream", "speech.example.com", "ws://", "ws://exa mple.com/stream", ""):
            with self.subTest(url=url):
                code, out, _ = self.cli("--set-server", url)
                self.assertEqual(code, 2)
                self.assertIn("Not a server URL", out)
                self.assertFalse((self.home / "config.json").exists())

    def test_keeps_the_other_settings(self):
        (self.home / "config.json").write_text(json.dumps({"mode": "chunk", "hotkey": ["f23", "f24"]}), encoding="utf-8")
        self.cli("--set-server", self.LAN)
        cfg = self.saved()
        self.assertEqual((cfg["mode"], cfg["hotkey"]), ("chunk", ["f23", "f24"]))


class EmptyEndpoints(TempHome):
    def test_selftest_explains_and_fails(self):
        with mock.patch.object(cli, "list_inputs", return_value=[]), \
                mock.patch.object(cli, "Mic", side_effect=cli.MicError("no microphone here")):
            code, out, _ = self.cli("--selftest")
        self.assertEqual(code, 1)
        self.assertIn("none configured", out)
        self.assertIn("--set-server", out)
        self.assertIn(str(self.home / "config.json"), out)
        self.assertIn("RESULT: not ready", out)

    def test_file_explains_and_fails_before_reading_the_wav(self):
        code, out, err = self.cli("--file", str(self.home / "does-not-exist.wav"))
        self.assertEqual(code, 2)
        self.assertIn("--set-server", err)
        self.assertEqual(out, "")

    def test_a_bad_url_flag_is_refused(self):
        code, _, err = self.cli("--url", "http://speech.example.com/stream", "--file", "x.wav")
        self.assertEqual(code, 2)
        self.assertIn("--url", err)

    def test_app_shows_the_message_and_exits_before_any_hook_or_window(self):
        appmod = _import_app()
        cfg = copy.deepcopy(cfgmod.DEFAULTS)
        shown = []
        with mock.patch.object(appmod.osio, "prepare_process"), \
                mock.patch.object(appmod.osio, "message_box", side_effect=lambda t, *a: shown.append(t)), \
                mock.patch.object(appmod.osio, "acquire_single_instance", side_effect=AssertionError("too far")), \
                mock.patch.object(appmod.tk, "Tk", side_effect=AssertionError("no window")):
            self.assertEqual(appmod.App(cfg, EndpointList([]), "").run(), 1)
        self.assertEqual(len(shown), 1)
        self.assertIn("--set-server", shown[0])


if __name__ == "__main__":
    unittest.main()
