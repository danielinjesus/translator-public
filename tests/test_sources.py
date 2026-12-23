import pytest

from app import sources
from app.models import SourceInfo
from app.sources import AudioIngest, SourceError, build_pipeline, classify


def test_classify_live_status():
    assert classify({"live_status": "is_live"}) == "live"
    assert classify({"live_status": "not_live"}) == "vod"
    assert classify({"live_status": "was_live"}) == "vod"
    assert classify({"is_live": True}) == "live"
    with pytest.raises(SourceError):
        classify({"live_status": "is_upcoming"})


def test_vod_is_paced_live_is_not():
    vod = build_pipeline(SourceInfo(kind="vod", source="https://x", title="t"))
    live = build_pipeline(SourceInfo(kind="live", source="https://x", title="t"))
    assert "yt_dlp" in vod[0] and "-readrate" in vod[1]       # paced, a little ahead of the picture
    assert "-re" not in live[1] and "-readrate" not in live[1]


def test_rejects_non_url():
    with pytest.raises(SourceError):
        sources.probe("not a url")


def test_media_path_traversal_blocked():
    with pytest.raises(SourceError):
        sources.resolve_media("../app/main.py")


def test_ingest_produces_pcm_from_file(sample_video):
    import threading

    chunks, done = [], threading.Event()
    result = {}
    cmd = sources.ffmpeg_cmd(str(sample_video), realtime=False)
    ingest = AudioIngest([cmd], chunks.append, lambda err: (result.setdefault("err", err), done.set()))
    ingest.start()
    assert done.wait(30)
    assert result["err"] is None
    total = sum(map(len, chunks))
    assert abs(total - 7 * 16_000 * 2) < 16_000  # ~7 s of 16 kHz 16-bit mono


def test_ingest_reports_missing_executable():
    import threading

    done, result = threading.Event(), {}
    ingest = AudioIngest([["definitely-not-ffmpeg-xyz"]], lambda b: None,
                         lambda err: (result.setdefault("err", err), done.set()))
    ingest.start()
    assert done.wait(10)
    assert "not found" in result["err"]


def test_only_allowed_hosts():
    from app.sources import host_allowed

    assert host_allowed("https://www.youtube.com/watch?v=x")
    assert host_allowed("https://youtu.be/x") and host_allowed("https://m.youtube.com/live/x")
    assert not host_allowed("http://192.168.0.1/admin")
    assert not host_allowed("https://evil-youtube.com/x")
    with pytest.raises(SourceError, match="Only YouTube"):
        sources.probe("http://localhost:8000/secret")


def test_stop_right_after_start_kills_processes_quickly(sample_video):
    import threading
    import time

    ended = threading.Event()
    result = {}
    ingest = AudioIngest([sources.ffmpeg_cmd(str(sample_video), realtime=True)], lambda b: None,
                         lambda err: (result.setdefault("err", err), ended.set()))
    t0 = time.monotonic()
    ingest.start()
    ingest.stop()                       # races with Popen inside the thread
    assert ended.wait(3)
    ingest.join(3)
    assert time.monotonic() - t0 < 2.5
    assert result["err"] is None        # a requested stop is not an error
    assert all(p.poll() is not None for p in ingest._procs)


def test_normalize_url_accepts_pasted_forms():
    from app.sources import normalize_url

    assert normalize_url("  youtube.com/watch?v=abc ") == "https://youtube.com/watch?v=abc"
    assert normalize_url("www.youtube.com/shorts/abc") == "https://www.youtube.com/shorts/abc"
    assert normalize_url("https://youtu.be/abc") == "https://youtu.be/abc"
    assert normalize_url("file:demo.mp4") == "file:demo.mp4"
    assert normalize_url("not a url") == "not a url"


def test_channel_and_playlist_pages_are_rejected_fast():
    from app.sources import CHANNEL_HINT, PLAYLIST_HINT, page_kind_error

    assert page_kind_error("https://www.youtube.com/@NASA") == CHANNEL_HINT
    assert page_kind_error("https://www.youtube.com/@NASA/videos") == CHANNEL_HINT
    assert page_kind_error("https://www.youtube.com/channel/UC123") == CHANNEL_HINT
    assert page_kind_error("https://www.youtube.com/playlist?list=PL1") == PLAYLIST_HINT
    assert page_kind_error("https://www.youtube.com/@NASA/live") is None
    assert page_kind_error("https://www.youtube.com/watch?v=abc&list=PL1") is None
    with pytest.raises(SourceError, match="channel page"):
        sources.probe("youtube.com/@SomeChannel")


def test_friendly_errors():
    from app.sources import AGE_HINT, BOT_HINT, friendly_error

    assert friendly_error("ERROR: [youtube] abc123: Video unavailable") == "Video unavailable"
    assert friendly_error("ERROR: [youtube] abc: Sign in to confirm you're not a bot") == BOT_HINT
    assert friendly_error("ERROR: [youtube] abc: Sign in to confirm your age.") == AGE_HINT
    assert friendly_error("ERROR: [youtube] abc: Join this channel to get access to members-only content") == AGE_HINT
    assert friendly_error("ERROR: [youtube] abc: Private video. Sign in if you've been granted access") == "This video is private."
    assert friendly_error("ERROR: unable to download webpage message") == "unable to download webpage message"


def test_nocookie_embed_host_allowed():
    from app.sources import host_allowed

    assert host_allowed("https://www.youtube-nocookie.com/embed/abc")


def test_capture_source_needs_no_lookup():
    info = sources.probe("capture:tab")
    assert info.kind == "capture" and build_pipeline(info) == []


def test_client_audio_accepts_real_time_only(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])
    audio = sources.ClientAudio()
    frame = b"\0" * sources.CHUNK_BYTES                        # 100 ms
    for _ in range(100):                                        # 10 s pushed at once...
        audio.put(frame)
    assert audio.received == 5 * sources.BYTES_PER_SECOND      # ...only the 5 s of slack is taken
    clock[0] += 2
    for _ in range(100):
        audio.put(frame)
    assert audio.received == 7 * sources.BYTES_PER_SECOND      # then no more than real time
    audio.put(b"\0\0\0")                                        # odd length: not 16-bit PCM
    assert audio.received == 7 * sources.BYTES_PER_SECOND


def test_captions_in_the_spoken_language_are_picked():
    from app.knowledge import parse_json3, pick_caption_url, script_window
    info = {"language": "ja", "subtitles": {"live_chat": [{"ext": "json", "url": "x"}]},
            "automatic_captions": {"ja-orig": [{"ext": "vtt", "url": "v"}, {"ext": "json3", "url": "J"}],
                                   "ko": [{"ext": "json3", "url": "K"}]}}
    assert pick_caption_url(info) == "J"                    # the original-language track, not a translation
    script = parse_json3({"events": [{"tStartMs": 1000, "dDurationMs": 2000, "segs": [{"utf8": "a"}]},
                                      {"tStartMs": 30000, "dDurationMs": 1000, "segs": [{"utf8": "b"}]}]})
    assert script_window(script, 0, 5) == "a"
