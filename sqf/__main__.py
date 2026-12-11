"""SQF command line.  `python -m sqf` runs the dictation app; the other flags are tools.

  python -m sqf                      run (hotkeys + the pill)
  python -m sqf --selftest           check config, key, every endpoint and the microphone
  python -m sqf --file talk.wav      transcribe a 16 kHz mono WAV the way a live session would, print what it would type
  python -m sqf --set-server URL     add a STOCR server: ws://HOST:17892/stream (LAN, no key) or wss://HOST/stream (key)
  python -m sqf --set-key            store the API key for wss:// endpoints (hidden prompt)
  python -m sqf --list-mics          list input devices
  python -m sqf --autostart on|off   start with Windows
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import logging.handlers
import math
import sys
import threading
import time
import wave
from array import array

from . import __version__, osio
from . import config as cfgmod
from .audio import SR, AudioLog, Mic, MicError, feed_pcm, list_inputs
from .session import START, Session


def setup_logging(debug: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
    try:
        cfgmod.home_dir().mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(cfgmod.home_dir() / "sqf.log", maxBytes=200_000, backupCount=1, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None and (debug or sys.stderr.isatty()):
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    # websockets at DEBUG logs every frame, i.e. the transcript, and the handshake headers, i.e. the key: never.
    logging.getLogger("websockets").setLevel(logging.WARNING)


def load_wav(path: str) -> bytes:
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SR, 1, 2):
            raise SystemExit(f"{path}: need 16 kHz, mono, 16-bit PCM (got {w.getframerate()} Hz, {w.getnchannels()} ch, "
                             f"{8 * w.getsampwidth()}-bit). Convert with: ffmpeg -i in.wav -ar 16000 -ac 1 -sample_fmt s16 out.wav")
        return w.readframes(w.getnframes())


def cmd_file(args, cfg, endpoints, key) -> int:
    if not endpoints:
        print(cfgmod.no_server_message(), file=sys.stderr)
        return 2
    pcm = load_wav(args.file) + bytes(int(1.2 * SR) * 2)           # a little silence so the last phrase closes on its own
    audio = AudioLog(max_seconds=len(pcm) / (2 * SR) + 60)
    events = []
    sess = Session(endpoints, key, cfg["mode"], audio, lambda d, first: print(d, end="", flush=True),
                   lambda k, d: events.append((k, d)), agreement=cfg["agreement"], holdback=cfg["holdback"],
                   grace_s=cfg["finish_grace_seconds"])
    t0 = time.monotonic()
    sess.start()
    feed_pcm(audio, pcm, speed=args.speed, close=True)
    sess.finish()
    sess.join(len(pcm) / (2 * SR) + 120)
    st = sess.stats
    print(f"\n[{cfg['mode']} mode, {len(pcm) / (2 * SR):.1f}s of audio, {time.monotonic() - t0:.1f}s, endpoint {st.endpoint or '-'}, "
          f"{st.finals} phrases, {st.reconnects} reconnects, outcome {st.outcome}]", file=sys.stderr)
    for kind, data in events:
        if kind in ("giveup", "warn", "auth_failed"):
            print(f"[{kind}] {data}", file=sys.stderr)
    return 0 if st.outcome == "done" else 1


def cmd_selftest(cfg, endpoints, key) -> int:
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect
    path = cfgmod.config_path()
    print(f"SQF {__version__}   config: {path} ({'found' if path.exists() else 'not created yet, defaults in use'})")
    print(f"mode: {cfg['mode']}   hotkey: {'+'.join(cfg['hotkey'])}   switch mode: {'+'.join(cfg['mode_hotkey'])}   "
          f"API key: {'set' if key else 'not set'}")
    ready_any = False
    print("endpoints:")
    if not endpoints:
        print("  none configured")
        print("  " + cfgmod.no_server_message().replace("\n", "\n  "))
    for ep in endpoints.items:
        t0 = time.monotonic()
        try:
            ws = connect(ep.url, additional_headers=ep.headers(key), open_timeout=ep.timeout, close_timeout=2,
                         compression=None, legacy=True)
            ws.send(json.dumps(START))
            ready = json.loads(ws.recv(timeout=max(ep.timeout, 3.0)))
            ws.close()
            print(f"  {ep.name:8} {ep.url}  READY in {1000 * (time.monotonic() - t0):.0f} ms (engine {ready.get('engine')})")
            ready_any = True
        except InvalidStatus as e:
            code = getattr(getattr(e, "response", None), "status_code", "?")
            hint = "  <- the API key is missing or wrong: python -m sqf --set-key" if code in (401, 403) else ""
            print(f"  {ep.name:8} {ep.url}  refused: HTTP {code}{hint}")
        except Exception as e:  # noqa: BLE001
            print(f"  {ep.name:8} {ep.url}  unreachable: {type(e).__name__}")
    mic_ok = False
    print("microphone:")
    try:
        mics = list_inputs()
        print(f"  {len(mics)} input device(s): " + "; ".join(f"{i}: {n}" for i, n, _ in mics[:6]) if mics else "  none found")
        audio = AudioLog(5)
        mic = Mic(audio, cfg["input_device"])
        mic.start()
        time.sleep(0.6)
        mic.stop()
        pcm = audio.read(audio.base, audio.total)
        samples = array("h", pcm[: len(pcm) - (len(pcm) & 1)])
        rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))
        print(f"  opened OK, {len(samples) / SR:.1f}s captured, level {rms:.0f} (speech is usually 500-5000)")
        mic_ok = len(samples) > 0
    except MicError as e:
        print(f"  {e}")
    except Exception as e:  # noqa: BLE001
        print(f"  {type(e).__name__}: {e}")
    print("typing: " + ("Unicode SendInput" if osio.IS_WIN else "Quartz key events"))
    for line in osio.permission_report():
        print("  " + line)
    print("RESULT:", "ready to dictate" if (ready_any and mic_ok) else "not ready (see the lines above)")
    return 0 if (ready_any and mic_ok) else 1


def cmd_set_server(cfg, url: str, key: str) -> int:
    try:
        entry = cfgmod.add_endpoint(cfg, url)
    except ValueError as e:
        print(f"Not a server URL ({e}): {url}")
        print("Example: python -m sqf --set-server ws://192.168.1.50:17892/stream")
        return 2
    if entry is None:
        print(f"{url.strip()} is already in the endpoint list; nothing changed.")
        return 0
    print(f"Added endpoint '{entry['name']}' {entry['url']} (tried after any already listed).")
    print(f"Saved to {cfgmod.save(cfg)}")
    if entry["url"].startswith("wss://"):
        print("wss:// servers need the API key: " + ("one is set." if key else "run  python -m sqf --set-key"))
    print("Check it with: python -m sqf --selftest")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sqf", description="SQF (SmallQuietFlow): ultra-light dictation on the STOCR /stream API.")
    ap.add_argument("--version", action="version", version=f"SQF {__version__}")
    ap.add_argument("--debug", action="store_true", help="log to the console")
    ap.add_argument("--mode", choices=cfgmod.MODES, help="stream (live words) or chunk (a phrase at a time) for this run")
    ap.add_argument("--url", help="use only this ws:// or wss:// .../stream URL")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--file", metavar="WAV", help="transcribe a 16 kHz mono 16-bit WAV and print the typed text")
    ap.add_argument("--speed", type=float, default=4.0, help="with --file: feed audio this many x real time (default 4)")
    ap.add_argument("--set-server", metavar="URL",
                    help="add a STOCR server and save it: ws://HOST:17892/stream (LAN, no key) or wss://HOST/stream (needs a key)")
    ap.add_argument("--set-key", action="store_true", help="store the API key for wss:// endpoints")
    ap.add_argument("--list-mics", action="store_true")
    ap.add_argument("--autostart", choices=["on", "off"])
    args = ap.parse_args(argv)
    setup_logging(args.debug)
    cfg = cfgmod.load()
    if args.mode:
        cfg["mode"] = args.mode
    key = cfgmod.resolve_key(cfg)
    if args.url and cfgmod.check_server_url(args.url):
        ap.error(f"--url: {cfgmod.check_server_url(args.url)}")
    endpoints = cfgmod.EndpointList.single(args.url) if args.url else cfgmod.EndpointList(cfg["endpoints"])

    if args.set_server is not None:
        return cmd_set_server(cfg, args.set_server, key)
    if args.set_key:
        new = getpass.getpass("Paste the API key (nothing is shown): ").strip()
        if not new:
            print("No key entered; nothing changed.")
            return 1
        cfg["key"] = new
        print(f"Saved to {cfgmod.save(cfg)}")
        return 0
    if args.list_mics:
        try:
            for i, n, api in list_inputs():
                print(f"{i:3}  {n}  [{api}]")
        except Exception as e:  # noqa: BLE001
            print(f"cannot list devices: {e}")
            return 1
        return 0
    if args.autostart:
        from .app import autostart_command
        ok = osio.set_autostart(autostart_command() if args.autostart == "on" else None)
        print(f"autostart {args.autostart}: {'done' if ok else 'failed'}")
        return 0 if ok else 1
    if args.selftest:
        return cmd_selftest(cfg, endpoints, key)
    if args.file:
        return cmd_file(args, cfg, endpoints, key)
    from .app import App
    return App(cfg, endpoints, key).run()


if __name__ == "__main__":
    sys.exit(main())
