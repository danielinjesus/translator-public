"""FastAPI entry point: static UI, source analysis, and the live WebSocket."""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import math
import os
from contextlib import asynccontextmanager

from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .agents import FoundryAgents, describe_image
from .config import AUTO_LOCALE, AUTO_VOICE, LANGUAGES, ROOT, SOURCE_LOCALES, VOICES, settings
from . import admin, server_metrics, usage
from .dubbing import build_dubbing_chain
from .models import AnalyzeRequest, DescribeRequest, SourceInfo, StartConfig
from .session import Session
from .sources import SourceError, list_media, probe, resolve_media

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("translator")



def _setup_tracing() -> None:
    """Optional: send Agent Framework + HTTP traces to Application Insights (Foundry tracing)."""
    if not settings.appinsights_connection_string:
        return
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
    except ImportError:
        log.warning("APPLICATIONINSIGHTS_CONNECTION_STRING set but azure-monitor-opentelemetry is not installed")
        return
    configure_azure_monitor(connection_string=settings.appinsights_connection_string)
    log.info("tracing: Application Insights enabled")


@asynccontextmanager
async def lifespan(app: FastAPI):
    speech = ("MOCK (fake subtitles/dubbing; set SPEECH_ENDPOINT to use Azure)" if settings.mock
              else f"Azure Speech ({settings.speech_endpoint or settings.speech_region}, "
                   f"{'Entra ID' if settings.speech_uses_entra else 'key'})")
    agents = (f"Microsoft Agent Framework agents (editor {settings.editor_model}, briefing {settings.foundry_model})"
              if settings.agents_enabled else "AI editor off")
    _setup_tracing()
    app.state.agents = FoundryAgents() if settings.agents_enabled else None
    app.state.dubbing = build_dubbing_chain()
    # Sign in to Foundry in the background so the first viewer doesn't pay for it.
    warm_up = asyncio.create_task(app.state.agents.warm_up()) if app.state.agents else None
    log.info("speech: %s | %s | dubbing: %s | media dir: %s | max sessions: %d",
             speech, agents, " > ".join(app.state.dubbing.names), settings.media_dir, settings.max_sessions)
    try:
        yield
    finally:
        if warm_up:
            warm_up.cancel()
        await app.state.dubbing.aclose()
        if app.state.agents:
            await app.state.agents.close()


def _code_version() -> str:
    """The commit this process runs. scripts/auto_update.py restarts the server when the checkout moved on
    without it (e.g. a commit made on the server PC itself). Empty if git cannot tell: then nothing restarts."""
    import subprocess
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


class _NoHealthChecks(logging.Filter):
    """/healthz is asked every minute or so (the public page, auto_update, the hourly record): keep it out of
    server.log so the log shows visitors."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args if isinstance(record.args, tuple) else ()
        return not (len(args) >= 3 and str(args[2]).split("?")[0] == "/healthz")


logging.getLogger("uvicorn.access").addFilter(_NoHealthChecks())
CODE_VERSION = _code_version()
app = FastAPI(title="Live Translator", version="0.1.0", lifespan=lifespan)
STATIC_DIR = ROOT / "static"
settings.media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
if settings.cors_origins:  # the public page lives on another site and calls this server from there
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
                       allow_methods=["GET", "POST"], allow_headers=["content-type"])

_active_sessions = 0


def _tunneled(headers) -> bool:
    """True when the request came from the internet through the Cloudflare Tunnel (Cloudflare adds this header)."""
    return "cf-connecting-ip" in headers


def _remote(headers) -> bool:
    """True when the page calling us was served by another site (e.g. the public page), or came via the tunnel.

    Through the tunnel the Host is the public address, so a client that sends no Origin (or its own) would
    otherwise pass as the server's own page and see the local files."""
    origin = headers.get("origin")
    return _tunneled(headers) or (bool(origin) and urlsplit(origin).netloc != headers.get("host"))


