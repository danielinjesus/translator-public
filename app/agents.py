"""AI agents built with Microsoft Agent Framework on a Microsoft Foundry model.

Two agents share one FoundryChatClient (one Foundry project + model deployment):

* Briefing agent: runs once at start. It reads the video metadata and returns a
  structured briefing (topic, speakers, glossary with per-language translations,
  phrase hints). The phrase hints go to Azure Speech's phrase list to improve recognition.
* Subtitle editor agent: runs once per *paragraph* (a few final sentences). It reads the whole
  paragraph, the briefing, the video's own captions for that moment (VOD) and a rolling window
  of earlier subtitles (ContextProvider = short-term memory), then returns each sentence
  corrected and translated meaning-for-meaning, so the paragraph reads seamlessly.

Real-time design: the viewer gets Azure Speech's translation immediately (provisional);
the editor's result replaces it ~1 s later. If the editor is slow or fails, the
provisional text simply stays, so the agent can never stall the live captions.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from datetime import date

from pydantic import BaseModel, Field

from .config import settings

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ schemas
# Lists of objects instead of dicts keep the JSON schema valid for strict structured outputs.
class LangText(BaseModel):
    lang: str = Field(description="Language code exactly as given, e.g. 'ko', 'zh-Hans'")
    text: str


class GlossaryEntry(BaseModel):
    term: str = Field(description="Term as spoken in the source language")
    note: str = Field(description="Very short explanation (who/what)")
    translations: list[LangText]


class Briefing(BaseModel):
    topic: str = Field(description="One sentence describing what the video is about")
    speakers: list[str] = Field(description="Likely speakers / people mentioned, full names")
    glossary: list[GlossaryEntry] = Field(description="Up to 25 names, places, organisations, jargon")
    phrase_hints: list[str] = Field(description="Up to 50 words/phrases likely to be spoken, for speech recognition")


class EditedSentence(BaseModel):
    id: int = Field(description="The id given in the input")
    source: str = Field(description="Corrected transcript of this sentence in the source language")
    translations: list[LangText] = Field(description="One entry per requested target language")


class EditedParagraph(BaseModel):
    sentences: list[EditedSentence] = Field(description="Exactly one item per input sentence, same ids, same order")


BRIEFING_INSTRUCTIONS = """\
You prepare live interpreters before a broadcast starts.
If you can search the web, first look up the latest information on this video's subject, people and
events (today's date is given), so names, roles and terms are current.
Then, from the metadata, the search results and the video's own captions (when given), infer the topic,
the likely speakers and the vocabulary that will be spoken: people, places, organisations, product
names, acronyms and domain jargon.
For each glossary term give the established translation in every requested language
(use the official/common spelling, e.g. Korean media transliterations).
Only include terms that plausibly appear. Keep notes short and factual. Give a person's role as of
today only when a search result confirms it; otherwise keep the note neutral ("U.S. politician"),
because your own knowledge may be out of date.
"""

EDITOR_INSTRUCTIONS = """\
You are the subtitle editor and interpreter for a broadcast. You receive one PARAGRAPH: a few
consecutive sentences recognised by speech-to-text, each with an id and rough machine translations,
and, when available, the video's own captions for the same moment as a reference.
Read the whole paragraph first, then return every sentence corrected and translated.
Rules:
- Translate meaning for meaning, never word for word. The paragraph must read as one seamless piece in
  each target language, the way a professional interpreter would say it, and continue naturally from
  the earlier subtitles. The machine translations are only a rough draft.
- Return exactly one item per input id, in the same order. Each item stays with its own audio: you may
  move a few words to a neighbouring item when the target language needs another word order, but never
  merge, drop or reorder items.
- Fix speech-recognition errors (misheard names, homophones, wrong terms) using the reference captions,
  the briefing, the glossary and the context. Prefer the reference captions' wording when they clearly
  match what was said.
- Never add information that was not spoken; never summarise or drop content. Keep numbers, dates and
  quotes exact. Concise subtitle style; use glossary spellings.
- Sound like a skilled native interpreter talking to the viewer, not like a written report: the
  words and sentence rhythm a native speaker would actually say, warm and easy to follow when heard.
  Prefer short, clear sentences and everyday wording over stiff, literal or bureaucratic phrasing;
  keep the speaker's tone and personality (a joke stays a joke). Drop verbal filler (um, you know)
  but never meaning.
- Keep one natural register for the whole broadcast in each target language. Korean: friendly
  polite -요 endings (해요체) by default, also for news and talks; not the stiff -습니다/-ㅂ니다,
  never 반말 or plain -다. Japanese: natural です/ます. Do not switch register between sentences.
- Give a translation for every requested target language code in every item.
"""


def _briefing_text(briefing: Briefing | None) -> str:
    if not briefing:
        return ""
    lines = [f"Topic: {briefing.topic}"]
    if briefing.speakers:
        lines.append("Speakers: " + ", ".join(briefing.speakers))
    for g in briefing.glossary:
        tr = "; ".join(f"{t.lang}={t.text}" for t in g.translations)
        lines.append(f"- {g.term} ({g.note}) -> {tr}")
    return "\n".join(lines)


def make_rolling_context_provider(window: int = 8):
    """Build the ContextProvider lazily so importing this module never needs agent_framework."""
    from agent_framework import ContextProvider

    class RollingTranscriptProvider(ContextProvider):
        """Short-term memory: injects the briefing + the last N subtitles before every run.

        The editor runs *stateless* (no growing chat history); this provider is the only memory,
        which keeps every call small, fast and cheap no matter how long the stream lasts.
        """

        def __init__(self) -> None:
            super().__init__("rolling-transcript")
            self.briefing: Briefing | None = None
            self.recent: deque[str] = deque(maxlen=window)

        def remember(self, sentence: str) -> None:
            if sentence:
                self.recent.append(sentence)

        async def before_run(self, *, agent, session, context, state) -> None:
            parts = []
            if self.briefing:
                parts.append("## Briefing\n" + _briefing_text(self.briefing))
            if self.recent:
                parts.append("## Earlier subtitles (oldest first; source => translation)\n" + "\n".join(self.recent))
            if parts:
                context.extend_instructions(self.source_id, "\n\n".join(parts))

    return RollingTranscriptProvider()


# ------------------------------------------------------------------ client
class FoundryAgents:
    """Owns the FoundryChatClients (briefing/photo and the subtitle editor). Create it inside the running event loop."""

    def __init__(self, client=None, editor_client=None):
        if client is None:
            from agent_framework.foundry import FoundryChatClient
            from azure.identity.aio import DefaultAzureCredential

            # Keyless: DefaultAzureCredential picks up `az login` locally or a managed identity in Azure.
            # Needs the "Azure AI User" role on the Foundry project.
            self._credential = DefaultAzureCredential()
            client = FoundryChatClient(project_endpoint=settings.foundry_project_endpoint,
                                       model=settings.foundry_model, credential=self._credential)
            if editor_client is None and settings.editor_model and settings.editor_model != settings.foundry_model:
                editor_client = FoundryChatClient(project_endpoint=settings.foundry_project_endpoint,
                                                  model=settings.editor_model, credential=self._credential)
        else:
            self._credential = None
        self.client = client
        self.editor_client = editor_client or client

    def briefing_agent(self):
        from agent_framework import Agent

        # Web search (the Foundry Web Search tool, backed by Bing and run by the Foundry project) makes the briefing current:
        # today's names, roles and events instead of the model's training data.
        tools = ([self.client.get_web_search_tool()]
                 if settings.ai_web_search and hasattr(self.client, "get_web_search_tool") else [])
        return Agent(client=self.client, name="BriefingAgent", instructions=BRIEFING_INSTRUCTIONS,
                     tools=tools, default_options={"response_format": Briefing})

    def editor(self, source_lang: str, targets: list[str]) -> "SubtitleEditor":
        return SubtitleEditor(self.editor_client, source_lang, targets)

    async def warm_up(self) -> None:
        """Fetch the first Entra ID token at startup.

        The first token is slow: DefaultAzureCredential probes for a managed identity, then asks
        the Azure CLI (~4-5 s locally). Doing it here means the first viewer's briefing doesn't
        spend its time budget on sign-in; the credential remembers which source worked.
        """
        if self._credential is None:
            return
        try:
            await self._credential.get_token("https://ai.azure.com/.default")
        except Exception as e:  # sign-in problems show up again, with context, on the first real call
            log.warning("Foundry sign-in warm-up failed: %s", e)

    async def close(self) -> None:
        if self._credential is not None:
            await self._credential.close()


async def run_briefing(agents: FoundryAgents, *, title: str, channel: str | None, description: str | None,
                       tags: list[str], source_lang: str, targets: list[str], captions: str = "") -> Briefing:
    payload = {
        "today": date.today().isoformat(),
        "title": title, "channel": channel, "tags": tags[:20],
        "description": (description or "")[:2000],
        "source_language": source_lang, "target_languages": targets,
    }
    if captions:  # the video's own captions: the script that will actually be spoken
        payload["captions_excerpt"] = captions[:4000]
    response = await agents.briefing_agent().run(json.dumps(payload, ensure_ascii=False))
    if response.value is None:  # refusal / empty reply: Agent Framework returns None instead of raising
        raise RuntimeError("briefing agent returned no structured result")
    return response.value


DESCRIBE_INSTRUCTIONS = """\
You describe a photo for someone who is pointing a phone at it and will hear your answer read aloud.
Answer in {language}, in 2 to 4 short sentences: what it is, the important details, and any text you
can read in it (quote it). Say only what you can see; if something is unclear, say so. No lists, no
markdown. Sound natural, like a person talking; in Korean use friendly polite -요 endings.
"""


async def describe_image(agents: FoundryAgents, image: bytes, media_type: str, language: str) -> str:
    """A short spoken-style description of a photo on the same Foundry project."""
    from agent_framework import Agent, Content, Message

    agent = Agent(client=agents.client, name="PhotoDescriber", instructions=DESCRIBE_INSTRUCTIONS.format(language=language))
    response = await agent.run(Message(role="user", contents=[
        Content.from_text("Describe this photo."), Content.from_data(data=image, media_type=media_type)]))
    text = (response.text or "").strip()
    if not text:
        raise RuntimeError("no description came back")
    return text


class SubtitleEditor:
    FAILURES_TO_PAUSE = 3
    PAUSE_SECONDS = 60

    def __init__(self, client, source_lang: str, targets: list[str]):
        from agent_framework import Agent

        self.source_lang = source_lang
        self.targets = targets
        self.memory = make_rolling_context_provider()
        self._failures = 0
        self._paused_until = 0.0
        self._agent = Agent(client=client, name="SubtitleEditorAgent", instructions=EDITOR_INSTRUCTIONS,
                            context_providers=[self.memory],
                            default_options={"response_format": EditedParagraph})

    def set_briefing(self, briefing: Briefing | None) -> None:
        self.memory.briefing = briefing

    def _remember(self, items: list[tuple[str, dict[str, str]]]) -> None:
        for source, translations in items:
            main = next((translations[t] for t in self.targets if translations.get(t)), "")
            self.memory.remember(f"{source} => {main}" if main else source)

    async def edit_paragraph(self, items: list[tuple[str, dict[str, str]]],
                             reference: str = "") -> list[tuple[str, dict[str, str], bool]]:
        """items: (recognised sentence, machine translations) in order. Returns one
        (source, translations, changed) per item. Falls back to the input on any problem."""
        unchanged = [(s, t, False) for s, t in items]
        loop = asyncio.get_running_loop()
        if loop.time() < self._paused_until:   # circuit breaker: service is failing, keep live text
            self._remember(items)
            return unchanged
        payload = {
            "source_language": self.source_lang,
            "target_languages": self.targets,
            "sentences": [{"id": i, "asr_sentence": s,
                           "machine_translations": [{"lang": k, "text": v} for k, v in t.items() if k in self.targets]}
                          for i, (s, t) in enumerate(items)],
        }
        if reference:
            payload["reference_captions"] = reference[:3000]
        try:
            response = await asyncio.wait_for(
                self._agent.run(json.dumps(payload, ensure_ascii=False)), settings.ai_editor_timeout)
            result: EditedParagraph | None = response.value
            if result is None:  # refusal / empty reply
                raise RuntimeError("editor agent returned no structured result")
        except Exception as exc:  # noqa: BLE001 - timeouts, throttling, schema errors: keep live text
            self._failures += 1
            if self._failures >= self.FAILURES_TO_PAUSE:
                self._paused_until = loop.time() + self.PAUSE_SECONDS
                log.warning("editor paused for %ss after %d failures: %s", self.PAUSE_SECONDS, self._failures, exc)
                self._failures = 0
            else:
                log.info("editor skipped: %s", exc or type(exc).__name__)
            self._remember(items)
            return unchanged
        self._failures = 0

        by_id = {item.id: item for item in result.sentences}
        out = []
        for i, (source, translations) in enumerate(items):
            got = by_id.get(i)
            if got is None:
                out.append((source, translations, False))
                continue
            refined = dict(translations)
            for t in got.translations:
                if t.lang in self.targets and t.text.strip():
                    refined[t.lang] = t.text.strip()
            corrected = got.source.strip() or source
            out.append((corrected, refined, corrected != source or refined != translations))
        self._remember([(s, t) for s, t, _ in out])
        return out

    async def edit(self, source: str, translations: dict[str, str]) -> tuple[str, dict[str, str], bool]:
        """One sentence on its own (a paragraph of one)."""
        return (await self.edit_paragraph([(source, translations)]))[0]
