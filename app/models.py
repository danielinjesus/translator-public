"""Request / message schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import AUTO_LOCALE, AUTO_VOICE, LANGUAGES, SOURCE_LOCALES, VOICES, settings


class AnalyzeRequest(BaseModel):
    source: str = Field(min_length=1, max_length=2048)


class SourceInfo(BaseModel):
    kind: Literal["live", "vod", "file", "capture"]   # capture = a tab / screen shared by the browser
    source: str
    title: str
    duration: float | None = None
    channel: str | None = None
    video_id: str | None = None      # YouTube id for the embed player
    media_url: str | None = None     # local file served by this app
    language: str | None = None      # spoken language from the metadata, if we support it
    spoken: str | None = None        # raw metadata language tag (shown when unsupported)
    # Used server-side by the briefing agent only; not sent to the browser.
    description: str | None = Field(default=None, exclude=True)
    tags: list[str] = Field(default_factory=list, exclude=True)
    caption_url: str | None = Field(default=None, exclude=True)   # the video's own captions (json3)


class DescribeRequest(BaseModel):
    """A photo from the phone camera (downscaled by the browser), base64 encoded."""
    image_b64: str = Field(min_length=100, max_length=6_000_000)
    media_type: Literal["image/jpeg", "image/png", "image/webp"] = "image/jpeg"
    lang: str = "en"

    @field_validator("lang")
    @classmethod
    def _known_lang(cls, v: str) -> str:
        if v not in LANGUAGES:
            raise ValueError(f"unsupported language: {v}")
        return v

    def image_bytes(self) -> bytes:
        import base64
        return base64.b64decode(self.image_b64, validate=True)


class StartConfig(BaseModel):
    source: str = Field(min_length=1, max_length=2048)
    source_locale: str = AUTO_LOCALE
    subtitles: list[str] = Field(default_factory=list)
    dubbing: str | None = None
    voice: str = AUTO_VOICE   # dubbing voice: "auto" or one of config.VOICES

    @field_validator("source_locale")
    @classmethod
    def _known_locale(cls, v: str) -> str:
        if v != AUTO_LOCALE and v not in SOURCE_LOCALES:
            raise ValueError(f"unsupported source locale: {v}")
        return v

    @field_validator("subtitles")
    @classmethod
    def _valid_subtitles(cls, v: list[str]) -> list[str]:
        v = list(dict.fromkeys(v))  # de-duplicate, keep order
        if len(v) > settings.max_subtitles:
            raise ValueError(f"at most {settings.max_subtitles} subtitle languages")
        unknown = [c for c in v if c not in LANGUAGES]
        if unknown:
            raise ValueError(f"unsupported subtitle language(s): {unknown}")
        return v

    @field_validator("dubbing")
    @classmethod
    def _valid_dubbing(cls, v: str | None) -> str | None:
        if v in (None, "", "none"):
            return None
        if v not in LANGUAGES:
            raise ValueError(f"unsupported dubbing language: {v}")
        return v

    @field_validator("voice")
    @classmethod
    def _valid_voice(cls, v: str) -> str:
        if v != AUTO_VOICE and v not in VOICES:
            raise ValueError(f"unsupported voice: {v}")
        return v

    @model_validator(mode="after")
    def _needs_output(self) -> "StartConfig":
        if not self.subtitles and not self.dubbing:
            raise ValueError("select at least one subtitle or a dubbing language")
        return self

    @property
    def source_lang(self) -> str:
        """Our code for the spoken language, or "auto" when Azure Speech identifies it per sentence."""
        return SOURCE_LOCALES.get(self.source_locale, AUTO_LOCALE)

    @property
    def target_languages(self) -> list[str]:
        """Languages the translator must produce (source language is passed through)."""
        wanted = [*self.subtitles, *([self.dubbing] if self.dubbing else [])]
        return [c for c in dict.fromkeys(wanted) if c != self.source_lang]