def _origin_allowed(headers) -> bool:
    origin = headers.get("origin")
    return not _remote(headers) or (bool(origin) and origin.rstrip("/") in settings.cors_origins)


REMOTE_FILE_ERROR = "Local files can only be used on the server's own page."
# scripts/budget_guard.py leaves this file when the billing month nears the Azure credit; it goes next month
BUDGET_STOP = ROOT / ".budget_stop"
BUDGET_ERROR = "This month's translation budget is used up. The service is paused until next month."


@app.get("/", include_in_schema=False, response_model=None)
async def index(request: Request) -> FileResponse | HTMLResponse | RedirectResponse:
    if _tunneled(request.headers):   # from the internet: the admin sign-in, never the local app
        if _signed_in(request):
            return RedirectResponse("/api/admin", status_code=303)
        return HTMLResponse(admin.login_page(), headers=PRIVATE)
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/media/{name}", include_in_schema=False)
async def media(name: str, request: Request) -> FileResponse:
    """Local demo videos only: allow-listed extensions, no sub-paths, nothing outside MEDIA_DIR."""
    if _tunneled(request.headers):   # the server's own files never leave the home network
        raise HTTPException(status_code=404, detail="not found")
    try:
        return FileResponse(resolve_media(name))
    except SourceError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc


def _tunnel_version() -> str:
    """The cloudflared version that last started in tunnel.log (empty when no tunnel log exists)."""
    import re
    try:
        text = (ROOT / "tunnel.log").read_text(encoding="utf-8", errors="replace")[-65536:]
    except OSError:
        return ""
    matches = re.findall(r"INF Version (\S+)", text)
    return matches[-1] if matches else ""


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True, "mock": settings.mock, "ai_editor": settings.agents_enabled,
            "dubbing": app.state.dubbing.names, "active_sessions": _active_sessions,
            "budget_paused": BUDGET_STOP.exists(), "version": CODE_VERSION,
            "cloudflared": _tunnel_version(),
            "update_blocked": (admin.update_blocked(ROOT) or {}).get("since", "")}   # file names: admin page only


@app.get("/api/usage")
async def usage_now() -> dict:
    """How many runs are going now, out of MAX_SESSIONS (shown at the top of the page)."""
    return {"active": _active_sessions, "max": settings.max_sessions}


@app.get("/api/usage/log", include_in_schema=False, response_model=None)
async def usage_log(request: Request, key: str = "", format: str = "html") -> HTMLResponse | FileResponse | JSONResponse:
    """The usage log as a table, ?format=csv (Excel) or ?format=json (another admin page, server to server).
    From outside this PC: ?key=USAGE_LOG_KEY."""
    _require_key(request, key)
    if format == "csv":
        if not settings.usage_log.exists():
            raise HTTPException(status_code=404, detail="no usage yet")
        return FileResponse(settings.usage_log, media_type="text/csv", filename="usage.csv")
    rows = await asyncio.to_thread(usage.read, settings.usage_log)
    if format == "json":
        return JSONResponse({"columns": usage.COLUMNS, "rows": rows})
    return HTMLResponse(usage.table_html(rows, key), headers=PRIVATE)


def _key_ok(key: str) -> bool:
    return bool(settings.usage_log_key) and hmac.compare_digest(key.encode(), settings.usage_log_key.encode())


def _signed_in(request: Request) -> bool:
    token = request.cookies.get(admin.COOKIE, "")
    return bool(settings.usage_log_key) and hmac.compare_digest(token.encode(),
                                                                admin.token(settings.usage_log_key).encode())


def _require_key(request: Request, key: str) -> None:
    """The admin pages open as is on this PC; from outside (the tunnel) after signing in at / (a cookie) or with
    ?key=USAGE_LOG_KEY."""
    if _remote(request.headers) and not (_key_ok(key) or _signed_in(request)):
        raise HTTPException(status_code=404, detail="not found")


_failed_logins: dict[str, list[float]] = {}   # ip -> times of wrong keys (in memory: a restart forgets)


