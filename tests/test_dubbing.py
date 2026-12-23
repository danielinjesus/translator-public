import json

import httpx
import pytest

from app.dubbing import (DubbingChain, ElevenLabsProvider, GrokProvider, MockProvider, build_ssml)
from app.voice import VoiceProfile

MALE_LOW = VoiceProfile("male", 98, "low", 12.0, 0.9)
FEMALE_HIGH = VoiceProfile("female", 255, "high", 14.0, 0.9)

VOICES = {"voices": [
    {"voice_id": "v_f_young", "name": "Aria", "category": "premade",
     "labels": {"gender": "female", "age": "young", "use_case": "narration"}},
    {"voice_id": "v_m_old", "name": "George", "category": "premade",
     "labels": {"gender": "male", "age": "middle_aged", "use_case": "news"}},
    {"voice_id": "v_m_young", "name": "Liam", "category": "premade",
     "labels": {"gender": "male", "age": "young", "use_case": "social_media"}},
]}


def eleven_transport(seen):
    def handler(request: httpx.Request):
        seen.append(request)
        assert request.headers["xi-api-key"] == "k"
        if request.url.path == "/v2/voices":
            return httpx.Response(200, json=VOICES)
        if request.url.path.startswith("/v1/text-to-speech/"):
            return httpx.Response(200, content=b"ID3mp3", headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


async def test_elevenlabs_picks_closest_voice_and_builds_request():
    seen = []
    async with httpx.AsyncClient(transport=eleven_transport(seen)) as http:
        p = ElevenLabsProvider(http, "k", "eleven_flash_v2_5")
        r = await p.synthesize("안녕하세요", "ko", MALE_LOW, rate_pct=15, previous_text="before")
        assert r.audio == b"ID3mp3" and r.voice == "George" and r.provider == "elevenlabs"
        tts = seen[-1]
        assert tts.url.path == "/v1/text-to-speech/v_m_old"
        assert tts.url.params["output_format"] == "mp3_44100_128"
        body = json.loads(tts.content)
        assert body["model_id"] == "eleven_flash_v2_5" and body["language_code"] == "ko"
        assert body["voice_settings"]["speed"] == 1.15 and body["previous_text"] == "before"
        r2 = await p.synthesize("Hola", "es", FEMALE_HIGH)
        assert r2.voice == "Aria"
        assert sum(1 for q in seen if q.url.path == "/v2/voices") == 1   # voice list cached


async def test_elevenlabs_override_and_multilingual_v2_omits_language():
    seen = []
    async with httpx.AsyncClient(transport=eleven_transport(seen)) as http:
        p = ElevenLabsProvider(http, "k", "eleven_multilingual_v2", voice_male="my_clone")
        await p.synthesize("hi", "zh-Hans", MALE_LOW)
        assert seen[-1].url.path == "/v1/text-to-speech/my_clone"
        assert "language_code" not in json.loads(seen[-1].content)


async def test_grok_request_and_voice_choice():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b"mp3bytes", headers={"content-type": "audio/mpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        g = GrokProvider(http, "xk")
        r = await g.synthesize("Bonjour", "fr", MALE_LOW)
        body = json.loads(seen[-1].content)
        assert str(seen[-1].url) == "https://api.x.ai/v1/tts"
        assert seen[-1].headers["authorization"] == "Bearer xk"
        assert body == {"text": "Bonjour", "voice_id": "leo", "language": "fr",
                        "output_format": {"codec": "mp3", "sample_rate": 24000, "bit_rate": 128000}}
        assert r.voice == "leo"
        assert g.pick_voice(FEMALE_HIGH) == "eve"


def test_foundry_ssml_matches_speaker():
    ssml, voice = build_ssml("A & B", "ko", MALE_LOW, rate_pct=15)
    assert voice == "ko-KR-Hyunsu:DragonHDLatestNeural"
    assert "pitch='-6%'" in ssml and "rate='+15%'" in ssml and "A &amp; B" in ssml
    _, voice_f = build_ssml("x", "ja", FEMALE_HIGH)
    assert voice_f == "ja-JP-NanamiNeural"


class Failing:
    name = "elevenlabs"

    def __init__(self):
        self.calls = 0

    async def synthesize(self, *a, **k):
        self.calls += 1
        raise RuntimeError("quota exceeded")


async def test_chain_falls_back_and_trips_breaker():
    bad = Failing()
    chain = DubbingChain([bad, MockProvider()])
    for _ in range(3):
        r = await chain.synthesize("hello", "en", MALE_LOW)
        assert r.provider == "mock"
    assert bad.calls == 2            # skipped after two failures (cool-down)


async def test_chain_all_fail():
    with pytest.raises(RuntimeError, match="all dubbing providers failed"):
        await DubbingChain([Failing()]).synthesize("x", "en", None)


def test_picked_voice_in_ssml():
    from app.voice import VoiceProfile

    ava = VoiceProfile("female", 0.0, "mid", 0.0, 1.0, persona="ava")
    ssml, voice = build_ssml("안녕", "ko", ava)
    assert voice == "en-US-AvaMultilingualNeural" and "<lang xml:lang='ko-KR'>" in ssml   # speaks Korean
    _, voice = build_ssml("x", "hi", VoiceProfile("male", 0.0, "mid", 0.0, 1.0, persona="male"))
    assert voice == "hi-IN-MadhurNeural"                                                 # the language's own
