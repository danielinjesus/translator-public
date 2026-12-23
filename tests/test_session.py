import asyncio

from app.agents import FoundryAgents
from app.dubbing import DubbingChain, MockProvider
from app.engine import MockTranslationEngine
from app.models import SourceInfo, StartConfig
from app.session import Session, merge_phrases
from app.sources import ffmpeg_cmd
from tests.fakes import FakeFoundryClient


def make_session(sample_video, msgs, *, agents=None, dubbing="ko", seconds_per_line=2.0, captured=None):
    cfg = StartConfig(source="file:sample.mp4", source_locale="en-US", subtitles=["ko", "en"], dubbing=dubbing)
    info = SourceInfo(kind="file", source="file:sample.mp4", title="Levitt Press Briefing")

    async def send(m):
        msgs.append(m)

    def engine_factory(locale, lang, targets, emit, phrases, **_):
        if captured is not None:
            captured["phrases"] = phrases
            captured["targets"] = targets
        return MockTranslationEngine(lang, targets, emit, seconds_per_line=seconds_per_line)

    return Session(cfg, info, send, agents=agents, dubbing=DubbingChain([MockProvider()]),
                   engine_factory=engine_factory, pipeline=[ffmpeg_cmd(str(sample_video), realtime=False)])


async def test_full_run_without_agents(sample_video):
    msgs, captured = [], {}
    await asyncio.wait_for(make_session(sample_video, msgs, captured=captured).run(), 30)
    types = [m["type"] for m in msgs]
    assert types[0] == "pipeline" and msgs[0]["ai_editor"] is False
    assert {"state": "streaming"} in [{k: v for k, v in m.items() if k == "state"} for m in msgs]
    finals = [m for m in msgs if m["type"] == "final"]
    assert len(finals) == 3 and [f["id"] for f in finals] == [1, 2, 3]       # 7 s audio / 2 s per line
    assert set(finals[0]["subtitles"]) == {"ko", "en"}
    assert finals[0]["subtitles"]["en"] == finals[0]["source"]               # source language passed through
    audio = [m for m in msgs if m["type"] == "audio"]
    assert audio and audio[0]["provider"] == "mock" and audio[0]["audio_b64"]
    assert "partial" in types and "refined" not in types
    assert msgs[-1] == {"type": "status", "state": "ended"}
    assert captured["targets"] == ["ko"]                                     # en is the source


async def test_full_run_with_foundry_agents(sample_video):
    msgs, captured = [], {}
    agents = FoundryAgents(client=FakeFoundryClient())
    await asyncio.wait_for(make_session(sample_video, msgs, agents=agents, captured=captured).run(), 30)
    types = [m["type"] for m in msgs]
    assert msgs[0]["ai_editor"] is True
    assert types.index("briefing") < types.index("final")                     # briefing happens before audio
    assert "Leavitt" in captured["phrases"] and "tariffs" in captured["phrases"]  # agent hints -> STT phrase list
    refined = [m for m in msgs if m["type"] == "refined"]
    assert len(refined) == 3 and refined[0]["subtitles"]["ko"].endswith("✓")
    # Dubbing uses the refined text, and every line is dubbed before the run ends.
    audio_text = " ".join(m["text"] for m in msgs if m["type"] == "audio")
    assert audio_text.count("✓") == 3
    assert types[-1] == "status" and msgs[-1]["state"] == "ended"


async def test_stop_request_ends_quickly(sample_video):
    msgs = []
    s = make_session(sample_video, msgs, dubbing=None)
    s._pipeline = [ffmpeg_cmd(str(sample_video), realtime=True)]
    task = asyncio.create_task(s.run())
    await asyncio.sleep(1.0)
    s.stop()
    await asyncio.wait_for(task, 5)
    assert msgs[-1] == {"type": "status", "state": "ended"}


async def test_ingest_error_is_reported(sample_video):
    msgs = []
    s = make_session(sample_video, msgs)
    s._pipeline = [["ffmpeg", "-loglevel", "error", "-i", "/nonexistent.mp4", "-f", "s16le", "pipe:1"]]
    await asyncio.wait_for(s.run(), 15)
    errors = [m for m in msgs if m["type"] == "error"]
    assert errors and "nonexistent" in errors[0]["message"]


def test_merge_phrases():
    assert merge_phrases(["A", " B "], ["B", "", "C"], limit=2) == ["A", "B"]


async def test_session_time_limit(sample_video, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "max_session_minutes", 1 / 60)   # 1 second
    msgs = []
    s = make_session(sample_video, msgs, dubbing=None)
    s._pipeline = [ffmpeg_cmd(str(sample_video), realtime=True)]
    await asyncio.wait_for(s.run(), 10)
    assert {"type": "time_limit", "minutes": 1 / 60} in msgs   # the page turns this into the refresh popup
    assert msgs[-1] == {"type": "status", "state": "ended"}


