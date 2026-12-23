"""Speech engine: streaming recognition + translation (Azure Speech in Foundry Tools).

Azure engines wrap the Speech SDK (Azure Speech in Foundry Tools).
The mock engine produces believable fake output so the whole app runs without Azure.
SDK callbacks fire on SDK threads; engines forward plain dicts through `emit`.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Callable, Protocol

from .config import AUTO_DETECT_LOCALES, AUTO_LOCALE, SOURCE_LOCALES, settings

log = logging.getLogger(__name__)

Emit = Callable[[dict], None]
TICKS_PER_SEC = 10_000_000  # SDK offsets are in 100 ns ticks


class TranslationEngine(Protocol):
    def start(self) -> None: ...
    def write(self, pcm: bytes) -> None: ...
    def end_of_audio(self) -> None: ...
    def stop(self) -> None: ...
    def set_targets(self, targets: list[str]) -> None: ...


def custom_model_for(locale: str) -> str:
    """Custom Speech endpoint id to use for this spoken language, or "" for the base model."""
    if settings.speech_custom_endpoint_id and locale == settings.speech_custom_locale:
        return settings.speech_custom_endpoint_id
    return ""


COMMON_WORDS = set("""
a an and are as at be become better best by can do does for from get go have help how i if in into is it its
make more my new no not of on or our out so than that the their them then there these this to up us was we
what when where which who why will with you your about after all also any back because before but could day
did each even first good great just know like live look most much need now one only over people right see
should some take tell think time two very way well work would year full video today official episode
part watch top
""".split())


def hint_phrases(title: str, limit: int = 30) -> list[str]:
    """Names and acronyms from the video title, used as recognition hints.

    Common words are never hints: "To" as a hint shows up capitalised mid-sentence
    ("To have it in US is To Dr. Action"). A title-case title capitalises every word, so a lone
    capitalised word there proves nothing; only runs of two or more ("Kat Cole", "Sky News") are
    kept, as one phrase. Acronyms (TED) and mixed-case brands (OpenAI, ChatGPT) always count.
    """
    tokens = re.findall(r"[^\W\d_][\w'’.-]*|[^\s\w]+|\d+", title or "")
    caps = [t for t in tokens if t[0].isalpha()]
    title_case = len(caps) >= 3 and sum(t[0].isupper() for t in caps) >= 0.6 * len(caps)
    keep: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if len(run) >= 2 or (run and not title_case):
            keep.append(" ".join(run))
        run.clear()

    for tok in tokens:
        word = tok.strip(".’'")
        if not word or not word[0].isalpha():
            flush()
            continue
        acronym = len(word) >= 2 and word.isupper()
        brand = any(c.isupper() for c in word[1:])
        if acronym or brand:
            flush()
            keep.append(word.removesuffix("’s").removesuffix("'s"))
        elif word[0].isupper() and len(word) > 1 and word.lower() not in COMMON_WORDS:
            run.append(word)
        else:
            flush()
    flush()
    return list(dict.fromkeys(keep))[:limit]


# ======================================================================= Azure
_credential = None


def speech_auth_kwargs() -> dict:
    """Speech SDK auth: Entra ID (keyless) on a Foundry endpoint, else key + endpoint/region."""
    global _credential
    if settings.speech_uses_entra:
        if _credential is None:
            from azure.identity import DefaultAzureCredential  # needs the "Cognitive Services Speech User" role
            _credential = DefaultAzureCredential()
        return {"token_credential": _credential, "endpoint": settings.speech_endpoint}
    if settings.speech_endpoint:
        return {"subscription": settings.speech_key, "endpoint": settings.speech_endpoint}
    return {"subscription": settings.speech_key, "region": settings.speech_region}


class AzureTranslationEngine:
    def __init__(self, source_locale: str, targets: list[str], emit: Emit, phrases: list[str] = (),
                 live: bool = False):
        import azure.cognitiveservices.speech as speechsdk

        self._sdk = speechsdk
        self._emit = emit
        cfg = speechsdk.translation.SpeechTranslationConfig(**speech_auth_kwargs())
        self._auto = source_locale == AUTO_LOCALE
        auto_cfg = None
        if self._auto:
            # Language identification: Azure picks one of our languages per sentence (continuous LID,
            # up to 10 candidates). The recognition language is required but ignored in this mode.
            cfg.speech_recognition_language = "en-US"
            cfg.set_property(speechsdk.PropertyId.SpeechServiceConnection_LanguageIdMode, "Continuous")
            auto_cfg = speechsdk.languageconfig.AutoDetectSourceLanguageConfig(languages=AUTO_DETECT_LOCALES)
        else:
            cfg.speech_recognition_language = source_locale
            if custom := custom_model_for(source_locale):
                cfg.endpoint_id = custom
        for code in targets:
            cfg.add_target_language(code)
        self._targets = list(targets)
        # Sentence-shaped segments instead of "walls of text" during continuous speech. Live news
        # anchors rarely pause, so live input is cut by time (measured on i24NEWS Hebrew: first
        # subtitle 18.5 s late with semantic, 2-12 s with time).
        strategy = settings.segmentation
        if strategy == "auto":
            strategy = "time" if live else "semantic"
        if strategy == "time":
            cfg.set_property(speechsdk.PropertyId.Speech_SegmentationStrategy, "Time")
            cfg.set_property(speechsdk.PropertyId.Speech_SegmentationSilenceTimeoutMs,
                             str(min(max(settings.segment_silence_ms, 100), 5000)))
            cfg.set_property(speechsdk.PropertyId.Speech_SegmentationMaximumTimeMs,
                             str(min(max(settings.segment_max_ms, 20000), 70000)))
        else:
            cfg.set_property(speechsdk.PropertyId.Speech_SegmentationStrategy, "Semantic")
        # Fewer flickering rewrites in interim translations.
        cfg.set_property(speechsdk.PropertyId.SpeechServiceResponse_TranslationRequestStablePartialResult, "true")

        self._stream = speechsdk.audio.PushAudioInputStream()  # default: 16 kHz, 16-bit, mono PCM
        audio_cfg = speechsdk.audio.AudioConfig(stream=self._stream)
        if auto_cfg is not None:
            self._rec = speechsdk.translation.TranslationRecognizer(
                translation_config=cfg, audio_config=audio_cfg, auto_detect_source_language_config=auto_cfg)
        else:
            self._rec = speechsdk.translation.TranslationRecognizer(translation_config=cfg, audio_config=audio_cfg)

        if phrases:
            plist = speechsdk.PhraseListGrammar.from_recognizer(self._rec)
            for p in phrases:
                plist.addPhrase(p)

        self._rec.recognizing.connect(lambda e: self._on_result("partial", e))
        self._rec.recognized.connect(lambda e: self._on_result("final", e))
        self._rec.canceled.connect(self._on_canceled)
        self._rec.session_stopped.connect(lambda e: emit({"type": "stopped"}))
        self._closed = False

    def set_targets(self, targets: list[str]) -> None:
        """Change the translation languages while recognition runs (the Speech SDK allows it)."""
        for code in [c for c in targets if c not in self._targets]:
            self._rec.add_target_language(code)
        for code in [c for c in self._targets if c not in targets]:
            self._rec.remove_target_language(code)
        self._targets = list(targets)

    def _on_result(self, kind: str, evt) -> None:
        r = evt.result
        reasons = self._sdk.ResultReason
        if kind == "final" and r.reason not in (reasons.TranslatedSpeech, reasons.RecognizedSpeech):
            return
        if not r.text:
            return
        event = {"type": kind, "offset": r.offset / TICKS_PER_SEC, "duration": r.duration / TICKS_PER_SEC,
                 "source": r.text, "translations": dict(r.translations)}
        if self._auto:
            detected = r.properties.get(self._sdk.PropertyId.SpeechServiceConnection_AutoDetectSourceLanguageResult, "")
            if lang := SOURCE_LOCALES.get(detected):
                event["lang"] = lang
        self._emit(event)

    def _on_canceled(self, evt) -> None:
        if evt.reason == self._sdk.CancellationReason.Error:
            self._emit({"type": "error", "message": f"Azure Speech: {evt.error_details}"})
        self._emit({"type": "stopped"})

    def start(self) -> None:
        self._rec.start_continuous_recognition_async().get()

    def write(self, pcm: bytes) -> None:
        if not self._closed:
            self._stream.write(pcm)

    def end_of_audio(self) -> None:
        if not self._closed:
            self._closed = True
            self._stream.close()  # recognizer flushes and then fires session_stopped

    def stop(self) -> None:
        self.end_of_audio()
        try:
            self._rec.stop_continuous_recognition_async().get()
        except Exception:  # noqa: BLE001 - already stopped / torn down
            log.debug("recognizer stop failed", exc_info=True)


# ======================================================================= Mock
MOCK_SCRIPT = [
    {"en": "Good evening and welcome to the broadcast.", "ko": "안녕하세요, 방송에 오신 것을 환영합니다.",
     "ja": "こんばんは、放送へようこそ。", "zh-Hans": "晚上好，欢迎收看本节目。", "es": "Buenas noches y bienvenidos a la emisión.",
     "fr": "Bonsoir et bienvenue dans cette émission.", "de": "Guten Abend und willkommen zur Sendung.",
     "vi": "Chào buổi tối và chào mừng quý vị đến với chương trình."},
    {"en": "Tonight we are covering the latest news from around the world.", "ko": "오늘 밤에는 전 세계의 최신 소식을 전해 드립니다.",
     "ja": "今夜は世界中の最新ニュースをお伝えします。", "zh-Hans": "今晚我们将报道来自世界各地的最新消息。",
     "es": "Esta noche cubrimos las últimas noticias de todo el mundo.", "fr": "Ce soir, nous couvrons les dernières nouvelles du monde entier.",
     "de": "Heute Abend berichten wir über die neuesten Nachrichten aus aller Welt.", "vi": "Tối nay chúng tôi đưa tin mới nhất từ khắp nơi trên thế giới."},
    {"en": "This is a mock transcript because no Azure key is configured.", "ko": "Azure 키가 설정되지 않아 모의 자막을 표시합니다.",
     "ja": "Azureキーが設定されていないため、模擬字幕を表示しています。", "zh-Hans": "由于未配置 Azure 密钥，这是模拟字幕。",
     "es": "Esta es una transcripción simulada porque no hay clave de Azure.", "fr": "Ceci est une transcription simulée, faute de clé Azure.",
     "de": "Dies ist ein simuliertes Transkript, da kein Azure-Schlüssel konfiguriert ist.", "vi": "Đây là phụ đề mô phỏng vì chưa cấu hình khóa Azure."},
]


class MockTranslationEngine:
    """Emits one scripted sentence per `seconds_per_line` of audio actually received."""

    def __init__(self, source_lang: str, targets: list[str], emit: Emit, seconds_per_line: float = 3.0):
        self._source_lang = source_lang
        self._targets = list(targets)
        self._emit = emit
        self._bytes_per_line = int(seconds_per_line * 16_000 * 2)
        self._received = 0
        self._line = 0
        self._lock = threading.Lock()

    def set_targets(self, targets: list[str]) -> None:
        self._targets = list(targets)

    def _payload(self, kind: str, fraction: float = 1.0) -> dict:
        row = MOCK_SCRIPT[self._line % len(MOCK_SCRIPT)]
        cut = lambda s: s if fraction >= 1 else s[: max(1, int(len(s) * fraction))]  # noqa: E731
        return {"type": kind, "offset": self._line * self._bytes_per_line / 32_000,
                "duration": self._bytes_per_line / 32_000,
                "source": cut(row.get(self._source_lang, row["en"])),
                **({"lang": "en"} if self._source_lang == AUTO_LOCALE else {}),
                "translations": {c: cut(row.get(c, row["en"])) for c in self._targets}}

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        with self._lock:
            before = self._received % self._bytes_per_line
            self._received += len(pcm)
            progress = self._received % self._bytes_per_line
            if progress < before:  # crossed a line boundary
                self._emit(self._payload("final"))
                self._line += 1
            elif int(before * 4 / self._bytes_per_line) != int(progress * 4 / self._bytes_per_line):
                self._emit(self._payload("partial", progress / self._bytes_per_line))

    def end_of_audio(self) -> None:
        self._emit({"type": "stopped"})

    def stop(self) -> None:
        pass


# ======================================================================= factory
def create_engine(source_locale: str, source_lang: str, targets: list[str], emit: Emit,
                  phrases: list[str] = (), live: bool = False) -> TranslationEngine:
    if settings.mock:
        return MockTranslationEngine(source_lang, targets, emit)
    return AzureTranslationEngine(source_locale, targets, emit, list(phrases), live=live)

