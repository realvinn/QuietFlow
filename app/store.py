"""History (jsonl) + custom dictionary persistence."""
import json
import os
import threading
from datetime import datetime
from pathlib import Path

# History is capped so the file can't grow without bound (v1 read the WHOLE file
# on every History/Stats open). When it exceeds the cap we move the oldest lines
# to an archive file (never deleted) and keep the newest `cap` in the live file.
DEFAULT_MAX_HISTORY = 5000


class Store:
    def __init__(self, data_dir: Path, max_history: int = DEFAULT_MAX_HISTORY,
                 max_pending: int = 50):
        self.data_dir = data_dir
        self.history_path = data_dir / "history.jsonl"
        self.archive_path = data_dir / "history.archive.jsonl"
        self.pending_dir = data_dir / "pending"
        self.dict_path = data_dir / "dictionary.txt"
        self.corr_path = data_dir / "corrections.json"
        self.snip_path = data_dir / "snippets.json"
        self.max_history = int(max_history) if max_history else 0
        self.max_pending = int(max_pending) if max_pending else 0
        self._lock = threading.Lock()
        self._terms_cache: list[str] | None = None
        self._corr_cache: dict | None = None
        self._snip_cache: dict | None = None
        self._appends_since_check = 0

    # ---- history ----
    def add_history(self, raw: str, text: str, timings: dict | None = None) -> None:
        entry = {"ts": datetime.now().isoformat(timespec="seconds"),
                 "raw": raw, "text": text}
        if timings:
            entry["timings"] = timings
        with self._lock:
            with open(self.history_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            # Amortize the rotation check so we don't count lines on every append.
            self._appends_since_check += 1
            if self.max_history and self._appends_since_check >= 64:
                self._appends_since_check = 0
                self._maybe_rotate_locked()

    def _maybe_rotate_locked(self) -> bool:
        """If history exceeds the cap, move the oldest lines to the archive.
        Caller holds self._lock. Returns True if rotation happened."""
        if not self.max_history or not self.history_path.exists():
            return False
        lines = self.history_path.read_text(encoding="utf-8").splitlines()
        if len(lines) <= self.max_history:
            return False
        overflow = lines[:len(lines) - self.max_history]
        keep = lines[len(lines) - self.max_history:]
        try:
            with open(self.archive_path, "a", encoding="utf-8") as f:
                f.write("\n".join(overflow) + "\n")
        except Exception as e:  # never block dictation on an archive write
            print(f"[store] could not write history archive ({e}); keeping full file")
            return False
        self._rewrite_lines(keep)
        return True

    def save_pending_audio(self, wav_bytes: bytes, error: str = "") -> Path | None:
        """Persist a clip whose transcription failed, so nothing the user said is lost.
        Returns the saved path (or None). Never raises."""
        if not wav_bytes:
            return None
        try:
            self.pending_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            wav_path = self.pending_dir / f"{stamp}.wav"
            wav_path.write_bytes(wav_bytes)
            if error:
                (self.pending_dir / f"{stamp}.txt").write_text(error, encoding="utf-8")
            self._prune_pending()  # bound disk during a sustained STT outage
            return wav_path
        except Exception as e:  # defensive: saving a clip must never crash the app
            print(f"[store] could not save pending audio ({e})")
            return None

    def _remove_clip(self, wav_path) -> None:
        wav_path = Path(wav_path)
        for p in (wav_path, wav_path.with_suffix(".txt")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            except Exception as e:
                print(f"[store] could not remove {p.name} ({e})")

    def _prune_pending(self) -> None:
        """Keep only the newest `max_pending` clips. Filenames are timestamps, so
        lexical order is chronological."""
        if not self.max_pending:
            return
        try:
            wavs = sorted(self.pending_dir.glob("*.wav"))
            for old in wavs[:-self.max_pending]:
                self._remove_clip(old)
        except Exception as e:
            print(f"[store] could not prune pending ({e})")

    def pending_count(self) -> int:
        try:
            return len(list(self.pending_dir.glob("*.wav")))
        except Exception:
            return 0

    def pending_clips(self) -> list[dict]:
        """Newest first: {'wav': Path, 'error': str, 'name': str} for each saved clip."""
        out = []
        try:
            for wav in sorted(self.pending_dir.glob("*.wav"), reverse=True):
                err = ""
                txt = wav.with_suffix(".txt")
                if txt.exists():
                    try:
                        err = txt.read_text(encoding="utf-8")
                    except Exception:
                        pass
                out.append({"wav": wav, "error": err, "name": wav.stem})
        except Exception:
            pass
        return out

    def remove_pending(self, wav_path) -> None:
        self._remove_clip(wav_path)

    def clear_pending(self) -> int:
        n = 0
        try:
            for wav in list(self.pending_dir.glob("*.wav")):
                self._remove_clip(wav)
                n += 1
        except Exception:
            pass
        return n

    def recent(self, n: int = 200) -> list[dict]:
        """Newest first. Each entry carries '_line' = its line index on disk,
        which edit_history/delete_history address."""
        if not self.history_path.exists():
            return []
        with self._lock:
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
        start = max(0, len(lines) - n)
        out = []
        for i in range(start, len(lines)):
            try:
                e = json.loads(lines[i])
            except json.JSONDecodeError:
                continue
            e["_line"] = i
            out.append(e)
        out.reverse()  # newest first
        return out

    def _rewrite_lines(self, lines: list[str]) -> None:
        tmp = self.history_path.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(tmp, self.history_path)

    def edit_history(self, line_no: int, new_text: str) -> bool:
        with self._lock:
            if not self.history_path.exists():
                return False
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
            if not (0 <= line_no < len(lines)):
                return False
            try:
                e = json.loads(lines[line_no])
            except json.JSONDecodeError:
                return False
            e["text"] = new_text
            e["edited"] = True
            lines[line_no] = json.dumps(e, ensure_ascii=False)
            self._rewrite_lines(lines)
            return True

    def delete_history(self, line_no: int) -> bool:
        with self._lock:
            if not self.history_path.exists():
                return False
            lines = self.history_path.read_text(encoding="utf-8").splitlines()
            if not (0 <= line_no < len(lines)):
                return False
            del lines[line_no]
            self._rewrite_lines(lines)
            return True

    # ---- dictionary ----
    def dictionary_terms(self) -> list[str]:
        if self._terms_cache is not None:
            return self._terms_cache
        if not self.dict_path.exists():
            self._terms_cache = []
            return []
        terms = [t.strip() for t in
                 self.dict_path.read_text(encoding="utf-8").splitlines() if t.strip()]
        self._terms_cache = terms
        return terms

    def save_dictionary(self, terms: list[str]) -> None:
        with self._lock:
            self.dict_path.write_text("\n".join(terms) + "\n", encoding="utf-8")
        self._terms_cache = terms

    # ---- corrections ("heard" -> "should be") ----
    def corrections(self) -> dict:
        if self._corr_cache is not None:
            return self._corr_cache
        if not self.corr_path.exists():
            self._corr_cache = {}
            return {}
        try:
            data = json.loads(self.corr_path.read_text(encoding="utf-8"))
            self._corr_cache = {str(k): str(v) for k, v in data.items()
                                if str(k).strip() and str(v).strip()}
        except Exception:
            self._corr_cache = {}
        return self._corr_cache

    def save_corrections(self, mapping: dict) -> None:
        clean = {str(k).strip(): str(v).strip() for k, v in mapping.items()
                 if str(k).strip() and str(v).strip()}
        with self._lock:
            self.corr_path.write_text(
                json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._corr_cache = clean

    # ---- snippets / macros ("trigger" -> "expansion") ----
    def snippets(self) -> dict:
        if self._snip_cache is not None:
            return self._snip_cache
        if not self.snip_path.exists():
            self._snip_cache = {}
            return {}
        try:
            data = json.loads(self.snip_path.read_text(encoding="utf-8"))
            self._snip_cache = {str(k): str(v) for k, v in data.items()
                                if str(k).strip() and str(v) != ""}
        except Exception:
            self._snip_cache = {}
        return self._snip_cache

    def save_snippets(self, mapping: dict) -> None:
        clean = {str(k).strip(): str(v) for k, v in mapping.items()
                 if str(k).strip() and str(v) != ""}
        with self._lock:
            self.snip_path.write_text(
                json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._snip_cache = clean

    def bias_terms(self) -> list[str]:
        """Dictionary terms + correction targets, deduped - fed to Whisper & the LLM."""
        terms = list(self.dictionary_terms())
        seen = {t.lower() for t in terms}
        for v in self.corrections().values():
            if v.lower() not in seen:
                terms.append(v)
                seen.add(v.lower())
        return terms


def summarize_timings(entries: list[dict]) -> dict | None:
    """Aggregate per-stage stats from history entries that carry timings.
    Returns {count, avg: {stt, llm, insert, total}, share: {...}, bottleneck}."""
    timed = [e["timings"] for e in entries if isinstance(e.get("timings"), dict)
             and e["timings"].get("total")]
    if not timed:
        return None
    stages = ("stt", "llm", "insert")
    n = len(timed)
    avg = {s: sum(float(t.get(s, 0) or 0) for t in timed) / n for s in stages}
    avg["total"] = sum(float(t["total"]) for t in timed) / n
    known = sum(avg[s] for s in stages) or 1e-9
    share = {s: avg[s] / known for s in stages}
    bottleneck = max(stages, key=lambda s: avg[s])
    return {"count": n, "avg": avg, "share": share, "bottleneck": bottleneck}
