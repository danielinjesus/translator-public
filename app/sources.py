"""Source probing (live / VOD / local file / tab capture) and the audio ingest pipeline.

Ingest = [yt-dlp ->] ffmpeg -> 16 kHz, 16-bit, mono PCM chunks.
A tab / screen capture skips both: the browser sends that PCM itself (ClientAudio).
It runs in a background thread because Popen pipes and the Speech SDK are blocking APIs.
"""
from __future__ import annotations

import contextlib
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlparse

from .knowledge import pick_caption_url
from .config import language_from_tag, settings
from .models import SourceInfo

log = logging.getLogger(__name__)

FILE_PREFIX = "file:"
CAPTURE_PREFIX = "capture:"
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".mp3", ".wav", ".m4a", ".aac", ".ogg"}
SAMPLE_RATE = 16_000
BYTES_PER_SECOND = SAMPLE_RATE * 2
CHUNK_BYTES = BYTES_PER_SECOND // 10  # 100 ms of 16-bit mono PCM

BOT_HINT = (
    "YouTube blocked the request (bot detection). Run the server on a home/office "
    "network, or set YTDLP_COOKIES_FROM_BROWSER / YTDLP_COOKIES_FILE in .env."
)
AGE_HINT = ("This video needs a signed-in YouTube account (age-restricted or members-only). "
            "Set YTDLP_COOKIES_FROM_BROWSER / YTDLP_COOKIES_FILE in .env, or try another video.")
CHANNEL_HINT = ("This is a channel page, not a video. Paste a video link, "
                "or add /live to the channel address for its live stream.")
PLAYLIST_HINT = "Playlists are not supported; paste a single video URL."


class SourceError(Exception):
    """User-facing problem with the requested source."""


# ---------------------------------------------------------------- local files
def list_media() -> list[str]:
    if not settings.media_dir.is_dir():
        return []
    return sorted(p.name for p in settings.media_dir.iterdir()
                  if p.is_file() and p.suffix.lower() in MEDIA_EXTS)


def resolve_media(name: str) -> Path:
    """Map 'file:<name>' to a file inside MEDIA_DIR, refusing path traversal."""
    path = (settings.media_dir / name).resolve()
    if path.parent != settings.media_dir or not path.is_file() or path.suffix.lower() not in MEDIA_EXTS:
        raise SourceError(f"media file not found: {name}")
    return path


# ---------------------------------------------------------------- probing
class _SilentLogger:
    """yt-dlp prints errors to stderr even when quiet; we report them ourselves."""

    def debug(self, msg: str) -> None:
        pass

    warning = info = error = debug


def host_allowed(url: str) -> bool:
    if "*" in settings.allowed_hosts:
        return True
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in settings.allowed_hosts)


def _ytdlp_auth_opts() -> dict:
    opts: dict = {}
    if settings.ytdlp_cookies_file:
        opts["cookiefile"] = settings.ytdlp_cookies_file
    if settings.ytdlp_cookies_from_browser:
        opts["cookiesfrombrowser"] = (settings.ytdlp_cookies_from_browser,)
    return opts


def normalize_url(source: str) -> str:
    """Accept what people actually paste: missing https://, spaces, a trailing slash."""
    source = source.strip()
    if source.startswith((FILE_PREFIX, CAPTURE_PREFIX)) or re.match(r"^[a-z][a-z0-9+.-]*://", source, re.I):
        return source
    if " " not in source and re.match(r"^(www\.|m\.|music\.)?[\w-]+(\.[\w-]+)+(/|$)", source):
        return "https://" + source
    return source


_CHANNEL_PATH = re.compile(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)(/(featured|videos|shorts|streams))?/?$")


def page_kind_error(url: str) -> str | None:
    """Reject YouTube pages that are not a single video before asking yt-dlp (a channel takes ages)."""
    parsed = urlparse(url)
    if "youtube" not in (parsed.hostname or ""):
        return None
    if parsed.path.rstrip("/") == "/playlist":
        return PLAYLIST_HINT
    if _CHANNEL_PATH.match(parsed.path):
        return CHANNEL_HINT
    return None


def friendly_error(msg: str) -> str:
    """yt-dlp errors look like 'ERROR: [youtube] abc123: Video unavailable'; keep the human part."""
    msg = re.sub(r"^ERROR:\s*", "", msg.strip())
    msg = re.sub(r"^\[[\w:]+\]\s*[\w-]+:\s*", "", msg)
    if "not a bot" in msg:
        return BOT_HINT
    if re.search(r"private video", msg, re.I):
        return "This video is private."
    if re.search(r"confirm your age|age-restricted|inappropriate for some users|members-only|Join this channel",
                 msg, re.I):
        return AGE_HINT
    return msg


