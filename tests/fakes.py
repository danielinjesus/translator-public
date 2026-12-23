"""A fake Foundry chat client: exercises the real Agent Framework Agent/ContextProvider/structured-output path."""
import asyncio
import json

from agent_framework import BaseChatClient, ChatResponse, Message


class FakeFoundryClient(BaseChatClient):
    def __init__(self, delay: float = 0.0, fail: bool = False, refuse: bool = False):
        super().__init__()
        self.calls: list[dict] = []
        self.delay = delay
        self.fail = fail
        self.refuse = refuse  # model refusal / empty reply: no exception, just no content

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):
        instructions = options.get("instructions", "")
        try:
            payload = json.loads(messages[-1].text)
        except ValueError:   # a plain-text request (e.g. "Describe this photo.")
            payload = {"text": messages[-1].text}
        self.calls.append({"instructions": instructions, "payload": payload})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("429 Too Many Requests")
        if self.refuse:
            return ChatResponse(messages=[Message(role="assistant", contents=[""])])
        if "describe a photo" in instructions.lower():
            return ChatResponse(messages=[Message(role="assistant", contents=["A red mug on a desk."])])
        if "live interpreters" in instructions:
            body = {
                "topic": "White House press briefing on tariffs",
                "speakers": ["Karoline Leavitt"],
                "glossary": [{"term": "Leavitt", "note": "press secretary",
                              "translations": [{"lang": t, "text": f"레빗[{t}]"} for t in payload["target_languages"]]}],
                "phrase_hints": ["tariffs", "Leavitt"],
            }
        else:  # subtitle editor: one paragraph
            body = {"sentences": [{
                "id": s["id"],
                "source": s["asr_sentence"].replace("Levitt", "Leavitt"),
                "translations": [{"lang": t["lang"], "text": t["text"] + " ✓"} for t in s["machine_translations"]]
                # a target with no machine translation (added mid-run) gets one too, as the prompt asks
                + [{"lang": c, "text": f"[{c}] {s['asr_sentence']}"} for c in payload["target_languages"]
                   if c not in {t["lang"] for t in s["machine_translations"]}]
                + [{"lang": "xx", "text": "ignored: not a requested target"}],
            } for s in payload["sentences"]]}
        return ChatResponse(messages=[Message(role="assistant", contents=[json.dumps(body, ensure_ascii=False)])])
