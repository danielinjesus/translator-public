# Live Translator

**Paste a YouTube link. Watch it in your language, subtitled and dubbed while it plays.**

### ▶ [Try it live](https://copilot.cloudaimarket.com/4/live/) · [What it does](https://copilot.cloudaimarket.com/4) · [Phone interpreter](https://copilot.cloudaimarket.com/5)

[![Live Translator](docs/live.png)](https://copilot.cloudaimarket.com/4/live/)

- **Two AI agents work as a team.** One reads up on the video and builds a glossary, the other corrects every sentence before you see it (Microsoft Agent Framework + Microsoft Foundry).
- **Up to 3 subtitle languages and one dubbed voice** at the same time, for live streams, recordings or any browser tab.
- **It runs for real.** The public demo is served from a home PC that updates itself, rolls back bad versions and pauses when the monthly Azure budget is reached.

The demo runs 3 sessions at a time. If it is full or paused, try again later.

Built with Claude Code by [Daun (Daniel) Lee](https://github.com/danielinjesus). This is a public copy of the working repository, without the private operating notes.

## In detail

- **Speech → text → translation:** Azure Speech in Foundry Tools (streaming, sentence-level segmentation)
- **AI agents (Microsoft Agent Framework + Foundry):**
  - *Briefing agent* reads the video metadata before the stream starts and builds a glossary of names, places and jargon, which also improves speech recognition.
  - *Subtitle editor agent* fixes recognition errors in each sentence and polishes the translations, using the glossary plus the last few sentences.
- **Two public pages, one front end:** [/4](https://copilot.cloudaimarket.com/4) translates videos (a YouTube link or a shared tab); [/5](https://copilot.cloudaimarket.com/5) is a phone interpreter (the speech around you, the camera, a photo). `?mode=video` or `?mode=phone` shows the same split on your own server.
- **Any video on screen, not only YouTube:** *Translate a tab or screen* shares a browser tab (with its audio) or the whole screen with system audio; the page streams that sound to the server as 16 kHz PCM. Chrome or Edge on a computer.
- **UI in English or Korean:** EN/KO toggle (or `?lang=ko`), like the cloudaimarket.com pages.
- **Dubbing voices:** *Match speaker* picks a voice of the first speaker's gender and keeps it for the whole run; or pick one of five voices (the language's own female/male voice, or Ava, Andrew, Emma: Azure multilingual voices). Providers **ElevenLabs → Grok → Foundry**, with automatic fallback.
- **Change anything mid-run:** subtitle languages, the dubbing language (or off) and the voice apply at once; the switches above the video turn dubbing and the on-video subtitles off and on.
- **Prepare first, then present:** the video starts only when the first finished subtitle and its dubbing are ready (plus `READY_MARGIN_SECONDS`); a live stream then plays as far behind the broadcast as that took. Viewers only see finished sentences (the number of lines on the video is theirs to pick), and each subtitle appears as its dubbing is spoken. A language added mid-run is filled in by the editor for the sentences not shown yet, with a "working on it" notice on the video.
- **Usage at a glance:** the top bar shows how many people are translating now (at most `MAX_SESSIONS`; a popup says when it is full). Every run is logged (visitor id, IP, video, start/end) to `logs/usage.csv`, viewable at `/api/usage/log` (from outside the server PC with `?key=USAGE_LOG_KEY`; `&format=csv` or `&format=json`).
- **Server record:** in server mode the update task also samples the PC every 5 minutes (`scripts/metrics.py`) and writes one row per hour to `logs/metrics.csv` (CPU, memory, users, uptime of the server and the public address, Azure cost, battery). `/api/metrics` draws it, with every update (and the commits it brought), roll-back, budget pause and PC restart marked from `update.log` (same key rule; `&format=csv` / `&format=json`).
- **Admin:** from the internet, `https://<public address>/` is a sign-in page (the key is `USAGE_LOG_KEY`; a cookie keeps you in for 30 days) that opens `/api/admin`, a landing page with the server's state and links to every admin page. On the server PC itself `/` is still the app.
- **Credit guard:** `scripts/budget_guard.py` pauses new runs when the billing month's Azure cost reaches `BUDGET_STOP_KRW` (see `.env.example`).

```
YouTube / file ─ yt-dlp ─ ffmpeg(16 kHz PCM) ─┬─ Azure Speech translation ─► recognised sentences ─┐
                                              │        └─► Subtitle editor agent ─► finished ✓ ──────┤─► browser (WebSocket)
                                              └─ pitch analysis ─► voice ─► TTS dubbing ──────────────┘    holds each sentence
                         Briefing agent (once) ─► glossary + speech phrase hints                          until its moment
```

The page shows a sentence only once the editor agent has finished it, so text never rewrites itself on screen; the picture runs a little behind to make room for that. If the model is slow or down, the recognised text is shown instead (the editor times out, and the page stops waiting after 40 s).

## Quick start (Windows desktop as a home server)

```bat
git clone https://github.com/danielinjesus/translator-public C:\code\translator
cd /d C:\code\translator
scripts\first_run.bat      :: everything below in one go; sign-ins are approved from your laptop or phone
```

`first_run.bat` installs Python, ffmpeg, the Azure CLI and cloudflared; gives this PC a read-only GitHub deploy key; creates
`.env` from Azure with a sign-in limited to the translator resource; connects `https://translator.cloudaimarket.com` through a
Cloudflare Tunnel; runs `selfcheck`; and turns on **server mode** (no sleep, starts at boot, picks up new code from GitHub
every 5 minutes after the tests pass).

Only trying it on a laptop (no server mode, no tunnel):

```bat
scripts\setup.bat          :: installs Python, ffmpeg, Azure CLI if missing + Python packages, creates .env
az login                   :: the account that owns the Azure resources
scripts\make_env.bat       :: fills .env from Azure (endpoint, key, Foundry project); or edit .env by hand
scripts\selfcheck.bat      :: tests YouTube, Azure, Foundry, ElevenLabs, Grok with tiny calls
scripts\run.bat            :: http://<this-pc-ip>:8000 from any device on your network
```

If the project folder is inside OneDrive, the scripts keep the Python environment in `%LOCALAPPDATA%\live-translator\.venv`, so OneDrive doesn't sync thousands of package files.

Requirements: Windows 10/11 (or macOS/Linux), Python 3.11+, Git (`winget install -e --id Git.Git`). `setup.bat` installs Python and the Azure CLI with winget when they are missing. Moving to another PC: `.env` is not in git; `make_env.bat` rebuilds it from Azure after `az login` (`--check` compares an existing `.env` with Azure without changing it). With an empty `.env` the app runs in **MOCK mode** (fake subtitles plus a chime instead of a voice), so you can try the UI at no cost. To update later, run `scripts\update.bat` (git pull, upgrade packages, restart); in server mode updates come by themselves (`update.log`).

## Azure / Foundry setup (one time)

1. **Foundry resource + project**: in the [Foundry portal](https://ai.azure.com), create a project. This also creates a Foundry resource (kind *AIServices*), which includes Speech.
2. **Deploy a model** for the agents (the default is `gpt-6-luna`; fast and cheap is what live editing needs). Put the deployment name in `FOUNDRY_MODEL`.
3. **Keyless sign-in (recommended):** run `az login` on the server PC, then assign yourself these roles on the resource:
   - *Azure AI User*, for the agents
   - *Cognitive Services Speech User*, for Speech (leave `SPEECH_KEY` empty to use it)

   If you prefer keys instead, paste KEY 1 into `SPEECH_KEY`.
4. Fill in `.env`:
   - `SPEECH_ENDPOINT=https://<resource>.cognitiveservices.azure.com/`
   - `FOUNDRY_PROJECT_ENDPOINT=https://<resource>.services.ai.azure.com/api/projects/<project>`

## Accuracy: custom speech model (optional)

The Indiana Pacers' arena captions went from about 91% to nearly 99% accuracy by training a Custom Speech model on hundreds of hours of their own game calls. You can do the same for your speakers or domain: train and deploy a model in Speech Studio / Foundry, then set `SPEECH_CUSTOM_ENDPOINT_ID` and `SPEECH_CUSTOM_LOCALE`. Translation and everything else stay the same, and other spoken languages keep using the base model.

## Dubbing voices (admin)

| Setting | Effect |
|---|---|
| `DUBBING_PROVIDERS=elevenlabs,grok,foundry` | Priority order. The first one with credentials is used, the others are fallbacks. Set e.g. `grok` or `foundry` to force one. |
| `ELEVENLABS_API_KEY`, `XAI_API_KEY` | Enable those providers. Foundry uses the Speech settings above. |
| `VOICE_MATCHING=true` | Choose the voice closest to the original speaker for every sentence. A speaker change (e.g. anchor → reporter) switches the voice after 2 confident sentences. |
| `ELEVENLABS_VOICE_MALE/FEMALE`, `XAI_VOICE_MALE/FEMALE` | Pin specific voices, e.g. a cloned voice. |

How each provider matches the speaker:
- **ElevenLabs** (`eleven_flash_v2_5`, multilingual, low latency): scores your voice library by gender/age labels against the detected pitch.
- **Grok:** chooses Leo/Rex (male) or Ara/Eve (female) by pitch level.
- **Foundry:** uses a male or female neural voice per language, plus an SSML pitch shift.

When dubbing falls behind, it speeds up slightly, both on the server and in the browser.

> **Voice cloning is not automatic, on purpose.** Cloning a real person's voice requires their consent (ElevenLabs/xAI terms; Azure personal voice is Limited Access). For your own event speakers, clone with consent in the vendor console and set the voice id above.

## YouTube notes

- **Why a local server:** the earlier cloudaimarket.com `transcribe` page ran in an Azure datacenter, and YouTube blocks datacenter IPs, so yt-dlp failed there. A home/office PC has a residential IP and isn't blocked the same way.
- If you see "confirm you're not a bot", set `YTDLP_COOKIES_FROM_BROWSER=chrome` (or `edge`/`firefox`), or point `YTDLP_COOKIES_FILE` / `YOUTUBE_COOKIES_PATH` (the old site's setting name) at a cookies.txt file.
- Keep yt-dlp updated: `pip install -U yt-dlp` (included in `update.bat`).
- Only YouTube links are accepted by default (`ALLOWED_HOSTS`), so a public demo can't be used to fetch other sites. Each viewer session stops after `MAX_SESSION_MINUTES` to protect your credits.
- **Azure credits:** Visual Studio subscription credits are for dev/test. Testing on your own PC is fine; for a public demo, use a pay-as-you-go subscription.
- **Offline demo:** put `.mp4`/`.webm` files in `media/`. They appear under "local file" and stream in real time, with no YouTube involved. Azure still needs internet.

## How this maps to AI-103 (Developing AI Apps and Agents on Azure)

| Exam area | Where in this repo |
|---|---|
| Plan & manage: Foundry resources, keyless auth (Entra ID, RBAC), monitoring | `app/config.py`, `speech_auth_kwargs()` in `app/engine.py`, Application Insights tracing in `app/main.py` |
| Agentic solutions: Agent Framework agents, structured outputs, context/memory, multi-agent hand-off | `app/agents.py` (BriefingAgent → SubtitleEditorAgent, `RollingTranscriptProvider`) |
| Speech: streaming STT, speech translation, phrase lists, segmentation, TTS/SSML | `app/engine.py`, `app/dubbing.py` |
| Responsible AI: graceful degradation, consent for synthetic voices, content filters on Foundry models | `app/session.py` fallbacks, the voice-cloning note above |

## Development

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q                                         # 150 tests: no Azure (uses ffmpeg)
MOCK_MODE=1 uvicorn app.main:app --reload
```

Tests run the real pipeline (ffmpeg → session → WebSocket) and the real Agent Framework agents against a fake Foundry chat client. The ElevenLabs and xAI requests are checked against mocked HTTP endpoints.

| Path | What |
|---|---|
| `app/main.py` | FastAPI app: `/api/config`, `/api/analyze`, `/ws` |
| `app/session.py` | One viewer's run: event pump, editor queue, dubbing queue |
| `app/sources.py` | Live/VOD/file detection, yt-dlp + ffmpeg ingest |
| `app/engine.py` | Azure Speech translation recognizer (+ mock) |
| `app/agents.py` | AI agents (Microsoft Agent Framework, Foundry model) |
| `app/voice.py` | Pitch/gender analysis, speaker tracker |
| `app/dubbing.py` | ElevenLabs / Grok / Foundry providers + fallback chain |
| `static/` | Responsive web UI (no build step); `?mode=video` / `?mode=phone` for the two public pages |
| `scripts/` | Windows setup/run/update, `selfcheck.py`; `build_public_page.py <out> <server> [video\|phone]` copies the UI to the static site |