@app.post("/api/login", include_in_schema=False, response_model=None)
async def login(request: Request) -> HTMLResponse | RedirectResponse:
    """The sign-in form at /: a right key leaves a cookie (30 days) and opens the admin page."""
    import time
    from urllib.parse import parse_qs
    ip = usage.client_ip(request.headers, request.client)
    now = time.monotonic()
    recent = [t for t in _failed_logins.get(ip, []) if now - t < admin.LOCK_SECONDS]
    if len(recent) >= admin.MAX_TRIES:
        return HTMLResponse(admin.login_page("잘못된 키를 여러 번 넣었어요. 10분 뒤에 다시 해 주세요."),
                            status_code=429, headers=PRIVATE)
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    key = (form.get("key") or [""])[0].strip()
    if not _key_ok(key):
        _failed_logins[ip] = [*recent, now]
        log.warning("admin sign-in: wrong key from %s", ip)
        await asyncio.sleep(1)   # slows down guessing
        return HTMLResponse(admin.login_page("키가 맞지 않아요."), status_code=401, headers=PRIVATE)
    _failed_logins.pop(ip, None)
    response = RedirectResponse("/api/admin", status_code=303)
    response.set_cookie(admin.COOKIE, admin.token(key), max_age=admin.COOKIE_DAYS * 86400, httponly=True,
                        samesite="lax", secure=_tunneled(request.headers), path="/")
    return response


@app.get("/api/logout", include_in_schema=False)
async def logout() -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(admin.COOKIE, path="/")
    return response


