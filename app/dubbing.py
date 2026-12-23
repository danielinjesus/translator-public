"""Dubbing (text-to-speech) providers with voice matching and automatic fallback.

Priority (admin-configurable with DUBBING_PROVIDERS): ElevenLabs -> Grok (xAI) -> Foundry (Azure Speech).
Each provider maps the speaker's VoiceProfile (gender, pitch level, speaking rate) to its
closest voice. A provider that fails twice in a row is skipped for a minute (circuit breaker)
and the next one in the chain takes over, so dubbing keeps going if one vendor has an outage.

Voice cloning is deliberately not automatic: cloning someone's voice needs that person's consent
(ElevenLabs and xAI terms, Azure personal voice Limited Access). If you have consent (e.g. your
own event speaker), create the clone in the vendor console and set its id in .env.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import math
import struct
import time
import wave
from dataclasses import dataclass, replace
from typing import Protocol
from xml.sax.saxutils import escape

import httpx

from .config import LANGUAGES, VOICES, settings
from .voice import VoiceProfile

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DubResult:
    audio: bytes
    mime: str
    provider: str
    voice: str


class DubProvider(Protocol):
    name: str

    async def synthesize(self, text: str, lang: str, profile: VoiceProfile | None,
                         rate_pct: int = 0, previous_text: str = "") -> DubResult: ...


def _speed(rate_pct: int, lo: float, hi: float) -> float:
    return round(min(hi, max(lo, 1 + rate_pct / 100)), 2)


def _http_error(provider: str, resp: httpx.Response) -> RuntimeError:
    return RuntimeError(f"{provider} HTTP {resp.status_code}: {resp.text[:200]}")


# ======================================================================= ElevenLabs
class ElevenLabsProvider:
    """ElevenLabs multilingual TTS: one voice can speak every target language."""

    name = "elevenlabs"
    BASE = "https://api.elevenlabs.io"
    PREFERRED_USE_CASES = {"narration", "news", "informative_educational", "conversational"}

    def __init__(self, http: httpx.AsyncClient, api_key: str, model: str,
                 voice_male: str = "", voice_female: str = ""):
        self._http = http
        self._headers = {"xi-api-key": api_key}
        self._model = model
        self._overrides = {"male": voice_male, "female": voice_female}
        self._voices: list[dict] | None = None
        self._lock = asyncio.Lock()

    async def voices(self) -> list[dict]:
        async with self._lock:
            if self._voices is None:
                try:
                    resp = await self._http.get(f"{self.BASE}/v2/voices", headers=self._headers,
                                                params={"page_size": 100})
                    resp.raise_for_status()
                    self._voices = resp.json().get("voices", [])
                except Exception as exc:  # noqa: BLE001 - overrides may still work
                    log.warning("ElevenLabs voice list unavailable: %s", exc)
                    return []
            return self._voices

    @classmethod
    def score(cls, voice: dict, profile: VoiceProfile | None) -> float:
        labels = {k: str(v).lower() for k, v in (voice.get("labels") or {}).items()}
        s = 0.0
        if profile:
            s += 4 if labels.get("gender") == profile.gender else -4 if labels.get("gender") else 0
            age = labels.get("age", "")
            if profile.level == "high" and age == "young":
                s += 1
            if profile.level == "low" and age in ("middle_aged", "middle-aged", "old"):
                s += 1
            if profile.level == "mid" and age in ("middle_aged", "middle-aged"):
                s += 0.5
        if labels.get("use_case") in cls.PREFERRED_USE_CASES or labels.get("use case") in cls.PREFERRED_USE_CASES:
            s += 1
        if voice.get("category") == "premade":
            s += 0.5
        return s

    async def pick_voice(self, profile: VoiceProfile | None) -> tuple[str, str]:
        gender = profile.gender if profile else None
        if gender and self._overrides.get(gender):
            return self._overrides[gender], f"configured {gender}"
        voices = await self.voices()
        if voices:
            best = max(voices, key=lambda v: self.score(v, profile))
            return best["voice_id"], best.get("name", best["voice_id"])
        fallback = self._overrides.get("male") or self._overrides.get("female")
        if fallback:
            return fallback, "configured"
        raise RuntimeError("no ElevenLabs voice available (set ELEVENLABS_VOICE_MALE/FEMALE)")

    async def synthesize(self, text, lang, profile, rate_pct=0, previous_text=""):
        voice_id, voice_name = await self.pick_voice(profile)
        body = {
            "text": text,
            "model_id": self._model,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "speed": _speed(rate_pct, 0.7, 1.2)},
        }
        if "multilingual_v2" not in self._model:  # language_code isn't accepted by multilingual_v2 models
            body["language_code"] = LANGUAGES[lang].iso
        if previous_text:
            body["previous_text"] = previous_text[-300:]
        resp = await self._http.post(f"{self.BASE}/v1/text-to-speech/{voice_id}", headers=self._headers,
                                     params={"output_format": "mp3_44100_128"}, json=body)
        if resp.status_code >= 300:
            raise _http_error(self.name, resp)
        return DubResult(resp.content, "audio/mpeg", self.name, voice_name)


# ======================================================================= Grok (xAI)
class GrokProvider:
    name = "grok"
    URL = "https://api.x.ai/v1/tts"
    # Built-in xAI voices: Leo/Rex (male), Ara/Eve (female).
    VOICES = {"male": {"low": "leo", "mid": "rex", "high": "rex"},
              "female": {"low": "ara", "mid": "ara", "high": "eve"}}

    def __init__(self, http: httpx.AsyncClient, api_key: str, voice_male: str = "", voice_female: str = ""):
        self._http = http
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._overrides = {"male": voice_male, "female": voice_female}

    def pick_voice(self, profile: VoiceProfile | None) -> str:
        if profile and self._overrides.get(profile.gender):
            return self._overrides[profile.gender]
        if not profile:
            return "eve"
        return self.VOICES[profile.gender][profile.level]

    async def synthesize(self, text, lang, profile, rate_pct=0, previous_text=""):
        voice = self.pick_voice(profile)
        body = {"text": text, "voice_id": voice, "language": LANGUAGES[lang].iso,
                "output_format": {"codec": "mp3", "sample_rate": 24000, "bit_rate": 128000}}
        resp = await self._http.post(self.URL, headers=self._headers, json=body)
        if resp.status_code >= 300:
            raise _http_error(self.name, resp)
        audio = resp.content
        if resp.headers.get("content-type", "").startswith("application/json"):
            audio = base64.b64decode(resp.json().get("audio", ""))
        if not audio:
            raise RuntimeError("grok returned no audio")
        return DubResult(audio, "audio/mpeg", self.name, voice)


# ======================================================================= Foundry (Azure Speech)
PITCH_SHIFT = {"low": -6, "mid": 0, "high": 5}  # % relative to the voice's natural pitch


def build_ssml(text: str, lang: str, profile: VoiceProfile | None, rate_pct: int = 0) -> tuple[str, str]:
    language = LANGUAGES[lang]
    voice = language.voice_male if profile and profile.gender == "male" else language.voice_female
    pitch = PITCH_SHIFT[profile.level] if profile else 0
    body = f"<prosody rate='{rate_pct:+d}%' pitch='{pitch:+d}%'>{escape(text)}</prosody>"
    persona = VOICES.get(profile.persona) if profile and profile.persona else None
    if persona and persona.azure_voice:  # a multilingual voice: <lang> makes it speak the target language
        voice = persona.azure_voice
        body = f"<lang xml:lang='{language.locale}'>{body}</lang>"
    ssml = (
        f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{language.locale}'>"
        f"<voice name='{voice}'>{body}</voice></speak>"
    )
    return ssml, voice


class FoundryProvider:
    """Azure Speech neural voices from the Foundry resource (same auth as recognition)."""

    name = "foundry"

    def __init__(self):
        import azure.cognitiveservices.speech as speechsdk

        from .engine import speech_auth_kwargs

        self._sdk = speechsdk
        cfg = speechsdk.SpeechConfig(**speech_auth_kwargs())
        cfg.set_speech_synthesis_output_format(speechsdk.SpeechSynthesisOutputFormat.Audio24Khz48KBitRateMonoMp3)
        self._synth = speechsdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
        self._lock = asyncio.Lock()  # one synthesizer, used sequentially

    def _speak(self, ssml: str) -> bytes:
        result = self._synth.speak_ssml_async(ssml).get()
        if result.reason != self._sdk.ResultReason.SynthesizingAudioCompleted:
            details = result.cancellation_details
            raise RuntimeError(f"Azure TTS failed: {getattr(details, 'error_details', result.reason)}")
        return result.audio_data

    async def synthesize(self, text, lang, profile, rate_pct=0, previous_text=""):
        ssml, voice = build_ssml(text, lang, profile, rate_pct)
        async with self._lock:
            try:
                audio = await asyncio.to_thread(self._speak, ssml)
            except RuntimeError:
                if not (profile and profile.persona):
                    raise
                # A multilingual voice that doesn't speak this language: its own voice, same gender.
                log.warning("voice %s failed for %s; using the language's own voice", voice, lang)
                ssml, voice = build_ssml(text, lang, replace(profile, persona=None), rate_pct)
                audio = await asyncio.to_thread(self._speak, ssml)
        return DubResult(audio, "audio/mpeg", self.name, voice)


# ======================================================================= Mock
class MockProvider:
    """Chime instead of speech (no vendor configured). Lower tone for a male speaker."""

    name = "mock"

    async def synthesize(self, text, lang, profile, rate_pct=0, previous_text=""):
        base = 196.0 if profile and profile.gender == "male" else 392.0
        return DubResult(tone_wav(text, base, rate_pct), "audio/wav", self.name,
                         f"chime ({profile.gender})" if profile else "chime")


def tone_wav(text: str, base_hz: float, rate_pct: int = 0) -> bytes:
    rate = 16_000
    seconds = min(2.5, 0.4 + len(text) * 0.02) / (1 + rate_pct / 100)
    n = int(rate * seconds)
    frames = bytearray()
    for i in range(n):
        env = min(1.0, i / 800, (n - i) / 800)
        freq = base_hz if i < n / 2 else base_hz * 1.26
        frames += struct.pack("<h", int(6000 * env * math.sin(2 * math.pi * freq * i / rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


# ======================================================================= chain
class DubbingChain:
    FAILURES_TO_TRIP = 2
    COOLDOWN = 60.0

    def __init__(self, providers: list[DubProvider], http: httpx.AsyncClient | None = None):
        if not providers:
            raise ValueError("at least one dubbing provider is required")
        self.providers = providers
        self._http = http
        self._failures = {p.name: 0 for p in providers}
        self._skip_until = {p.name: 0.0 for p in providers}

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    async def synthesize(self, text: str, lang: str, profile: VoiceProfile | None,
                         rate_pct: int = 0, previous_text: str = "") -> DubResult:
        errors = []
        now = time.monotonic()
        candidates = [p for p in self.providers if self._skip_until[p.name] <= now] or self.providers
        for provider in candidates:
            try:
                result = await provider.synthesize(text, lang, profile, rate_pct, previous_text)
            except Exception as exc:  # noqa: BLE001 - try the next provider
                self._failures[provider.name] += 1
                if self._failures[provider.name] >= self.FAILURES_TO_TRIP:
                    self._skip_until[provider.name] = time.monotonic() + self.COOLDOWN
                log.warning("dubbing provider %s failed: %s", provider.name, exc)
                errors.append(f"{provider.name}: {exc}")
                continue
            self._failures[provider.name] = 0
            return result
        raise RuntimeError("all dubbing providers failed: " + " | ".join(errors))

    async def aclose(self) -> None:
        if self._http:
            await self._http.aclose()


def build_dubbing_chain() -> DubbingChain:
    """Providers in DUBBING_PROVIDERS order, keeping only those that are configured."""
    http = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))
    providers: list[DubProvider] = []
    for name in settings.dubbing_providers:
        if name == "elevenlabs" and settings.elevenlabs_api_key:
            providers.append(ElevenLabsProvider(http, settings.elevenlabs_api_key, settings.elevenlabs_model,
                                                settings.elevenlabs_voice_male, settings.elevenlabs_voice_female))
        elif name == "grok" and settings.xai_api_key:
            providers.append(GrokProvider(http, settings.xai_api_key, settings.xai_voice_male, settings.xai_voice_female))
        elif name in ("foundry", "azure") and not settings.mock:
            providers.append(FoundryProvider())
        elif name == "mock":
            providers.append(MockProvider())
        elif name not in ("elevenlabs", "grok", "foundry", "azure"):
            log.warning("unknown dubbing provider %r ignored", name)
    if not providers:
        providers.append(MockProvider())
    return DubbingChain(providers, http)
