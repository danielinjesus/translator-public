"""Knowledge prepared before a run starts: the video's own captions, the "expected script".

A recorded YouTube video usually has captions in its spoken language (uploaded or automatic).
They tell the subtitle editor what is actually said at each moment, so it can fix misheard names
and words in the speech recognition. Live streams have none; the briefing agent's web search
covers those.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)

Script = list[tuple[float, float, str]]   # (start s, end s, text), in video time


def pick_caption_url(info: dict) -> str | None:
    """URL (json3) of the captions in the video's own spoken language, uploaded ones first."""
    subs, auto = info.get("subtitles") or {}, info.get("automatic_captions") or {}
    orig = next((k[: -len("-orig")] for k in auto if k.endswith("-orig")), None)
    lang = (info.get("language") or orig or "").split("-")[0].lower()
    if not lang:
        return None
    candidates = [subs[k] for k in subs if k.split("-")[0].lower() == lang]
    candidates += [auto[k] for k in (f"{orig}-orig" if orig else "", lang) if k in auto]
    for formats in candidates:
        url = next((f.get("url") for f in formats or [] if f.get("ext") == "json3"), None)
        if url:
            return url
    return None


def parse_json3(data: dict) -> Script:
    out: Script = []
    for ev in data.get("events") or []:
        text = "".join(s.get("utf8", "") for s in ev.get("segs") or []).replace("\n", " ").strip()
        if text:
            start = ev.get("tStartMs", 0) / 1000
            out.append((start, start + ev.get("dDurationMs", 0) / 1000, text))
    return out


async def fetch_script(url: str | None, timeout: float = 8.0) -> Script:
    if not url:
        return []
    try:
        async with httpx.AsyncClient(timeout=timeout) as http:
            r = await http.get(url)
            r.raise_for_status()
            return parse_json3(r.json())
    except Exception as exc:  # noqa: BLE001 - captions are a bonus; the run goes on without them
        log.info("captions unavailable: %s", exc)
        return []


def script_text(script: Script, limit: int = 4000) -> str:
    return " ".join(t for _, _, t in script)[:limit]


def script_window(script: Script, start: float, end: float, pad: float = 4.0) -> str:
    """Caption text spoken between `start` and `end` seconds (with a little margin)."""
    return " ".join(t for a, b, t in script if b >= start - pad and a <= end + pad)