def classify(info: dict) -> str:
    """Map yt-dlp's live_status to our kind; reject things we cannot stream."""
    status = info.get("live_status") or ("is_live" if info.get("is_live") else "not_live")
    if status == "is_live":
        return "live"
    if status in ("is_upcoming",):
        raise SourceError("This live stream has not started yet.")
    if status == "post_live":
        raise SourceError("This stream just ended and is still processing; try again later.")
    return "vod"


_probe_cache: dict[str, tuple[float, SourceInfo]] = {}
PROBE_TTL = 120.0


def probe(source: str) -> SourceInfo:
    """Blocking, cached for 2 minutes (fewer YouTube requests = less bot detection)."""
    source = normalize_url(source)
    hit = _probe_cache.get(source)
    if hit and time.monotonic() - hit[0] < PROBE_TTL:
        return hit[1]
    info = _probe(source)
    if info.kind not in ("file", "capture"):
        _probe_cache[source] = (time.monotonic(), info)
        if len(_probe_cache) > 200:
            _probe_cache.pop(next(iter(_probe_cache)))
    return info


def _probe(source: str) -> SourceInfo:
    """Detect whether the source is a live stream, a VOD or a local file."""
    if source.startswith(FILE_PREFIX):
        path = resolve_media(source[len(FILE_PREFIX):])
        return SourceInfo(kind="file", source=source, title=path.name,
                          media_url=f"/media/{quote(path.name)}")
    if source.startswith(CAPTURE_PREFIX):  # audio comes from the browser; nothing to look up
        mode = source[len(CAPTURE_PREFIX):]
        title = {"mic": "Microphone", "camera": "Camera"}.get(mode, "Shared tab / screen")
        return SourceInfo(kind="capture", source=CAPTURE_PREFIX + (mode if mode in ("mic", "camera") else "tab"),
                          title=title)

    if not source.startswith(("http://", "https://")):
        raise SourceError("Enter a video URL (https://…) or pick a local file.")
    if not host_allowed(source):
        raise SourceError("Only YouTube links are allowed on this server.")
    if hint := page_kind_error(source):
        raise SourceError(hint)

    import yt_dlp  # heavy import, keep it lazy

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
            "logger": _SilentLogger(), **_ytdlp_auth_opts()}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(source, download=False)
    except yt_dlp.utils.DownloadError as exc:
        raise SourceError(friendly_error(str(exc))) from exc

    if info.get("_type") == "playlist":
        raise SourceError(PLAYLIST_HINT)

    is_youtube = "youtube" in (info.get("extractor_key") or "").lower()
    return SourceInfo(
        kind=classify(info),
        source=source,
        title=info.get("title") or source,
        duration=info.get("duration"),
        channel=info.get("channel") or info.get("uploader"),
        video_id=info.get("id") if is_youtube else None,
        description=info.get("description"),
        tags=list(info.get("tags") or []),
        language=language_from_tag(info.get("language")),
        spoken=info.get("language"),
        caption_url=pick_caption_url(info) if classify(info) == "vod" else None,
    )


