"""Usage log: one table row per run - who, from which IP, which video, from when to when.

A CSV file (opens in Excel; UTF-8 with a BOM so Korean titles show) and an HTML table at
/api/usage/log. Nobody signs in, so "who" is a random id the visitor's browser keeps, plus the
browser it says it is; the IP is the visitor's real address (Cloudflare's cf-connecting-ip).
"""
from __future__ import annotations

import csv
import html
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9), "KST")  # fixed offset: zoneinfo needs the tzdata package on Windows
COLUMNS = ["start", "end", "minutes", "visitor", "ip", "kind", "title", "source", "subtitles", "dubbing",
           "voice", "end_reason", "user_agent"]
_lock = threading.Lock()


def now() -> datetime:
    return datetime.now(KST)


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def client_ip(headers, client) -> str:
    """The visitor's address: through the tunnel Cloudflare names it; on the home network it is the peer."""
    return headers.get("cf-connecting-ip") or (client.host if client else "")


def visitor_id(value) -> str:
    """The browser's random id from the start message, cleaned (it is the visitor's own text)."""
    return re.sub(r"[^A-Za-z0-9-]", "", str(value or ""))[:40]


def row(*, start: datetime, end: datetime, visitor: str, ip: str, kind: str, title: str, source: str,
        subtitles: list[str], dubbing: str | None, voice: str, end_reason: str, user_agent: str) -> dict:
    return {
        "start": stamp(start), "end": stamp(end), "minutes": f"{(end - start).total_seconds() / 60:.1f}",
        "visitor": visitor, "ip": ip, "kind": kind, "title": title, "source": source,
        "subtitles": " ".join(subtitles), "dubbing": dubbing or "", "voice": voice,
        "end_reason": end_reason, "user_agent": user_agent[:200],
    }


def append(path: Path, entry: dict) -> None:
    """Adds one row (thread-safe; call it off the event loop). Never raises: logging must not break a run."""
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            new = not path.exists() or path.stat().st_size == 0
            with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
                if new:
                    writer.writeheader()
                writer.writerow(entry)
    except OSError:
        import logging

        logging.getLogger(__name__).exception("could not write the usage log %s", path)


def read(path: Path, limit: int = 500) -> list[dict]:
    """The latest rows, newest first."""
    if not path.exists():
        return []
    with _lock, path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return rows[::-1][:limit]


def table_html(rows: list[dict], key: str = "") -> str:
    head = "".join(f"<th>{html.escape(c)}</th>" for c in COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(r.get(c) or '')}</td>" for c in COLUMNS) + "</tr>"
                   for r in rows)
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Usage log</title>
<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer">
<style>
body{{font:14px/1.45 system-ui,"Malgun Gothic",sans-serif;margin:16px;color:#111;background:#fff}}
h1{{font-size:18px}} table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #dde1e6;padding:4px 8px;text-align:left;vertical-align:top}}
th{{background:#f3f5fa;position:sticky;top:0}} tr:nth-child(even) td{{background:#fafbfd}}
td:nth-child(7),td:nth-child(8),td:nth-child(13){{max-width:320px;overflow-wrap:anywhere}}
</style></head><body>
<h1>Live Translator usage ({len(rows)} rows, newest first, KST)</h1>
<p><a href="?format=csv{'&amp;key=' + html.escape(key) if key else ''}">CSV (Excel)</a></p>
<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>
</body></html>"""
