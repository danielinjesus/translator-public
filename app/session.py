"""One viewer's live run.

    ingest (yt-dlp/ffmpeg) -> Azure Speech translation -> provisional subtitles  ──> browser
                                                    └─> Subtitle editor agent -> refined subtitles ─┘
                                                                             └─> TTS dubbing ───────┘

A shared tab / screen skips yt-dlp/ffmpeg: the browser streams the PCM itself (ClientAudio).

Threads (ffmpeg reader, SDK callbacks) never touch the socket: they push events into an
asyncio.Queue with call_soon_threadsafe, and this coroutine is the single consumer.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from .agents import Briefing, FoundryAgents, SubtitleEditor, run_briefing
from .config import VOICES, settings
from .dubbing import DubbingChain, MockProvider
from .engine import TranslationEngine, create_engine, hint_phrases
from .knowledge import Script, fetch_script, script_text, script_window
from .models import SourceInfo, StartConfig
from .sources import BYTES_PER_SECOND, AudioIngest, ClientAudio, build_pipeline
from .voice import PcmRing, VoiceProfile, VoiceTracker, analyze

log = logging.getLogger(__name__)

Send = Callable[[dict], Awaitable[None]]
MAX_DUB_CHARS = 600
MAX_PARAGRAPH_SENTENCES = 8   # when falling behind, a paragraph takes in what is waiting, up to this
DRAIN_TIMEOUT = 15
RECENT_SEGMENTS = 80          # sentences kept to translate again when the viewer adds a language
MAX_CATCH_UP = 12             # sentences the picture hasn't reached that are translated at once


def dub_rate(backlog: int) -> int:
    """Speak faster when the dubbing track falls behind the speaker."""
    return 0 if backlog <= 1 else 15 if backlog == 2 else 30


@dataclass
class DubLine:
    text: str                  # in the dubbing language
    pcm: bytes                 # the speaker's audio (voice matching)
    source: str
    offset: float              # seconds into the source: the page lines the dubbing up with the picture
    ids: tuple[int, ...]       # the subtitle sentences this speaks: the page shows them as it plays


def merge_phrases(*groups: list[str], limit: int = 100) -> list[str]:
    out = dict.fromkeys(p.strip() for g in groups for p in g if p and p.strip())
    return list(out)[:limit]


class Session:
    def __init__(self, cfg: StartConfig, info: SourceInfo, send: Send, agents: FoundryAgents | None = None,
                 dubbing: DubbingChain | None = None, engine_factory=create_engine, pipeline=None):
        self.cfg = cfg
        self.info = info
        self._send = send
        self._agents = agents
        self._dubbing = dubbing or DubbingChain([MockProvider()])
        self._engine_factory = engine_factory
        self._capture = ClientAudio() if info.kind == "capture" else None  # audio sent by the browser
        self._pipeline = pipeline if pipeline is not None else build_pipeline(info)
        self._events: asyncio.Queue[dict] = asyncio.Queue()
        self._refine_q: asyncio.Queue[tuple[int, dict]] = asyncio.Queue()
        self._dub_items: list[DubLine] = []
        self._dubbed: deque[DubLine] = deque(maxlen=40)  # recently sent, said again after a voice change
        # Recent sentences (the event dicts themselves), so a language added mid-run reaches the lines
        # the picture hasn't shown yet at once instead of after the whole read-ahead.
        self._recent: OrderedDict[int, dict] = OrderedDict()
        self._edit_lock = asyncio.Lock()      # one editor call at a time (it keeps a rolling memory)
        self._catch_ups: set[asyncio.Task] = set()
        self._ring = PcmRing()
        self._voices = VoiceTracker()
        self._engine = None    # set once recognition starts; lets the viewer change languages mid-run
        self._editor = None
        self._script: Script = []   # the video's own captions (VOD), used as a reference while editing
        self._paragraphs = 0
        self._last_dub_text = ""
        self._dub_ready = asyncio.Event()
        self._dub_idle = asyncio.Event()
        self._dub_idle.set()
        self._segment_id = 0
        self._audio_seq = 0
        # VOD read-ahead: seconds of audio read so far vs. where the viewer's video is.
        self._has_timeline = info.kind in ("vod", "file")
        self._read_seconds = 0.0
        self._picture: float | None = None    # last video time the page reported
        self._audio_t0: float | None = None   # when the audio started (picture time until the page reports)
        self._halt = threading.Event()        # set when the run ends: releases a held reader
        self._stop_reason = "stopped"
        self.end_reason = "stopped"           # for the usage log: finished | stopped | left | time_limit | error

    # ------------------------------------------------------------ public
    def stop(self, reason: str = "stopped") -> None:
        self._stop_reason = reason
        self._events.put_nowait({"type": "stop_requested"})

    def feed_audio(self, pcm: bytes) -> None:
        """A binary WebSocket frame: tab / screen capture audio. Ignored for other sources."""
        if self._capture:
            self._capture.put(pcm)

    def set_clock(self, seconds: float) -> None:
        """Where the viewer's video is, in source seconds. A VOD reader stays at most VOD_AHEAD_SECONDS ahead."""
        self._picture = max(0.0, float(seconds))

    def _picture_time(self) -> float:
        if self._picture is not None:
            return self._picture
        return time.monotonic() - self._audio_t0 if self._audio_t0 is not None else 0.0

    def _hold_reader(self) -> None:
        """VOD, on the reader thread: wait while the audio is too far ahead of the picture.

        ffmpeg (and yt-dlp behind it) simply block on the full pipe meanwhile. Without this, a 3x
        read finishes minutes ahead of the picture: a language change would only show minutes later,
        and pausing the video would leave minutes of dubbing queued.
        """
        while not self._halt.is_set() and self._read_seconds - self._picture_time() > settings.vod_ahead_seconds:
            self._halt.wait(0.2)

    async def run(self) -> None:
        loop = asyncio.get_running_loop()

        def emit(event: dict) -> None:  # safe from any thread
            try:
                loop.call_soon_threadsafe(self._events.put_nowait, event)
            except RuntimeError:  # loop already closed: the session is over
                pass

        engine: TranslationEngine | None = None
        ingest: AudioIngest | ClientAudio | None = None
        tasks: list[asyncio.Task] = []
        finished = False
        try:
            await self._send({"type": "pipeline", "engine": "mock" if settings.mock else "azure",
                              "ai_editor": self._agents is not None, "model": settings.editor_model})
            briefing: Briefing | None = None
            editor: SubtitleEditor | None = None
            has_metadata = self._capture is None  # a shared tab has no title or description to brief from
            if self._agents:
                if has_metadata:
                    briefing_task = asyncio.create_task(self._brief())
                    tasks.append(briefing_task)
                    try:  # a slow model must not hold up the stream
                        briefing = await asyncio.wait_for(asyncio.shield(briefing_task), settings.ai_briefing_wait)
                    except TimeoutError:
                        log.info("briefing still running; starting the stream without it")
                editor = self._agents.editor(self.cfg.source_lang, self.cfg.target_languages)
                self._editor = editor
                editor.set_briefing(briefing)
                if briefing is None and has_metadata:
                    briefing_task.add_done_callback(
                        lambda t, ed=editor: ed.set_briefing(t.result()) if not t.cancelled() and not t.exception() else None)
                tasks.append(asyncio.create_task(self._refine_worker(editor)))

            phrases = merge_phrases(
                hint_phrases(self.info.title) if has_metadata else [],
                briefing.phrase_hints if briefing else [],
                [g.term for g in briefing.glossary] if briefing else [],
            )
            await self._send({"type": "status", "state": "starting"})
            engine = self._engine_factory(self.cfg.source_locale, self.cfg.source_lang,
                                          self.cfg.target_languages, emit, phrases,
                                          live=self.info.kind in ("live", "capture"))
            await asyncio.to_thread(engine.start)
            self._engine = engine

            tasks.append(asyncio.create_task(self._dub_worker()))  # idle until a dubbing language is picked

            first_audio = True

            def on_audio(pcm: bytes) -> None:
                nonlocal first_audio
                if first_audio:
                    first_audio = False
                    self._audio_t0 = time.monotonic()
                    emit({"type": "audio_started"})
                self._ring.write(pcm)
                engine.write(pcm)
                if self._has_timeline:
                    self._read_seconds += len(pcm) / BYTES_PER_SECOND
                    self._hold_reader()

            def on_end(err: str | None) -> None:
                emit({"type": "ingest_end", "error": err})

            if self._capture:
                ingest = self._capture.connect(on_audio, on_end)
            else:
                ingest = AudioIngest(self._pipeline, on_audio, on_end)
            ingest.start()
            finished = await self._consume(engine)
        except Exception as exc:  # noqa: BLE001 - surface to the viewer
            self.end_reason = "error"
            log.exception("session failed")
            await self._safe_send({"type": "error", "message": str(exc)})
        finally:
            self._halt.set()
            if ingest:
                ingest.stop()
                await asyncio.to_thread(ingest.join, 3)
            if engine:
                await asyncio.to_thread(engine.stop)
            if finished:  # source ended normally: let the last refined/dubbed lines go out
                await self._drain(DRAIN_TIMEOUT)
            for t in [*tasks, *self._catch_ups]:
                t.cancel()
            await asyncio.gather(*tasks, *self._catch_ups, return_exceptions=True)
            await self._safe_send({"type": "status", "state": "ended"})

    # ------------------------------------------------------------ briefing
    async def _brief(self) -> Briefing | None:
        if not self._agents:
            return None
        await self._send({"type": "status", "state": "briefing"})
        self._script = await fetch_script(self.info.caption_url)
        try:
            briefing = await asyncio.wait_for(run_briefing(
                self._agents, title=self.info.title, channel=self.info.channel,
                description=self.info.description, tags=self.info.tags,
                source_lang=self.cfg.source_lang, targets=self.cfg.target_languages,
                captions=script_text(self._script),
            ), settings.ai_briefing_timeout)
        except Exception as exc:  # noqa: BLE001 - the stream must start anyway
            log.warning("briefing failed: %s", exc)
            reason = "timed out" if isinstance(exc, TimeoutError) else (str(exc) or type(exc).__name__)
            await self._safe_send({"type": "warning", "message": f"Briefing agent skipped: {reason}"})
            return None
        if briefing is None:
            return None
        await self._safe_send({"type": "briefing", "topic": briefing.topic, "speakers": briefing.speakers,
                          "glossary": [{"term": g.term, "note": g.note} for g in briefing.glossary],
                          "captions": len(self._script)})
        return briefing

    # ------------------------------------------------------------ event pump
    async def _consume(self, engine: TranslationEngine) -> bool:
        """Pump events until the run ends. Returns True when the source finished normally."""
        deadline = asyncio.get_running_loop().time() + settings.max_session_minutes * 60
        while True:
            try:
                event = await asyncio.wait_for(self._events.get(), deadline - asyncio.get_running_loop().time())
            except TimeoutError:
                # The page shows a popup (refresh to watch again); the number is the limit in minutes.
                await self._send({"type": "time_limit", "minutes": settings.max_session_minutes})
                self.end_reason = "time_limit"
                return False
            kind = event["type"]
            if kind == "audio_started":
                await self._send({"type": "status", "state": "streaming"})
            elif kind == "partial":
                spoken = self._lang_of(event)
                await self._send({"type": "partial", "offset": round(event.get("offset", 0.0), 2),
                                  "source": event["source"], "lang": spoken,
                                  "subtitles": self._pick(event["source"], event["translations"], spoken)})
            elif kind == "final":
                self._segment_id += 1
                spoken = self._lang_of(event)
                # polish: a "refined" message with the editor's version follows for every sentence,
                # so the page can show only finished sentences instead of rewriting them on screen.
                await self._send({"type": "final", "id": self._segment_id,
                                  "offset": round(event.get("offset", 0.0), 2),
                                  "duration": round(event.get("duration", 0.0), 2), "source": event["source"],
                                  "lang": spoken, "polish": self._agents is not None,
                                  "subtitles": self._pick(event["source"], event["translations"], spoken)})
                if self.cfg.dubbing and settings.voice_matching:  # keep the speaker's audio for voice matching
                    event["pcm"] = self._ring.slice(event.get("offset", 0.0), event.get("duration", 0.0))
                event["spoken"], event["polished"] = spoken, self._agents is None
                self._recent[self._segment_id] = event
                while len(self._recent) > RECENT_SEGMENTS:
                    self._recent.popitem(last=False)
                if self._agents:
                    self._refine_q.put_nowait((self._segment_id, event))
                else:
                    self._enqueue_dub(self._segment_id, event["source"], event["translations"],
                                      event.get("pcm", b""), spoken, event.get("offset", 0.0))
            elif kind == "ingest_end":
                if event["error"]:
                    await self._send({"type": "error", "message": event["error"]})
                    self.end_reason = "error"
                    return False
                await asyncio.to_thread(engine.end_of_audio)  # flush, then wait for "stopped"
            elif kind == "error":
                await self._send(event)
                self.end_reason = "error"
                return False
            elif kind == "stopped":
                self.end_reason = "finished"
                return True
            elif kind == "stop_requested":
                self.end_reason = self._stop_reason
                return False

    async def set_subtitles(self, langs: list[str]) -> None:
        """The viewer ticked or unticked a subtitle language mid-run: translate into the new set from now on.

        Raises pydantic.ValidationError for the same reasons a start would (unknown code, more than allowed).
        """
        before = set(self.cfg.target_languages)
        self.cfg = StartConfig.model_validate({**self.cfg.model_dump(), "subtitles": langs})
        await self._retarget()
        await self._send({"type": "subtitles", "subtitles": self.cfg.subtitles})
        self._start_catch_up([c for c in self.cfg.target_languages if c not in before])

    async def set_dubbing(self, lang: str | None) -> None:
        """The viewer picked another dubbing language (or none) mid-run: dub in it from the next sentence.

        Lines still waiting in the old language are dropped. Raises pydantic.ValidationError like a start.
        """
        before = set(self.cfg.target_languages)
        self.cfg = StartConfig.model_validate({**self.cfg.model_dump(), "dubbing": lang})
        self._dub_items.clear()
        self._dubbed.clear()
        self._last_dub_text = ""
        await self._retarget()
        await self._send({"type": "dubbing", "dubbing": self.cfg.dubbing})
        if self.cfg.dubbing:  # the page dropped what it had queued: dub the upcoming lines in the new language
            self._start_catch_up([c for c in self.cfg.target_languages if c not in before], redub=True)

    async def set_voice(self, voice: str) -> None:
        """The viewer picked another dubbing voice mid-run. The page drops the dubbing it has queued;
        lines the picture hasn't reached yet are said again in the new voice, so nothing goes missing."""
        self.cfg = StartConfig.model_validate({**self.cfg.model_dump(), "voice": voice})
        self._last_dub_text = ""
        now = self._picture_time()
        again = [line for line in self._dubbed if line.offset > now]
        self._dubbed.clear()
        if again:
            self._dub_items[:0] = again
            self._dub_items.sort(key=lambda line: line.offset)  # the page plays clips in arrival order
            self._dub_ready.set()
        await self._send({"type": "voice", "voice": self.cfg.voice})

    def _start_catch_up(self, new_langs: list[str], redub: bool = False) -> None:
        if not new_langs and not redub:
            return
        task = asyncio.create_task(self._catch_up(new_langs, redub))
        self._catch_ups.add(task)
        task.add_done_callback(self._catch_ups.discard)

    async def _catch_up(self, new_langs: list[str], redub: bool) -> None:
        """A language added mid-run: the sentences the picture hasn't reached yet were translated without
        it. The editor (asked for every target) fills it in now; finished ones go out again as "refined",
        ones still waiting for the editor simply carry it. With redub, they are dubbed in the new language.
        Without the editor, new languages arrive with the next recognised sentences."""
        now = self._picture_time()
        ahead = [(sid, e) for sid, e in self._recent.items()
                 if not e["polished"] or e.get("offset", 0.0) + e.get("duration", 0.0) >= now - 0.5][-MAX_CATCH_UP:]
        missing = [(sid, e) for sid, e in ahead
                   if any(c != e["spoken"] and not e["translations"].get(c) for c in new_langs)]
        if missing and self._editor is not None:
            try:
                async with self._edit_lock:
                    results = await self._editor.edit_paragraph([(e["source"], e["translations"]) for _, e in missing])
            except Exception:  # noqa: BLE001 - the next sentences bring the language anyway
                log.exception("catch-up translation failed")
                results = []
            for (sid, e), (_, translations, _) in zip(missing, results):
                filled = {c: translations[c] for c in new_langs if translations.get(c) and not e["translations"].get(c)}
                if not filled:
                    continue
                e["translations"] = {**e["translations"], **filled}
                if e["polished"]:
                    await self._safe_send({"type": "refined", "id": sid, "source": e["source"], "changed": True,
                                           "subtitles": self._pick(e["source"], e["translations"], e["spoken"])})
        if redub and self.cfg.dubbing:
            for sid, e in ahead:
                if e["polished"]:
                    self._enqueue_dub(sid, e["source"], e["translations"], b"", e["spoken"], e.get("offset", 0.0))
            self._dub_items.sort(key=lambda line: line.offset)

    async def _retarget(self) -> None:
        if self._engine is not None:
            await asyncio.to_thread(self._engine.set_targets, self.cfg.target_languages)
        if self._editor is not None:
            self._editor.targets = self.cfg.target_languages

    def _lang_of(self, event: dict) -> str:
        """Spoken language of this sentence: identified by Azure in auto mode, else the chosen one."""
        return event.get("lang") or self.cfg.source_lang

    def _text_for(self, lang: str, source: str, translations: dict[str, str], spoken: str | None = None) -> str:
        return source if lang == (spoken or self.cfg.source_lang) else translations.get(lang, "")

    def _pick(self, source: str, translations: dict[str, str], spoken: str | None = None) -> dict[str, str]:
        return {lang: self._text_for(lang, source, translations, spoken) for lang in self.cfg.subtitles}

    # ------------------------------------------------------------ AI editor
    async def _refine_worker(self, editor: SubtitleEditor) -> None:
        """Polish a paragraph at a time: gather a few sentences (or stop at a pause), then edit them
        together, so the first sentence comes out already knowing what follows."""
        loop = asyncio.get_running_loop()
        while True:
            batch = [await self._refine_q.get()]
            want = settings.first_paragraph_sentences if self._paragraphs == 0 else settings.paragraph_sentences
            spoken = lambda: sum(e.get("duration", 0.0) for _, e in batch)  # noqa: E731
            # A paragraph ends at `want` sentences or PARAGRAPH_SECONDS of speech (one long sentence
            # already carries its own context), whichever comes first.
            while (len(batch) < max(want, min(self._refine_q.qsize() + len(batch), MAX_PARAGRAPH_SENTENCES))
                   and spoken() < settings.paragraph_seconds):
                try:
                    batch.append(await asyncio.wait_for(self._refine_q.get(), settings.paragraph_gap_seconds))
                except TimeoutError:
                    break   # a pause in the speech ends the paragraph
            self._paragraphs += 1
            t0 = loop.time()
            await self._polish(editor, batch)
            log.info("paragraph %d: %d sentence(s) in %.1fs", self._paragraphs, len(batch), loop.time() - t0)

    async def _polish(self, editor: SubtitleEditor, batch: list[tuple[int, dict]]) -> None:
        items = [(event["source"], event["translations"]) for _, event in batch]
        try:
            start = batch[0][1].get("offset", 0.0)
            end = batch[-1][1].get("offset", 0.0) + batch[-1][1].get("duration", 0.0)
            async with self._edit_lock:
                results = await editor.edit_paragraph(items, script_window(self._script, start, end))
        except Exception:  # noqa: BLE001 - never let one bad paragraph stop refining/dubbing
            log.exception("refine step failed; passing the paragraph through")
            results = [(s, t, False) for s, t in items]
        for (seg_id, event), (source, translations, changed) in zip(batch, results):
            event.update(source=source, translations=translations, polished=True)
            await self._safe_send({"type": "refined", "id": seg_id, "source": source, "changed": changed,
                                   "subtitles": self._pick(source, translations, self._lang_of(event))})
            self._enqueue_dub(seg_id, source, translations, event.get("pcm", b""), self._lang_of(event),
                              event.get("offset", 0.0))
            self._refine_q.task_done()

    # ------------------------------------------------------------ dubbing
    def _enqueue_dub(self, seg_id: int, source: str, translations: dict[str, str], pcm: bytes = b"",
                     spoken: str | None = None, offset: float = 0.0) -> None:
        if not self.cfg.dubbing:
            return
        text = self._text_for(self.cfg.dubbing, source, translations, spoken)
        if text:
            self._dub_items.append(DubLine(text, pcm, source, offset, (seg_id,)))
            self._dub_ready.set()

    async def _profile(self, pcm: bytes, source: str) -> VoiceProfile | None:
        """The dubbing voice. A voice the viewer picked wins; "auto" follows the first speaker's
        gender and then keeps that voice for the whole run (switching mid-run sounded random)."""
        if persona := VOICES.get(self.cfg.voice):
            return VoiceProfile(persona.gender, 0.0, "mid", 0.0, 1.0, persona=persona.id)
        if self._voices.current is not None or not settings.voice_matching or not pcm:
            return self._voices.current
        return self._voices.update(await asyncio.to_thread(analyze, pcm, source))

    async def _dub_worker(self) -> None:
        while True:
            await self._dub_ready.wait()
            self._dub_ready.clear()
            items, self._dub_items = self._dub_items, []
            lang = self.cfg.dubbing  # the viewer can change it mid-run
            if not items or not lang:
                continue
            self._dub_idle.clear()
            # Consecutive sentences go out as one clip (smoother speech, fewer requests) while they
            # share a voice and stay under MAX_DUB_CHARS. A clip keeps the video position of its first
            # sentence and the ids of all of them, so the page shows each subtitle as it is spoken.
            groups: list[tuple[VoiceProfile | None, DubLine]] = []
            for line in items:
                profile = await self._profile(line.pcm, line.source)
                if groups and groups[-1][0] == profile and len(groups[-1][1].text) + len(line.text) < MAX_DUB_CHARS:
                    last = groups[-1][1]
                    groups[-1] = (profile, replace(last, text=f"{last.text} {line.text}", ids=last.ids + line.ids))
                else:
                    groups.append((profile, line))
            for profile, line in groups:
                if self.cfg.dubbing != lang:
                    break
                await self._dub_one(lang, profile, line, backlog=len(items))
            if not self._dub_items:
                self._dub_idle.set()

    async def _dub_one(self, lang: str, profile: VoiceProfile | None, line: DubLine, backlog: int) -> None:
        text = line.text[-MAX_DUB_CHARS:]
        voice = self.cfg.voice
        try:
            result = await self._dubbing.synthesize(text, lang, profile, dub_rate(backlog), self._last_dub_text)
        except Exception as exc:  # noqa: BLE001 - keep subtitles running
            log.warning("dubbing failed: %s", exc)
            await self._safe_send({"type": "warning", "message": f"Dubbing failed: {exc}"})
            return
        if self.cfg.dubbing != lang:  # changed while this was being synthesized
            return
        if self.cfg.voice != voice:   # say it again in the new voice
            self._dub_items.insert(0, replace(line, pcm=b""))
            self._dub_items.sort(key=lambda item: item.offset)
            self._dub_ready.set()
            return
        self._last_dub_text = text
        self._audio_seq += 1
        self._dubbed.append(replace(line, pcm=b""))
        await self._safe_send({
            "type": "audio", "seq": self._audio_seq, "lang": lang, "mime": result.mime, "text": text,
            "offset": round(line.offset, 2), "ids": list(line.ids), "pick": voice,
            "provider": result.provider, "voice": result.voice,
            "speaker": profile.describe() if profile else None,
            "audio_b64": base64.b64encode(result.audio).decode(),
        })

    async def _drain(self, timeout: float) -> None:
        try:
            async with asyncio.timeout(timeout):
                await self._refine_q.join()
                while self._dub_items or not self._dub_idle.is_set():
                    await asyncio.sleep(0.1)
        except TimeoutError:
            log.info("pipeline still busy at shutdown; dropping the rest")

    async def _safe_send(self, msg: dict) -> None:
        try:
            await self._send(msg)
        except Exception:  # noqa: BLE001 - socket already closed
            log.debug("send failed", exc_info=True)