# ---------------------------------------------------------------- ingest
def ffmpeg_cmd(input_arg: str, realtime: bool, rate: float = 1.0) -> list[str]:
    cmd = [settings.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if realtime and rate > 1:
        cmd += ["-readrate", f"{rate:g}"]  # a little ahead of the picture (VOD read-ahead)
    elif realtime:
        cmd.append("-re")  # read at native speed so a file/VOD behaves like a live feed
    cmd += ["-i", input_arg, "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-acodec", "pcm_s16le", "-f", "s16le", "pipe:1"]
    return cmd


def ytdlp_cmd(url: str) -> list[str]:
    cmd = [sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-part",
           "--no-playlist", "-f", "bestaudio/best[height<=480]/best", "-o", "-"]
    if settings.ytdlp_cookies_file:
        cmd += ["--cookies", settings.ytdlp_cookies_file]
    if settings.ytdlp_cookies_from_browser:
        cmd += ["--cookies-from-browser", settings.ytdlp_cookies_from_browser]
    return cmd + [url]


def build_pipeline(info: SourceInfo) -> list[list[str]]:
    """Commands to chain with pipes; the last one must emit raw PCM on stdout."""
    if info.kind == "capture":
        return []  # the browser streams the audio (ClientAudio)
    if info.kind == "file":
        path = resolve_media(info.source[len(FILE_PREFIX):])
        return [ffmpeg_cmd(str(path), realtime=True, rate=settings.vod_read_rate)]
    # Live input already arrives in real time; a VOD is paced, a little faster than real time.
    return [ytdlp_cmd(info.source), ffmpeg_cmd("pipe:0", realtime=info.kind == "vod", rate=settings.vod_read_rate)]


class AudioIngest:
    """Runs the pipeline in a thread and hands PCM chunks to `on_audio`."""

    def __init__(self, commands: list[list[str]],
                 on_audio: Callable[[bytes], None],
                 on_end: Callable[[str | None], None]):
        self._commands = commands
        self._on_audio = on_audio
        self._on_end = on_end            # called once with None (EOF) or an error message
        self._procs: list[subprocess.Popen] = []
        self._stderr: deque[str] = deque(maxlen=20)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="audio-ingest", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    def stop(self) -> None:
        self._stop.set()
        for p in self._procs:
            if p.poll() is None:
                p.kill()

    def _drain_stderr(self, proc: subprocess.Popen) -> None:
        for line in iter(proc.stderr.readline, b""):
            text = line.decode(errors="replace").strip()
            if text:
                self._stderr.append(text)
                log.debug("ingest: %s", text)

    def _spawn(self) -> subprocess.Popen:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        prev_stdout = None
        for cmd in self._commands:
            proc = subprocess.Popen(cmd, stdin=prev_stdout or subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    creationflags=flags)
            if prev_stdout is not None:
                prev_stdout.close()  # let the upstream process get SIGPIPE if we exit
            prev_stdout = proc.stdout
            self._procs.append(proc)
            threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        return self._procs[-1]

    def _run(self) -> None:
        error: str | None = None
        try:
            last = self._spawn()
            got_audio = False
            while not self._stop.is_set():
                chunk = last.stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                got_audio = True
                self._on_audio(chunk)
            if self._stop.is_set():
                # stop() may have run while _spawn() was still starting processes and killed
                # nothing; kill them now instead of waiting for them to time out.
                self.stop()
            for p in self._procs:
                p.wait(timeout=5)
            if not self._stop.is_set():
                failed = any(p.returncode not in (0, None) for p in self._procs)
                if failed or not got_audio:
                    error = self._error_message()
        except FileNotFoundError as exc:
            error = f"Executable not found: {exc.filename}. Is ffmpeg installed and on PATH?"
        except Exception as exc:  # noqa: BLE001 - report anything to the client
            log.exception("ingest failed")
            error = f"Audio ingest failed: {exc}"
        finally:
            self.stop()
            self._on_end(error)

    def _error_message(self) -> str:
        tail = " | ".join(self._stderr) or "no audio received"
        if "not a bot" in tail or "Sign in to confirm" in tail:
            return friendly_error(tail)
        return f"Audio ingest stopped: {tail[-500:]}"


class ClientAudio:
    """Audio streamed by the browser (tab / screen capture) instead of yt-dlp + ffmpeg.

    The WebSocket handler put()s 16 kHz mono 16-bit PCM frames; a thread hands them to `on_audio`
    exactly like AudioIngest does with ffmpeg's output, so the engine never runs on the event loop.
    Only real time is accepted: audio arriving faster than it could have been played is dropped,
    so a client cannot push hours of audio through the speech service within the time limit.
    """

    SLACK_SECONDS = 5.0           # network bursts + the time the recognizer takes to start
    MAX_FRAME_BYTES = 64 * 1024
    MAX_QUEUED = 200              # frames (~20 s); beyond that the oldest audio is dropped

    def __init__(self):
        self._q: queue.Queue[bytes | None] = queue.Queue(maxsize=self.MAX_QUEUED)
        self._stop = threading.Event()
        self._t0: float | None = None
        self.received = 0         # bytes accepted so far
        self._on_audio: Callable[[bytes], None] | None = None
        self._on_end: Callable[[str | None], None] | None = None
        self._thread = threading.Thread(target=self._run, name="client-audio", daemon=True)

    def connect(self, on_audio: Callable[[bytes], None], on_end: Callable[[str | None], None]) -> "ClientAudio":
        self._on_audio, self._on_end = on_audio, on_end
        return self

    def put(self, pcm: bytes) -> None:
        """Called on the event loop for every binary WebSocket frame."""
        if self._stop.is_set() or not pcm or len(pcm) % 2 or len(pcm) > self.MAX_FRAME_BYTES:
            return
        now = time.monotonic()
        if self._t0 is None:
            self._t0 = now
        if self.received + len(pcm) > (now - self._t0 + self.SLACK_SECONDS) * BYTES_PER_SECOND:
            return  # faster than real time
        self.received += len(pcm)
        try:
            self._q.put_nowait(pcm)
        except queue.Full:  # the engine fell behind: drop the oldest audio and stay live
            with contextlib.suppress(queue.Empty):
                self._q.get_nowait()
            with contextlib.suppress(queue.Full):
                self._q.put_nowait(pcm)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        error: str | None = None
        try:
            while not self._stop.is_set():
                try:
                    chunk = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if chunk is not None:
                    self._on_audio(chunk)
        except Exception as exc:  # noqa: BLE001 - report anything to the client
            log.exception("client audio failed")
            error = f"Audio ingest failed: {exc}"
        finally:
            self._stop.set()
            self._on_end(error)
