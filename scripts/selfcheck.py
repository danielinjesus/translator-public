"""Check every external dependency with tiny real calls, then print what to fix.

    python -m scripts.selfcheck                       # uses a default YouTube video
    python -m scripts.selfcheck https://youtu.be/...  # or your own link

Costs: a few characters of TTS per configured provider and one short model call.
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time

from app.config import settings

DEFAULT_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"  # "Me at the zoo", 19 s
OK, FAIL, SKIP = "✅", "❌", "➖"
results: list[tuple[str, str, str]] = []


def report(status: str, name: str, detail: str = "") -> None:
    results.append((status, name, detail))
    print(f"{status} {name}" + (f" — {detail}" if detail else ""), flush=True)


def check_ffmpeg() -> None:
    path = shutil.which(settings.ffmpeg_path)
    if not path:
        report(FAIL, "ffmpeg", "not found. Windows: `winget install Gyan.FFmpeg`, then reopen the terminal")
        return
    ver = subprocess.run([path, "-version"], capture_output=True, text=True).stdout.split("\n")[0]
    report(OK, "ffmpeg", ver)


def check_youtube(url: str) -> None:
    from app.sources import SourceError, probe

    try:
        t0 = time.time()
        info = probe(url)
        report(OK, "YouTube metadata (yt-dlp)", f"{info.kind}: {info.title!r} in {time.time() - t0:.1f}s")
    except SourceError as exc:
        report(FAIL, "YouTube metadata (yt-dlp)", f"{exc}. Also try `pip install -U yt-dlp`")
        return
    # Pull ~3 s of real audio through the same pipeline the app uses.
    from app.sources import ffmpeg_cmd, ytdlp_cmd

    yt = subprocess.Popen(ytdlp_cmd(url), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ff = subprocess.Popen(ffmpeg_cmd("pipe:0", realtime=False), stdin=yt.stdout,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    yt.stdout.close()
    data = ff.stdout.read(16_000 * 2 * 3)
    for p in (ff, yt):
        p.kill()
    if len(data) >= 16_000 * 2:
        report(OK, "YouTube audio stream", f"{len(data) / 32000:.1f}s of PCM received")
    else:
        err = yt.stderr.read().decode(errors="replace")[-300:]
        report(FAIL, "YouTube audio stream", err or "no audio (bot detection? set YTDLP_COOKIES_FROM_BROWSER)")


def check_speech() -> None:
    if settings.mock:
        report(SKIP, "Azure Speech (Foundry)", "not configured: app runs in MOCK mode (set SPEECH_ENDPOINT)")
        return
    try:
        import azure.cognitiveservices.speech as speechsdk

        from app.engine import speech_auth_kwargs

        cfg = speechsdk.SpeechConfig(**speech_auth_kwargs())
        synth = speechsdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
        r = synth.speak_text_async("Hello").get()
        if r.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
            auth = "Entra ID" if settings.speech_uses_entra else "key"
            report(OK, "Azure Speech (Foundry)", f"auth via {auth}, {len(r.audio_data)} bytes of audio")
        else:
            d = r.cancellation_details
            hint = (" — with Entra ID assign yourself 'Cognitive Services Speech User' on the resource and run `az login`"
                    if settings.speech_uses_entra else "")
            report(FAIL, "Azure Speech (Foundry)", f"{d.reason}: {d.error_details}{hint}")
    except Exception as exc:  # noqa: BLE001
        report(FAIL, "Azure Speech (Foundry)", str(exc))


async def check_agents() -> None:
    if not settings.agents_enabled:
        report(SKIP, "Agent Framework agents", "FOUNDRY_PROJECT_ENDPOINT not set: AI editor off")
        return
    from app.agents import FoundryAgents, run_briefing

    agents = FoundryAgents()
    try:
        t0 = time.time()
        b = await asyncio.wait_for(run_briefing(agents, title="White House press briefing", channel="The White House",
                                                description="", tags=[], source_lang="en", targets=["ko"]), 30)
        report(OK, "Briefing agent", f"{settings.foundry_model}: {b.topic!r} in {time.time() - t0:.1f}s")
        editor = agents.editor("en", ["ko"])
        editor.set_briefing(b)
        t0 = time.time()
        src, tr, _ = await editor.edit("The press secretary spoke about tariffs.", {"ko": "대변인이 관세에 대해 말했다."})
        report(OK, "Subtitle editor agent", f"{time.time() - t0:.1f}s → {tr.get('ko')!r}")
    except Exception as exc:  # noqa: BLE001
        report(FAIL, "Agent Framework agents", f"{type(exc).__name__}: {exc} — check `az login`, the 'Azure AI User' role "
                                       f"and that deployment {settings.foundry_model!r} exists")
    finally:
        await agents.close()


async def check_dubbing() -> None:
    from app.dubbing import build_dubbing_chain
    from app.voice import VoiceProfile

    chain = build_dubbing_chain()
    report(OK, "Dubbing priority", " > ".join(chain.names))
    profile = VoiceProfile("male", 115, "mid", 12, 0.9)
    try:
        for provider in chain.providers:
            try:
                t0 = time.time()
                r = await provider.synthesize("안녕하세요, 테스트입니다.", "ko", profile)
                report(OK, f"Dubbing: {provider.name}", f"voice {r.voice!r}, {len(r.audio)} bytes in {time.time() - t0:.1f}s")
            except Exception as exc:  # noqa: BLE001
                report(FAIL, f"Dubbing: {provider.name}", str(exc)[:300])
    finally:
        await chain.aclose()


async def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    check_ffmpeg()
    check_youtube(url)
    check_speech()
    await check_agents()
    await check_dubbing()
    failed = [r for r in results if r[0] == FAIL]
    print("\n" + ("All configured services work." if not failed else f"{len(failed)} problem(s) above."))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