async def test_agent_refusal_does_not_break_the_run(sample_video):
    msgs = []
    agents = FoundryAgents(client=FakeFoundryClient(refuse=True))
    await asyncio.wait_for(make_session(sample_video, msgs, agents=agents).run(), 30)
    types = [m["type"] for m in msgs]
    assert any(m["type"] == "warning" and "Briefing" in m["message"] for m in msgs)
    assert "briefing" not in types
    # Every sentence still gets its "refined" follow-up (unchanged), so the page never waits on it.
    finals = [m for m in msgs if m["type"] == "final"]
    refined = [m for m in msgs if m["type"] == "refined"]
    assert all(f["polish"] for f in finals) and sorted(r["id"] for r in refined) == [f["id"] for f in finals]
    assert not any(r["changed"] for r in refined)
    audio_text = " ".join(m["text"] for m in msgs if m["type"] == "audio")
    assert len(finals) == 3 and all(f["subtitles"]["ko"] in audio_text for f in finals)   # every line dubbed
    assert msgs[-1] == {"type": "status", "state": "ended"}


async def test_auto_mode_uses_identified_language_per_sentence(sample_video):
    msgs = []
    cfg = StartConfig(source="file:sample.mp4", subtitles=["ko", "en"], dubbing="ko")
    info = SourceInfo(kind="file", source="file:sample.mp4", title="t")

    async def send(m):
        msgs.append(m)

    def engine_factory(locale, lang, targets, emit, phrases, **_):
        assert locale == "auto" and "en" in targets  # nothing dropped: the language is unknown yet
        return MockTranslationEngine(lang, targets, emit, seconds_per_line=2.0)

    s = Session(cfg, info, send, dubbing=DubbingChain([MockProvider()]), engine_factory=engine_factory,
                pipeline=[ffmpeg_cmd(str(sample_video), realtime=False)])
    await asyncio.wait_for(s.run(), 30)
    finals = [m for m in msgs if m["type"] == "final"]
    assert finals and all(m["lang"] == "en" for m in finals)
    # English was identified, so the English lane shows the recognized text itself.
    assert all(m["subtitles"]["en"] == m["source"] for m in finals)


async def test_tab_capture_feeds_browser_audio_to_the_engine():
    msgs, captured = [], {}
    cfg = StartConfig(source="capture:tab", subtitles=["ko", "en"], dubbing="ko")
    info = SourceInfo(kind="capture", source="capture:tab", title="Shared tab / screen")

    async def send(m):
        msgs.append(m)

    def engine_factory(locale, lang, targets, emit, phrases, **_):
        captured["phrases"] = phrases
        return MockTranslationEngine(lang, targets, emit, seconds_per_line=1.0)

    agents = FoundryAgents(client=FakeFoundryClient())
    s = Session(cfg, info, send, agents=agents, dubbing=DubbingChain([MockProvider()]),
                engine_factory=engine_factory)                  # no pipeline: the browser sends the audio
    task = asyncio.create_task(s.run())
    for _ in range(25):                                         # 2.5 s of PCM, as WebSocket frames
        s.feed_audio(b"\0" * 3200)
    for _ in range(200):
        if sum(m["type"] == "refined" for m in msgs) >= 2:
            break
        await asyncio.sleep(0.05)
    s.stop()
    await asyncio.wait_for(task, 10)
    types = [m["type"] for m in msgs]
    assert "briefing" not in types and captured["phrases"] == []   # no title or description to use
    assert sum(t == "final" for t in types) == 2 and sum(t == "refined" for t in types) == 2
    assert msgs[-1] == {"type": "status", "state": "ended"}


async def test_dubbing_language_changes_mid_run(sample_video):
    msgs = []
    s = make_session(sample_video, msgs, dubbing=None)            # subtitles only at first
    s._pipeline = [ffmpeg_cmd(str(sample_video), realtime=True)]
    task = asyncio.create_task(s.run())
    while not any(m["type"] == "final" for m in msgs):
        await asyncio.sleep(0.05)
    assert not any(m["type"] == "audio" for m in msgs)
    await s.set_dubbing("ja")                                     # turned on mid-run, in a new language
    assert {"type": "dubbing", "dubbing": "ja"} in msgs
    await asyncio.wait_for(task, 30)
    audio = [m for m in msgs if m["type"] == "audio"]
    assert audio and all(m["lang"] == "ja" for m in audio)


