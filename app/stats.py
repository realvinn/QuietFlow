"""Usage stats: turn the dictation history into a one-page dashboard.

Pure functions (compute + render_html) so they're unit-tested off-Windows; the
app writes the HTML to data/usage.html and opens it in the browser.
"""
from collections import Counter, OrderedDict
from datetime import datetime, timedelta
from html import escape

from .store import summarize_timings


def _words(s: str) -> int:
    return len((s or "").split())


def _fmt_hms(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def compute(entries: list[dict], typing_wpm: int = 40) -> dict:
    """Aggregate metrics from history entries (any order)."""
    dictations = [e for e in entries if (e.get("text") or "").strip()]
    total = len(dictations)
    total_words = sum(_words(e.get("text", "")) for e in dictations)
    total_time = sum(float((e.get("timings") or {}).get("total", 0) or 0) for e in dictations)
    typing_time = (total_words / max(1, typing_wpm)) * 60.0
    time_saved = max(0.0, typing_time - total_time)

    kinds = Counter((e.get("timings") or {}).get("kind", "dictate") or "dictate"
                    for e in dictations)

    # last 14 days, oldest->newest
    by_day = OrderedDict()
    today = datetime.now().date()
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        by_day[d.isoformat()] = {"count": 0, "words": 0}
    for e in dictations:
        ts = (e.get("ts") or "")[:10]
        if ts in by_day:
            by_day[ts]["count"] += 1
            by_day[ts]["words"] += _words(e.get("text", ""))

    return {
        "total": total,
        "total_words": total_words,
        "total_time_s": total_time,
        "time_saved_s": time_saved,
        "avg_words": (total_words / total) if total else 0,
        "kinds": dict(kinds),
        "by_day": by_day,
        "timings": summarize_timings(dictations),
        "first_ts": min((e.get("ts", "") for e in dictations), default=""),
        "last_ts": max((e.get("ts", "") for e in dictations), default=""),
    }


def _card(label: str, value: str, sub: str = "") -> str:
    sub_html = f'<div class="sub">{escape(sub)}</div>' if sub else ""
    return (f'<div class="card"><div class="val">{escape(value)}</div>'
            f'<div class="lbl">{escape(label)}</div>{sub_html}</div>')


def render_html(stats: dict) -> str:
    s = stats
    cards = "".join([
        _card("dictations", f"{s['total']:,}"),
        _card("words dictated", f"{s['total_words']:,}", f"~{s['avg_words']:.0f} per dictation"),
        _card("time saved", _fmt_hms(s["time_saved_s"]), "vs typing at 40 wpm"),
        _card("time dictating", _fmt_hms(s["total_time_s"]), "actual app time"),
    ])

    peak = max((d["words"] for d in s["by_day"].values()), default=0) or 1
    bars = ""
    for day, d in s["by_day"].items():
        h = int(round((d["words"] / peak) * 120))
        lbl = day[5:]  # MM-DD
        bars += (f'<div class="bar"><div class="fill" style="height:{h}px" '
                 f'title="{escape(day)}: {d["words"]} words"></div>'
                 f'<div class="bl">{escape(lbl)}</div></div>')

    kinds = s.get("kinds", {})
    kind_rows = "".join(
        f'<tr><td>{escape(str(k))}</td><td>{v:,}</td></tr>'
        for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])) or '<tr><td colspan="2">—</td></tr>'

    tinfo = s.get("timings")
    if tinfo:
        avg = tinfo["avg"]
        stage = (f"Avg end-to-end <b>{avg['total']:.2f}s</b> — "
                 f"transcription {avg['stt']:.2f}s · formatting {avg['llm']:.2f}s · "
                 f"insert {avg['insert']:.2f}s")
    else:
        stage = "No timed dictations yet."

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>QuietFlow — Usage</title><style>
:root{{color-scheme:dark}}
body{{font-family:'Segoe UI',system-ui,sans-serif;background:#1c1c1e;color:#f2f2f7;margin:0;padding:32px}}
h1{{font-size:22px;margin:0 0 4px}} .muted{{color:#8e8e93;font-size:13px;margin-bottom:24px}}
.cards{{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:28px}}
.card{{background:#2c2c2e;border-radius:14px;padding:18px 22px;min-width:150px;flex:1}}
.val{{font-size:30px;font-weight:700}} .lbl{{color:#aeaeb2;font-size:13px;margin-top:4px}}
.sub{{color:#8e8e93;font-size:11px;margin-top:2px}}
.panel{{background:#2c2c2e;border-radius:14px;padding:20px;margin-bottom:20px}}
.panel h2{{font-size:14px;color:#aeaeb2;margin:0 0 14px;font-weight:600}}
.chart{{display:flex;align-items:flex-end;gap:8px;height:150px}}
.bar{{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%}}
.fill{{width:60%;background:linear-gradient(#0a84ff,#30d158);border-radius:5px 5px 0 0;min-height:2px}}
.bl{{font-size:10px;color:#8e8e93;margin-top:6px}}
table{{width:100%;border-collapse:collapse;font-size:14px}} td{{padding:6px 4px;border-bottom:1px solid #3a3a3c}}
td:last-child{{text-align:right;color:#aeaeb2}}
</style></head><body>
<h1>QuietFlow usage</h1>
<div class="muted">{escape((s['first_ts'] or '')[:10])} – {escape((s['last_ts'] or '')[:10])}</div>
<div class="cards">{cards}</div>
<div class="panel"><h2>Words per day (last 14 days)</h2><div class="chart">{bars}</div></div>
<div class="panel"><h2>Where the time goes</h2><div style="font-size:14px;color:#d1d1d6">{stage}</div></div>
<div class="panel"><h2>By mode</h2><table>{kind_rows}</table></div>
</body></html>"""