PRIVATE = {"X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


@app.get("/api/admin", include_in_schema=False, response_model=None)
async def admin_page(request: Request, key: str = "", format: str = "html") -> HTMLResponse | JSONResponse:
    """The admin landing page: state at a glance, links to every admin page. ?format=json for its data."""
    _require_key(request, key)
    if format != "json":
        return HTMLResponse(admin.PAGE, headers=PRIVATE)
    runs = await asyncio.to_thread(usage.read, settings.usage_log, 8)
    rows = await asyncio.to_thread(server_metrics.read_rows, METRICS_CSV, 1)
    evs = await asyncio.to_thread(server_metrics.events, ROOT, [ROOT / "update.old.log", ROOT / "update.log"])
    return JSONResponse({"health": await healthz(), "max_sessions": settings.max_sessions,
                         "budget": admin.budget(ROOT), "update_blocked": admin.update_blocked(ROOT),
                         "last_hour": rows[-1] if rows else None,
                         "events": evs[::-1][:8], "runs": runs}, headers=PRIVATE)


METRICS_CSV = ROOT / "logs" / "metrics.csv"   # scripts/metrics.py writes a row per hour


@app.get("/api/metrics", include_in_schema=False, response_model=None)
async def metrics(request: Request, key: str = "", format: str = "html") -> HTMLResponse | FileResponse | JSONResponse:
    """The server PC's hourly record as a graph with updates marked, ?format=csv or ?format=json."""
    _require_key(request, key)
    if format == "csv":
        if not METRICS_CSV.exists():
            raise HTTPException(status_code=404, detail="no record yet")
        return FileResponse(METRICS_CSV, media_type="text/csv", filename="metrics.csv")
    if format == "json":
        runs = await asyncio.to_thread(usage.read, settings.usage_log, 100_000)
        limit = float(os.environ.get("BUDGET_STOP_KRW") or 0)
        return JSONResponse(await asyncio.to_thread(server_metrics.data, ROOT, METRICS_CSV, runs, limit),
                            headers=PRIVATE)
    return HTMLResponse(server_metrics.PAGE, headers=PRIVATE)


@app.get("/api/config")
async def config(request: Request) -> dict:
    remote = _remote(request.headers)
    return {
        "languages": [{"code": l.code, "label": l.label} for l in LANGUAGES.values()],
        "source_locales": [{"locale": loc, "label": LANGUAGES[code].label} for loc, code in SOURCE_LOCALES.items()],
        "max_subtitles": settings.max_subtitles,
        "max_minutes": settings.max_session_minutes,
        "voices": [AUTO_VOICE, *VOICES],
        "ready_margin": settings.ready_margin_seconds,
        "ready_wait": settings.ready_wait_seconds,
        "mock": settings.mock,
        "ai_editor": settings.agents_enabled,
        "model": settings.editor_model if settings.agents_enabled else None,  # the "AI editor · {model}" badge
        "dubbing": app.state.dubbing.names,
        "media": [] if remote else list_media(),  # the server's own files stay private to its own page
    }


@app.post("/api/analyze", response_model=SourceInfo)
async def analyze(req: AnalyzeRequest, request: Request) -> SourceInfo:
    if req.source.startswith("file:") and _remote(request.headers):
        raise HTTPException(status_code=400, detail=REMOTE_FILE_ERROR)
    try:
        return await asyncio.to_thread(probe, req.source)
    except SourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


_describe_slots = asyncio.Semaphore(2)   # photo descriptions in flight at once (cost guard)


@app.post("/api/describe")
async def describe(req: DescribeRequest, request: Request) -> dict:
    """Phone mode: a photo in, a short description out, as text and as speech."""
    if not _origin_allowed(request.headers):
        raise HTTPException(status_code=403, detail="not allowed from this site")
    image = req.image_bytes()
    lang = LANGUAGES[req.lang]
    if _describe_slots.locked():
        raise HTTPException(status_code=429, detail="Busy: try again in a moment.")
    async with _describe_slots:
        try:
            if app.state.agents is None:   # mock mode / AI off
                text = f"A photo ({len(image) // 1024} KB). Describing needs the Microsoft Agent Framework agents."
            else:
                text = await asyncio.wait_for(describe_image(app.state.agents, image, req.media_type, lang.label), 30)
            spoken = await app.state.dubbing.synthesize(text, req.lang, None)
        except Exception as exc:  # noqa: BLE001
            log.warning("describe failed: %s", exc)
            raise HTTPException(status_code=502, detail=f"Could not describe the photo: {exc}") from exc
    return {"text": text, "lang": req.lang, "mime": spoken.mime, "voice": spoken.voice,
            "audio_b64": base64.b64encode(spoken.audio).decode()}


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    global _active_sessions
    # Browsers don't apply CORS to WebSockets, so the origin check is ours: only our own page and
    # the sites in CORS_ORIGINS may start runs (each run spends Azure credit).
    if not _origin_allowed(ws.headers):
        await ws.close(code=1008)
        return
    remote = _remote(ws.headers)
    ip, user_agent = usage.client_ip(ws.headers, ws.client), ws.headers.get("user-agent", "")
    await ws.accept()
    send_lock = asyncio.Lock()

    async def send(msg: dict) -> None:
        async with send_lock:
            await ws.send_json(msg)

    session: Session | None = None
    task: asyncio.Task | None = None

    def log_run(start, cfg: StartConfig, visitor: str, end_reason: str, info=None) -> dict:
        return usage.row(start=start, end=usage.now(), visitor=visitor, ip=ip, kind=info.kind if info else "",
                         title=info.title if info else "", source=cfg.source, subtitles=cfg.subtitles,
                         dubbing=cfg.dubbing, voice=cfg.voice, end_reason=end_reason, user_agent=user_agent)

    async def run_session(s: Session, visitor: str) -> None:
        global _active_sessions
        start = usage.now()
        try:
            await s.run()
        finally:
            _active_sessions -= 1
            # who, from where, which video, from when to when (logs/usage.csv, /api/usage/log)
            await asyncio.to_thread(usage.append, settings.usage_log, log_run(start, s.cfg, visitor, s.end_reason, s.info))

    try:
        while True:
            raw = await ws.receive()
            if raw["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(raw.get("code", 1000))
            if raw.get("bytes") is not None:  # tab / screen capture audio for the current run
                if session:
                    session.feed_audio(raw["bytes"])
                continue
            try:
                msg = json.loads(raw.get("text") or "")
                kind = msg.get("type")
            except (ValueError, AttributeError):
                await send({"type": "error", "message": "messages must be JSON objects"})
                continue
            if kind == "stop":
                if session:
                    session.stop()
                continue
            if kind == "subtitles":  # languages changed while running
                if session:
                    try:
                        await session.set_subtitles(msg.get("subtitles") or [])
                    except ValidationError as exc:
                        await send({"type": "warning", "message": _validation_message(exc)})
                continue
            if kind == "dubbing":  # dubbing language changed (or turned off) while running
                if session:
                    try:
                        await session.set_dubbing(msg.get("dubbing") or None)
                    except ValidationError as exc:
                        await send({"type": "warning", "message": _validation_message(exc)})
                continue
            if kind == "voice":  # dubbing voice changed while running
                if session:
                    try:
                        await session.set_voice(str(msg.get("voice") or AUTO_VOICE))
                    except ValidationError as exc:
                        await send({"type": "warning", "message": _validation_message(exc)})
                continue
            if kind == "clock":  # where the viewer's video is, in source seconds
                t = msg.get("t")
                if session and isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t):
                    session.set_clock(t)
                continue
            if kind != "start":
                await send({"type": "error", "message": f"unknown message type: {kind}"})
                continue

            # Every message of a run carries the client's run id, so a late message from an
            # earlier run (e.g. its "ended") can never reset the UI of the current one.
            run_id = msg.get("run")
            visitor = usage.visitor_id((msg.get("config") or {}).get("visitor") if isinstance(msg.get("config"), dict) else "")

            async def run_send(m: dict, _run=run_id) -> None:
                await send(m if _run is None else {**m, "run": _run})

            async def reject(message: str, **extra) -> None:
                await run_send({"type": "error", "message": message, **extra})
                await run_send({"type": "status", "state": "ended"})

            if task and not task.done():  # Stop -> Start in quick succession: finish the old run first
                session.stop()
                try:
                    await asyncio.wait_for(asyncio.shield(task), 10)
                except TimeoutError:
                    await reject("The previous run is still stopping. Try again in a moment.")
                    continue
            try:
                cfg = StartConfig.model_validate(msg.get("config") or {})
            except ValidationError as exc:
                await reject(_validation_message(exc))
                continue
            if remote and cfg.source.startswith("file:"):
                await reject(REMOTE_FILE_ERROR)
                continue
            if BUDGET_STOP.exists():
                await asyncio.to_thread(usage.append, settings.usage_log, log_run(usage.now(), cfg, visitor, "budget"))
                await reject(BUDGET_ERROR)
                continue
            if _active_sessions >= settings.max_sessions:
                # busy: the page shows a popup (the maximum number of people at once is full)
                await asyncio.to_thread(usage.append, settings.usage_log, log_run(usage.now(), cfg, visitor, "busy"))
                await reject("Server is busy (max sessions reached). Try again soon.",
                             busy=True, max=settings.max_sessions)
                continue
            _active_sessions += 1  # reserve the slot before the slow probe
            try:
                await run_send({"type": "status", "state": "analyzing"})
                info = await asyncio.to_thread(probe, cfg.source)  # never trust a client-side probe
                if cfg.source_locale == AUTO_LOCALE and info.language:  # metadata beats guessing
                    cfg = cfg.model_copy(update={"source_locale": LANGUAGES[info.language].locale})
                await run_send({"type": "source", "info": info.model_dump(), "source_locale": cfg.source_locale})
                session = Session(cfg, info, run_send, agents=ws.app.state.agents, dubbing=ws.app.state.dubbing)
            except Exception as exc:  # noqa: BLE001
                _active_sessions -= 1
                await reject(str(exc))
                continue
            task = asyncio.create_task(run_session(session, visitor))
    except WebSocketDisconnect:
        pass
    finally:
        if session:
            session.stop("left")  # the page was closed or lost its connection
        if task:
            await asyncio.gather(task, return_exceptions=True)
