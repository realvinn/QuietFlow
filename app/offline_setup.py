"""Interactive Offline-mode setup — run via `setup.bat offline` or `python -m app.offline_setup`.

Surveys the machine, recommends a local STT engine + Whisper size, installs the
engine into the current environment, turns Offline mode on in config.json, and
prints the one remaining step (Ollama). Everything is opt-in: press Enter to take
the recommendation, or answer 'n' at the first prompt to skip entirely.
"""
import sys


def _ask(prompt, default=""):
    try:
        return input(prompt).strip() or default
    except (EOFError, KeyboardInterrupt):
        return default


def main():
    from app import config as cfgmod
    from app import hardware
    from app import local_stt

    print("\n=== QuietFlow - Offline mode (optional) ===")
    print("Transcribe on your PC with no cloud. One-time engine download (~100-500 MB).")
    if _ask("Set up Offline mode now? [y/N] ", "n").lower() not in ("y", "yes"):
        print("Skipped - you can do this any time from the tray: 'Setup wizard...'\n")
        return 0

    try:
        rec = hardware.recommend()
    except Exception as e:
        print(f"(hardware check unavailable: {e}); defaulting to faster-whisper / base")
        rec = {"engine": "faster-whisper", "recommended_size": "base",
               "sizes": ["tiny", "base", "small"], "summary": ""}
    if rec.get("summary"):
        print("\n" + rec["summary"])

    engine = rec["engine"]
    pick = _ask(f"\nEngine - Enter for '{engine}', or type faster-whisper / onnx: ", engine).lower()
    engine = "onnx" if pick in ("onnx", "onnx-asr") else "faster-whisper"

    size = rec["recommended_size"]
    sz = _ask(f"Model size {rec['sizes']} - Enter for '{size}': ", size).lower()
    if sz in ("tiny", "base", "small", "medium"):
        size = sz

    print(f"\nInstalling {engine} ... (downloads packages, can take a minute)")
    try:
        ok, msg = local_stt.install(engine)
    except Exception as e:
        ok, msg = False, str(e)
    print("  " + str(msg))
    if not ok:
        print("  Engine not installed. Retry later from Settings -> Install engine.\n")
        return 1

    try:
        cfg = cfgmod.load_config()
        cfg["offline_mode"] = True
        cfg["local_stt_engine"] = engine
        cfg["local_stt_model"] = size
        cfg["setup_complete"] = True
        cfgmod.save_config(cfg)
        print(f"\n  Offline mode is ON  (engine: {engine}, model: {size}).")
    except Exception as e:
        print(f"  Could not update config.json ({e}); toggle Offline mode in the app instead.")

    print("\nOne last step - the local LLM that formats your text:")
    print("    1) Install Ollama:   https://ollama.com")
    print("    2) Pull the model:   ollama pull gemma3:4b")
    print("The Whisper model downloads on your first dictation, then runs offline.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