async def test_dubbing_turned_off_mid_run_drops_queued_lines(sample_video):
    msgs = []
    s = make_session(sample_video, msgs, dubbing="ko")
    s._dub_items.append(("queued in Korean", b"", "src", 0.0))
    await s.set_dubbing(None)
    assert s._dub_items == [] and s.cfg.dubbing is None and s.cfg.target_languages == ["ko"]


def test_vod_reader_waits_for_the_picture(monkeypatch):
    import threading

    from app.config import settings

    monkeypatch.setattr(settings, "vod_ahead_seconds", 5)

    async def send(m):
        pass

    s = Session(StartConfig(source="x", subtitles=["ko"]), SourceInfo(kind="vod", source="x", title="t"),
                send, pipeline=[])
    s._audio_t0 = None
    s.set_clock(0)
    s._read_seconds = 4.0
    s._hold_reader()                                              # 4 s ahead: no wait
    s._read_seconds = 9.0
    done = threading.Event()
    reader = threading.Thread(target=lambda: (s._hold_reader(), done.set()))
    reader.start()
    assert not done.wait(0.5)                                     # 9 s ahead of a paused picture: held
    s.set_clock(4.5)                                              # the video moved on
    assert done.wait(2)
    s._read_seconds = 60.0
    s._halt.set()                                                 # the run ended: never held
    s._hold_reader()
    reader.join()


async def test_auto_voice_stays_for_the_whole_run(sample_video):
    from app.voice import VoiceProfile

    msgs = []
    s = make_session(sample_video, msgs)
    first = await s._profile(b"", "")
    assert first is None                                           # nothing heard yet
    s._voices.current = VoiceProfile("male", 110, "mid", 0, 0.9)
    assert await s._profile(b"\0" * 64000, "a woman speaking") is s._voices.current   # never re-measured


async def test_voice_change_says_upcoming_lines_again(sample_video):
    from app.session import DubLine

    msgs = []
    s = make_session(sample_video, msgs)
    s.set_clock(10.0)
    s._dubbed.extend([DubLine("past", b"", "", 4.0, (1,)), DubLine("ahead", b"", "", 15.0, (2,))])
    await s.set_voice("andrew")
    assert [line.text for line in s._dub_items] == ["ahead"] and s.cfg.voice == "andrew"
    assert {"type": "voice", "voice": "andrew"} in msgs
    profile = await s._profile(b"", "")
    assert profile.gender == "male" and profile.persona == "andrew"


async def test_audio_names_the_sentences_it_speaks(sample_video):
    msgs = []
    await asyncio.wait_for(make_session(sample_video, msgs).run(), 30)
    finals = {m["id"] for m in msgs if m["type"] == "final"}
    spoken = [i for m in msgs if m["type"] == "audio" for i in m["ids"]]
    assert sorted(spoken) == sorted(finals)                        # each sentence in exactly one clip


async def test_added_language_reaches_the_lines_not_shown_yet(sample_video):
    msgs = []
    agents = FoundryAgents(client=FakeFoundryClient())
    s = make_session(sample_video, msgs, agents=agents, dubbing=None)
    s._pipeline = [ffmpeg_cmd(str(sample_video), realtime=True)]
    task = asyncio.create_task(s.run())
    while not any(m["type"] == "refined" for m in msgs):
        await asyncio.sleep(0.05)
    s.set_clock(0.0)                                              # the picture is still at the start
    await s.set_subtitles(["ko", "en", "ja"])
    await asyncio.gather(*s._catch_ups)
    first = next(m for m in msgs if m["type"] == "refined")
    again = [m for m in msgs if m["type"] == "refined" and m["id"] == first["id"] and m["subtitles"].get("ja")]
    assert again and again[-1]["subtitles"]["ja"].startswith("[ja]")   # filled in at once by the editor
    s.stop()
    await asyncio.wait_for(task, 30)


async def test_new_dubbing_language_redubs_the_lines_ahead(sample_video):
    from app.session import DubLine  # noqa: F401  (the queue holds DubLine items)

    msgs = []
    s = make_session(sample_video, msgs, dubbing="ko")
    s.set_clock(0.0)
    s._recent[1] = {"source": "Hello there.", "translations": {"ko": "안녕하세요.", "ja": "こんにちは。"},
                    "offset": 3.0, "duration": 1.5, "spoken": "en", "polished": True}
    s._recent[2] = {"source": "Old line.", "translations": {"ko": "옛 줄.", "ja": "古い行。"},
                    "offset": 0.0, "duration": 0.2, "spoken": "en", "polished": True}
    s._picture = 1.0                                              # line 2 is already past
    await s.set_dubbing("ja")
    await asyncio.gather(*s._catch_ups)
    assert [(line.text, line.ids) for line in s._dub_items] == [("こんにちは。", (1,))]
