from app.agents import FoundryAgents, run_briefing
from app.config import settings
from tests.fakes import FakeFoundryClient


async def test_briefing_structured_output():
    agents = FoundryAgents(client=FakeFoundryClient())
    b = await run_briefing(agents, title="Press briefing", channel="White House", description="d" * 5000,
                           tags=["tariffs"], source_lang="en", targets=["ko", "ja"])
    assert b.topic.startswith("White House") and b.glossary[0].term == "Leavitt"
    assert [t.lang for t in b.glossary[0].translations] == ["ko", "ja"]
    sent = agents.client.calls[-1]["payload"]
    assert len(sent["description"]) == 2000          # metadata is truncated before sending


async def test_editor_corrects_and_remembers_context():
    client = FakeFoundryClient()
    agents = FoundryAgents(client=client)
    b = await run_briefing(agents, title="t", channel=None, description=None, tags=[], source_lang="en", targets=["ko"])
    editor = agents.editor("en", ["ko"])
    editor.set_briefing(b)

    src, tr, changed = await editor.edit("Levitt said hello.", {"ko": "레빗이 안녕이라고 했다."})
    assert changed and src == "Leavitt said hello." and tr == {"ko": "레빗이 안녕이라고 했다. ✓"}

    await editor.edit("Next sentence.", {"ko": "다음 문장."})
    instructions = client.calls[-1]["instructions"]
    assert "subtitle editor" in instructions                  # agent instructions
    assert "Leavitt (press secretary)" in instructions         # briefing glossary via ContextProvider
    assert "Leavitt said hello." in instructions               # rolling memory: corrected previous line


async def test_editor_polishes_a_paragraph_in_one_call():
    client = FakeFoundryClient()
    editor = FoundryAgents(client=client).editor("en", ["ko"])
    out = await editor.edit_paragraph([("Levitt spoke.", {"ko": "레빗이 말했다."}), ("Then left.", {"ko": "떠났다."})],
                                      reference="Leavitt spoke. Then left.")
    assert [o[0] for o in out] == ["Leavitt spoke.", "Then left."] and all(o[2] for o in out)
    assert len(client.calls) == 1                               # one call for the whole paragraph
    sent = client.calls[0]["payload"]
    assert [s["id"] for s in sent["sentences"]] == [0, 1] and sent["reference_captions"].startswith("Leavitt")
    assert "word for word" in client.calls[0]["instructions"]


async def test_editor_falls_back_on_error():
    editor = FoundryAgents(client=FakeFoundryClient(fail=True)).editor("en", ["ko"])
    assert await editor.edit("a", {"ko": "가"}) == ("a", {"ko": "가"}, False)


async def test_editor_times_out_without_blocking(monkeypatch):
    monkeypatch.setattr(settings, "ai_editor_timeout", 0.05)
    slow = FoundryAgents(client=FakeFoundryClient(delay=1)).editor("en", ["ko"])
    assert await slow.edit("b", {"ko": "나"}) == ("b", {"ko": "나"}, False)
    assert "b => 나" in slow.memory.recent                      # still remembered as context


async def test_editor_circuit_breaker_pauses_after_repeated_failures():
    client = FakeFoundryClient(fail=True)
    editor = FoundryAgents(client=client).editor("en", ["ko"])
    for i in range(5):
        await editor.edit(f"s{i}", {"ko": "x"})
    assert len(client.calls) == 3          # paused after 3 failures: no more calls to the dead service
    assert list(editor.memory.recent)[-1] == "s4 => x"


def test_editor_and_photo_prompts_ask_for_natural_speech():
    from app.agents import DESCRIBE_INSTRUCTIONS, EDITOR_INSTRUCTIONS

    # Viewers found -습니다 subtitles stiff: natural spoken style, friendly polite -요 in Korean.
    assert "해요체" in EDITOR_INSTRUCTIONS and "not the stiff -습니다" in EDITOR_INSTRUCTIONS
    assert "반말" in EDITOR_INSTRUCTIONS                     # still polite
    assert "-습니다 endings" not in DESCRIBE_INSTRUCTIONS and "-요 endings" in DESCRIBE_INSTRUCTIONS
