"""Runtime settings and the language catalogue."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Language:
    code: str          # Translator target code, also our public id (e.g. "zh-Hans")
    label: str
    locale: str        # BCP-47 locale used for recognition / SSML
    iso: str           # ISO 639-1 code for third-party TTS (ElevenLabs, Grok)
    voice_female: str  # Azure neural voices (Foundry) for dubbing
    voice_male: str


LANGUAGES: dict[str, Language] = {
    lang.code: lang
    for lang in [
        # Korean dubbing uses the HD voices picked by ear (2026-10-15): about 3 s slower to synthesize
        # than SunHi/InJoon Neural, but far less robotic. prosody rate still applies (measured).
        Language("ko", "한국어", "ko-KR", "ko", "ko-KR-SunHi:DragonHDLatestNeural",
                 "ko-KR-Hyunsu:DragonHDLatestNeural"),
        Language("en", "English", "en-US", "en", "en-US-JennyNeural", "en-US-GuyNeural"),
        Language("ja", "日本語", "ja-JP", "ja", "ja-JP-NanamiNeural", "ja-JP-KeitaNeural"),
        Language("zh-Hans", "中文(简体)", "zh-CN", "zh", "zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural"),
        Language("es", "Español", "es-ES", "es", "es-ES-ElviraNeural", "es-ES-AlvaroNeural"),
        Language("fr", "Français", "fr-FR", "fr", "fr-FR-DeniseNeural", "fr-FR-HenriNeural"),
        Language("de", "Deutsch", "de-DE", "de", "de-DE-KatjaNeural", "de-DE-ConradNeural"),
        Language("vi", "Tiếng Việt", "vi-VN", "vi", "vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"),
        # Israel / Middle East channels.
        Language("he", "עברית", "he-IL", "he", "he-IL-HilaNeural", "he-IL-AvriNeural"),
        Language("ar", "العربية", "ar-SA", "ar", "ar-SA-ZariyahNeural", "ar-SA-HamedNeural"),
        # India (DD News).
        Language("hi", "हिन्दी", "hi-IN", "hi", "hi-IN-SwaraNeural", "hi-IN-MadhurNeural"),
    ]
}


@dataclass(frozen=True)
class Persona:
    id: str
    gender: str          # other providers (ElevenLabs, Grok) use their voice of this gender
    azure_voice: str     # "" = the target language's own voice of that gender


# Dubbing voices the viewer can pick (besides "auto": the first speaker's gender, kept for the run).
# Ava, Andrew and Emma are Azure multilingual voices: one voice speaks every target language; if
# Azure refuses one for a language, the language's own voice of the same gender speaks instead.
VOICES: dict[str, Persona] = {
    p.id: p
    for p in [
        Persona("female", "female", ""),
        Persona("male", "male", ""),
        Persona("ava", "female", "en-US-AvaMultilingualNeural"),
        Persona("andrew", "male", "en-US-AndrewMultilingualNeural"),
        Persona("emma", "female", "en-US-EmmaMultilingualNeural"),
    ]
}
AUTO_VOICE = "auto"

# Spoken language of the source video -> our language code.
SOURCE_LOCALES: dict[str, str] = {lang.locale: lang.code for lang in LANGUAGES.values()}
# "auto": take the spoken language from the video metadata, else let Azure Speech identify it.
AUTO_LOCALE = "auto"
# Azure's continuous language identification takes at most 10 candidates: the languages "auto"
# listens for when the video doesn't say. Vietnamese is left out; it can still be picked by hand.
AUTO_DETECT_LOCALES: list[str] = [lang.locale for lang in LANGUAGES.values() if lang.code != "vi"][:10]


def language_from_tag(tag: str | None) -> str | None:
    """Our language code for a metadata tag like "en", "en-US", "zh-Hans" or "ko"; None if unsupported."""
    if not tag:
        return None
    if tag in LANGUAGES:
        return tag
    base = tag.replace("_", "-").split("-")[0].lower()
    return next((lang.code for lang in LANGUAGES.values() if lang.iso == base), None)


def _str(name: str, default: str = "") -> str:
    """Env value, or `default` when empty or still a template placeholder like <your-resource>."""
    value = os.getenv(name, "").strip()
    if not value or ("<" in value and ">" in value):
        return default
    return value


def _bool(name: str, default: bool = False) -> bool:
    return _str(name, str(default)).lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    return float(_str(name, str(default)))


@dataclass
class Settings:
    # Azure Speech in Foundry Tools. Use your Foundry resource's endpoint
    # (https://<resource>.cognitiveservices.azure.com/). With no key, Microsoft Entra ID
    # (DefaultAzureCredential, e.g. `az login`) is used: keyless, the recommended option.
    speech_endpoint: str = field(default_factory=lambda: _str("SPEECH_ENDPOINT"))
    speech_key: str = field(default_factory=lambda: _str("SPEECH_KEY"))
    speech_region: str = field(default_factory=lambda: _str("SPEECH_REGION"))
    # Optional Custom Speech model (trained on your own audio, like the Pacers' game-call model),
    # used only when the spoken language matches the locale it was trained for.
    speech_custom_endpoint_id: str = field(default_factory=lambda: _str("SPEECH_CUSTOM_ENDPOINT_ID"))
    speech_custom_locale: str = field(default_factory=lambda: _str("SPEECH_CUSTOM_LOCALE", "en-US"))
    force_mock: bool = field(default_factory=lambda: _bool("MOCK_MODE"))
    # Foundry project + model deployment used by the Agent Framework agents.
    foundry_project_endpoint: str = field(default_factory=lambda: _str("FOUNDRY_PROJECT_ENDPOINT"))
    foundry_model: str = field(default_factory=lambda: _str("FOUNDRY_MODEL", "gpt-6-luna"))
    # The subtitle editor has its own deployment: on TED 96 sentences (2026-10-18) gpt-6-luna read
    # more naturally and flowed better than gpt-5.4-mini, at about 5.7 s a paragraph instead of 2.3 s.
    # The briefing and the photo description stay on FOUNDRY_MODEL.
    editor_model: str = field(default_factory=lambda: _str("EDITOR_MODEL", "gpt-6-luna"))
    ai_editor: bool = field(default_factory=lambda: _bool("AI_EDITOR", True))
    # Per paragraph. gpt-6-luna took up to 11.9 s, so 15 s; the draft stays on screen meanwhile.
    # (Replaces AI_EDITOR_TIMEOUT=12, which old .env files still carry and is no longer read.)
    ai_editor_timeout: float = field(default_factory=lambda: _float("EDITOR_TIMEOUT", 15))
    ai_briefing_timeout: float = field(default_factory=lambda: _float("AI_BRIEFING_TIMEOUT", 30))
    # How long the stream waits for the briefing before it starts anyway (its glossary then only
    # reaches the subtitle editor: recognition hints can't change once recognition has started).
    ai_briefing_wait: float = field(default_factory=lambda: _float("AI_BRIEFING_WAIT", 3))
    # The briefing agent searches the web first (Grounding with Bing; billed per search).
    ai_web_search: bool = field(default_factory=lambda: _bool("AI_WEB_SEARCH", True))
    # The editor polishes a paragraph at a time: this many sentences, or fewer after a pause of
    # PARAGRAPH_GAP_SECONDS. The first paragraph is shorter so the first lines come out sooner.
    paragraph_sentences: int = field(default_factory=lambda: int(_float("PARAGRAPH_SENTENCES", 4)))
    first_paragraph_sentences: int = field(default_factory=lambda: int(_float("FIRST_PARAGRAPH_SENTENCES", 3)))
    paragraph_gap_seconds: float = field(default_factory=lambda: _float("PARAGRAPH_GAP_SECONDS", 3))
    paragraph_seconds: float = field(default_factory=lambda: _float("PARAGRAPH_SECONDS", 15))
    # VOD only: read the audio this many times faster than real time, so polished subtitles and
    # dubbing are ready before the picture reaches them.
    vod_read_rate: float = field(default_factory=lambda: _float("VOD_READ_RATE", 3))
    # VOD only: the picture starts at once, and the audio may run at most this far ahead of it
    # (the page reports where the video is). Enough for polished lines and dubbing to be ready on
    # time; small enough that a language change reaches the screen soon, and that pausing the
    # video pauses the work instead of queueing minutes of dubbing.
    vod_ahead_seconds: float = field(default_factory=lambda: _float("VOD_AHEAD_SECONDS", 30))
    # Prepare first, then present: the picture starts once the first finished subtitle (and, with
    # dubbing on, its dubbing) has arrived, plus READY_MARGIN_SECONDS so the next ones are ready too;
    # never later than READY_WAIT_SECONDS after the server starts reading (e.g. no speech yet).
    ready_margin_seconds: float = field(default_factory=lambda: _float("READY_MARGIN_SECONDS", 3))
    ready_wait_seconds: float = field(default_factory=lambda: _float("READY_WAIT_SECONDS", 60))
    # Where a sentence ends. "semantic": at sentence-ending punctuation (not every language has it).
    # "time": at a pause of SEGMENT_SILENCE_MS, and never longer than SEGMENT_MAX_MS (20000-70000),
    # which keeps dubbing chunks short when a news anchor talks without stopping.
    # "auto": time for live streams and screen capture, semantic for VOD.
    segmentation: str = field(default_factory=lambda: _str("SEGMENTATION", "auto").lower())
    segment_silence_ms: int = field(default_factory=lambda: int(_float("SEGMENT_SILENCE_MS", 500)))
    segment_max_ms: int = field(default_factory=lambda: int(_float("SEGMENT_MAX_MS", 20000)))
    # Other sites whose pages may use this server, e.g. the public page on Azure Static Web Apps
    # ("https://copilot.cloudaimarket.com"). Empty: only the page this server serves itself.
    cors_origins: list[str] = field(default_factory=lambda: [
        o.strip().rstrip("/") for o in _str("CORS_ORIGINS").split(",") if o.strip()])
    # Dubbing voice providers, in priority order; the first configured one is used and the
    # next ones are automatic fallbacks. Admins change the order/selection here.
    dubbing_providers: list[str] = field(default_factory=lambda: [
        p.strip().lower() for p in _str("DUBBING_PROVIDERS", "elevenlabs,grok,foundry").split(",") if p.strip()])
    elevenlabs_api_key: str = field(default_factory=lambda: _str("ELEVENLABS_API_KEY"))
    elevenlabs_model: str = field(default_factory=lambda: _str("ELEVENLABS_MODEL", "eleven_flash_v2_5"))
    elevenlabs_voice_male: str = field(default_factory=lambda: _str("ELEVENLABS_VOICE_MALE"))
    elevenlabs_voice_female: str = field(default_factory=lambda: _str("ELEVENLABS_VOICE_FEMALE"))
    xai_api_key: str = field(default_factory=lambda: _str("XAI_API_KEY"))
    xai_voice_male: str = field(default_factory=lambda: _str("XAI_VOICE_MALE"))
    xai_voice_female: str = field(default_factory=lambda: _str("XAI_VOICE_FEMALE"))
    voice_matching: bool = field(default_factory=lambda: _bool("VOICE_MATCHING", True))
    appinsights_connection_string: str = field(
        default_factory=lambda: _str("APPLICATIONINSIGHTS_CONNECTION_STRING"))
    max_subtitles: int = field(default_factory=lambda: int(_str("MAX_SUBTITLES", "3")))
    max_sessions: int = field(default_factory=lambda: int(_str("MAX_SESSIONS", "3")))
    # Usage log: one row per run (who, IP, video, start/end), a CSV you can open in Excel. The table
    # is at /api/usage/log: on this PC as is; from elsewhere (the tunnel) only with ?key=USAGE_LOG_KEY.
    usage_log: Path = field(default_factory=lambda: Path(_str("USAGE_LOG") or ROOT / "logs" / "usage.csv"))
    usage_log_key: str = field(default_factory=lambda: _str("USAGE_LOG_KEY"))
    # Cost guard: a live stream never ends on its own, and the demo runs on a $150/month credit.
    max_session_minutes: float = field(default_factory=lambda: _float("MAX_SESSION_MINUTES", 30))
    # Only these hosts may be analyzed (stops the server being used to fetch arbitrary/LAN URLs).
    allowed_hosts: list[str] = field(default_factory=lambda: [
        h.strip().lower() for h in _str("ALLOWED_HOSTS", "youtube.com,youtu.be,youtube-nocookie.com").split(",")
        if h.strip()])
    # An empty MEDIA_DIR must not fall back to the working directory (it would expose .env).
    media_dir: Path = field(default_factory=lambda: Path(_str("MEDIA_DIR") or ROOT / "media").resolve())
    ffmpeg_path: str = field(default_factory=lambda: _str("FFMPEG_PATH", "ffmpeg"))
    ytdlp_cookies_from_browser: str = field(default_factory=lambda: _str("YTDLP_COOKIES_FROM_BROWSER"))
    # YOUTUBE_COOKIES_PATH: same setting name as the old cloudaimarket.com transcribe service.
    ytdlp_cookies_file: str = field(default_factory=lambda: _str("YTDLP_COOKIES_FILE") or _str("YOUTUBE_COOKIES_PATH"))

    @property
    def speech_uses_entra(self) -> bool:
        return bool(self.speech_endpoint and not self.speech_key)

    @property
    def mock(self) -> bool:
        """Mock speech engine when forced, or when Azure Speech is not configured."""
        configured = bool(self.speech_endpoint or (self.speech_key and self.speech_region))
        return self.force_mock or not configured

    @property
    def agents_enabled(self) -> bool:
        return bool(self.foundry_project_endpoint and self.ai_editor)


settings = Settings()
