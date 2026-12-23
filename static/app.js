"use strict";

const $ = (id) => document.getElementById(id);

// One front end, two public pages: "video" (/4: a YouTube link or a shared tab) and "phone"
// (/5: the speech around you, the camera, a photo). The public page sets window.TRANSLATOR_MODE
// (scripts/build_public_page.py); here `?mode=` works too. "all" (this server's own page) shows both.
const PAGE_MODE = (() => {
  const m = window.TRANSLATOR_MODE || new URLSearchParams(location.search).get("mode");
  return ["video", "phone"].includes(m) ? m : "all";
})();
const PLACEHOLDER = PAGE_MODE === "phone" ? "placeholder_phone" : "placeholder";
document.body.dataset.mode = PAGE_MODE;
if (PAGE_MODE === "phone") {
  document.title = document.querySelector(".topbar h1").textContent = "Live Translator (Mobile)";
  document.querySelector("#player .placeholder").dataset.i18n = PLACEHOLDER;
}
const PREFS_KEY = "live-translator-prefs-v2";  // v2: subtitles and dubbing start in English
const MAX_LINES = 2;            // finished sentences kept per subtitle lane
const MAX_DUB_BACKLOG = 12;     // seconds; beyond this old dubbing is dropped to catch up
const DUCKED_VOLUME = 9;        // % of the original audio under the dubbing, until the viewer moves the slider
const HOLD_MAX = 40;            // seconds a sentence waits for the editor before it shows as recognised
const PIECE_MIN = 1.2;          // seconds each two-line piece of a long sentence stays on the video

const state = {
  config: null,
  info: null,
  ws: null,
  running: false,
  player: null,          // YT.Player or <video>
  playerKind: null,      // "yt" | "video" | null
  playerReady: false,
  wantPlay: false,
  hadError: false,
  timeUp: false,
  runId: 0,              // tags every server message of a run; stale runs are ignored
  volumeTouched: false,  // until the user moves the slider, original audio is lowered while dubbing
  subtitles: [],         // languages selected when the run started
  dubbing: "",           // dubbing language of the running run ("" = none); audio in any other is dropped
  voice: "auto",         // dubbing voice of the running run; audio made in another voice is dropped
  lanes: {},             // lang -> { el, lines }
  audio: { ctx: null, gain: null, nextAt: 0, sources: new Set(), chain: Promise.resolve(), voice: null },
  status: null,          // last status shown, re-translated on language change
  spokenLang: null,      // spoken language (metadata or identified by Azure)
  capture: null,         // { stream, ctx, node } while a shared tab / screen is being translated
  dialog: null,          // the popup on screen: { title, body, vars, refresh } (I18N keys)
};

// ------------------------------------------------------------ prefs (best effort)
function loadPrefs() {
  try { return JSON.parse(localStorage.getItem(PREFS_KEY)) || {}; } catch { return {}; }
}
function savePrefs() {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      sourceLocale: $("sourceLocale").value,  // not the link: a reload starts with an empty box
      subtitles: selectedSubtitles(), dubbing: selectedDubbing(), voice: selectedVoice(),
      // "2": the default became 9%, so a slider moved before that starts over once
      origVolume2: $("origVolume").value, volumeTouched2: state.volumeTouched, overlayOn: $("overlayToggle").checked,
      dubVolume: $("dubVolume").value, overlayLines,
    }));
  } catch { /* storage unavailable */ }
}

// A random id this browser keeps, so the usage log can tell visitors apart (nobody signs in).
function visitorId() {
  try {
    let id = localStorage.getItem("live-translator-visitor");
    if (!id) {
      id = "v-" + Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");
      localStorage.setItem("live-translator-visitor", id);
    }
    return id;
  } catch { return ""; }
}

// ------------------------------------------------------------ UI language (EN/KO, as on cloudaimarket.com)
const UI_LANG_KEY = "live-translator-ui-lang";
const I18N = {
  en: {
    yt_placeholder: "YouTube link (live or VOD)", or: "or", analyze: "Analyze", local_file: "or local file", spoken: "Spoken language",
    subtitles: "Languages for Subtitles", up_to: "(up to {n})", dubbing: "Language for Dubbing", one: "(one)", none: "None",
    orig_audio: "Original audio volume", overlay: "Subtitles on video", start: "▶ Start", stop: "■ Stop", ended_hint: "Translation stopped. Press ▶ Start to translate again.",
    dub_audio: "Dubbing volume", dub_toggle: "🔊 Dubbing", orig_short: "Original audio",
    lines: "Lines", lines_less: "Fewer subtitle lines on the video", lines_more: "More subtitle lines on the video", tail: "Translation is done; the video plays on to the end.",
    overlay_smaller: "Smaller subtitles", overlay_bigger: "Bigger subtitles", overlay_up: "Move subtitles up",
    overlay_down: "Move subtitles down", overlay_reset: "Reset the subtitle size and position",
    overlay_preview: "Subtitles appear here", fullscreen: "⛶ Full screen with subtitles",
    overlay_hint: "Drag the subtitles on the video to move them; drag their corner to make them bigger.",
    placeholder: "Paste a YouTube link: subtitles and dubbing start right away.", briefing_agent: "Briefing agent:",
    ready: "Ready.", server_down: "Cannot reach the server.", need_link: "Paste a YouTube link first.",
    need_output: "Pick at least one subtitle or a dubbing language.", analyzing_short: "Analyzing…",
    ready_pick: "Ready. Pick languages and press Start.", connecting: "Connecting…", stopped: "Stopped.",
    finished: "Finished.", conn_closed: "Connection closed.", press_play: "Press play on the video to start it.",
    cant_play: "This browser cannot play this video file (try Chrome/Edge, or convert it to .mp4/.webm). Subtitles still work.",
    no_embed: "No embeddable video: audio is processed on the server.",
    st_analyzing: "Analyzing the source…", st_briefing: "Briefing agent is reading the video metadata…",
    st_starting: "Starting speech recognition…", st_streaming: "Live: translating…", st_ended: "Stopped.",
    mock_badge: "MOCK speech", mock_title: "No Azure Speech configured: subtitles and dubbing are simulated.",
    azure_badge: "Azure Speech", ai_on: "AI editor · {model}", ai_off: "AI editor off",
    voice_badge: "Voice: {list}", voice_title: "Dubbing providers in priority order (set by the administrator)",
    dub_meter: "Dub voice: {voice} · queue {lag} s", speaker: " ← speaker: {desc}",
    refined_title: "Corrected by the subtitle editor agent",
    kind_live: "🔴 LIVE", kind_vod: "📼 VOD", kind_file: "📁 FILE",
    samples: "Try a sample (one click starts it)",
    auto_detect: "Auto-detect", detected: "spoken: {lang}",
    placeholder_phone: "🎤 translates what you hear, 📹 adds the camera, 📷 describes a photo.",
    spoken_hint: "The language being spoken. Leave it on Auto-detect; pick one only if the subtitles come out in the wrong language.",
    unsupported_lang: "The spoken language ({tag}) is not in the list; recognition uses the closest one.",
    st_streaming_limit: "Live: translating. One session lasts up to {n} minutes; after that, refresh the page to start a new one.",
    switching_subs: "Adding {what} subtitles…", switching_dub: "Switching the dubbing to {what}…",
    switching_voice: "Switching the voice…", switching_wait: "translating the coming sentences · {s} s",
    work_title_start: "Preparing subtitles and dubbing", work_done: "Ready! The video starts now.",
    work_hint: "You can keep using the page meanwhile.", work_hide: "Hide", switching_elapsed: "{s} s",
    step_connecting: "Connecting to the server", step_analyzing: "Checking the video",
    step_briefing: "Reading about the video (briefing agent)", step_starting: "Starting speech recognition",
    step_streaming: "Translating and polishing the first sentences",
    step_streaming_dub: "Translating, polishing and dubbing the first sentences", step_present: "Starting the video",
    live_delay_note: "The video runs {n} s behind the broadcast so subtitles and dubbing match it.",
    autoplay_muted: "The browser started the video muted. Raise “Original audio” to hear it.",
    st_preparing: "Preparing subtitles and dubbing first: the video starts as soon as they are ready.",
    busy_title: "More than {max} people are translating right now (the maximum).",
    busy_body: "Please try again in a moment.", busy_status: "Full right now ({max} at a time). Try again in a moment.",
    users: "👥 {n}/{max} translating now", users_title: "Live Translator runs going right now (at most {max} at a time)",
    dub_meter_voice: "Dub voice: {voice}",
    voice: "Voice", voice_auto: "🎯 Auto", more: "More", voice_female: "👩 Female", voice_male: "👨 Male",
    voice_ava: "👩 Ava", voice_andrew: "👨 Andrew", voice_emma: "👩 Emma",
    voice_hint: "Ava, Andrew and Emma speak every language. Changes apply at once.",
    capture: "🖥 Translate a tab or screen", tab_screen: "🖥 Tab or Screen",
    capture_hint: "Share a browser tab and turn on its audio: any video works, not only YouTube. (Sharing the whole screen also picks up the dubbing.)",
    capture_no_audio: "No audio was shared. Try again and turn on tab audio (or system audio) in the share dialog.",
    capture_unsupported: "This browser cannot share tab audio. Use Chrome or Edge on a computer.",
    capture_title: "Shared tab / screen", kind_capture: "🖥 SCREEN",
    mic: "🎤 Translate what I hear", camera: "📹 Camera + mic", photo: "📷 Describe a photo",
    phone_hint: "Earphones keep the dubbing out of the mic.",
    mic_unsupported: "The microphone and camera only work on an https page (or on this PC).",
    mic_denied: "Microphone or camera permission was denied.",
    describing: "Looking at the photo…", described: "Photo described.", photo_title: "Photo",
    time_up_title: "{n} minutes are up",
    time_up_body: "This demo translates up to {n} minutes at a time. To keep watching, refresh the page and press Start again.",
    time_up_refresh: "Refresh", time_up_close: "Close", st_time_up: "Stopped after {n} minutes. Refresh to watch more.",
  },
  ko: {
    yt_placeholder: "유튜브 링크 (라이브·녹화)", or: "또는", analyze: "분석", local_file: "또는 로컬 파일", spoken: "원본 음성 언어",
    subtitles: "자막 언어", up_to: "(최대 {n}개)", dubbing: "더빙 언어", one: "(1개)", none: "없음",
    orig_audio: "원본 음성 볼륨", overlay: "영상 위 자막", start: "▶ 시작", stop: "■ 중지", ended_hint: "번역이 멈췄어요. 다시 번역하려면 ▶ 시작을 누르세요.",
    dub_audio: "더빙 음량", dub_toggle: "🔊 더빙", orig_short: "원본 소리",
    lines: "자막 줄 수", lines_less: "영상 위 자막 줄 수 줄이기", lines_more: "영상 위 자막 줄 수 늘리기", tail: "번역은 끝났어요. 영상은 끝까지 재생돼요.",
    overlay_smaller: "자막 작게", overlay_bigger: "자막 크게", overlay_up: "자막 위로",
    overlay_down: "자막 아래로", overlay_reset: "자막 크기·위치 처음대로",
    overlay_preview: "자막이 여기에 나와요", fullscreen: "⛶ 자막 포함 전체 화면",
    overlay_hint: "영상 위 자막을 끌어서 옮기고, 모서리를 끌어서 키우세요.",
    placeholder: "유튜브 링크를 붙여넣으면 바로 자막과 더빙이 시작돼요.", briefing_agent: "브리핑 에이전트:",
    ready: "준비됨.", server_down: "서버에 연결할 수 없습니다.", need_link: "먼저 유튜브 링크를 붙여넣으세요.",
    need_output: "자막 또는 더빙 언어를 하나 이상 고르세요.", analyzing_short: "분석 중…",
    ready_pick: "준비 완료. 언어를 고르고 시작을 누르세요.", connecting: "연결 중…", stopped: "중지됨.",
    finished: "끝났습니다.", conn_closed: "연결이 끊겼습니다.", press_play: "영상의 재생 버튼을 눌러 주세요.",
    cant_play: "이 브라우저에서는 이 영상 파일을 재생할 수 없습니다(Chrome/Edge를 쓰거나 .mp4/.webm으로 바꾸세요). 자막은 계속 나옵니다.",
    no_embed: "삽입할 수 있는 영상이 없습니다. 음성은 서버에서 처리합니다.",
    st_analyzing: "소스를 분석하는 중…", st_briefing: "브리핑 에이전트가 영상 정보를 읽는 중…",
    st_starting: "음성 인식을 시작하는 중…", st_streaming: "실시간 번역 중…", st_ended: "중지됨.",
    mock_badge: "모의 음성(MOCK)", mock_title: "Azure Speech가 설정되지 않아 자막과 더빙을 흉내만 냅니다.",
    azure_badge: "Azure Speech", ai_on: "AI 교정 · {model}", ai_off: "AI 교정 꺼짐",
    voice_badge: "음성: {list}", voice_title: "더빙 제공자 우선순위 (관리자 설정)",
    dub_meter: "더빙 음성: {voice} · 대기 {lag}초", speaker: " ← 화자: {desc}",
    refined_title: "자막 교정 에이전트가 고친 문장",
    kind_live: "🔴 라이브", kind_vod: "📼 VOD", kind_file: "📁 파일",
    samples: "샘플로 바로 체험 (누르면 시작)",
    auto_detect: "자동 감지", detected: "원본 언어: {lang}",
    placeholder_phone: "🎤 는 들리는 말을, 📹 는 카메라와 함께 번역해요. 📷 는 사진을 설명해요.",
    spoken_hint: "말하는 사람의 언어예요. 보통은 자동 감지로 두고, 자막이 엉뚱한 언어로 나올 때만 직접 고르세요.",
    unsupported_lang: "원본 언어({tag})는 지원 목록에 없어 가장 가까운 언어로 인식합니다.",
    st_streaming_limit: "실시간 번역 중. 한 세션은 최대 {n}분까지 이어지고, 그 뒤에는 새로고침해서 새로 시작하면 됩니다.",
    switching_subs: "{what} 자막을 추가하는 중…", switching_dub: "더빙 언어를 바꾸는 중: {what}…",
    switching_voice: "목소리를 바꾸는 중…", switching_wait: "다가올 문장을 번역하고 있어요 · {s}초",
    work_title_start: "자막과 더빙을 준비하고 있어요", work_done: "준비 완료! 영상을 시작합니다.",
    work_hint: "그동안 다른 설정도 바꿀 수 있어요.", work_hide: "숨기기", switching_elapsed: "{s}초",
    step_connecting: "서버 연결", step_analyzing: "영상 확인", step_briefing: "영상 정보 읽기 (브리핑 에이전트)",
    step_starting: "음성 인식 시작", step_streaming: "첫 문장 번역·다듬기", step_streaming_dub: "첫 문장 번역·다듬기·더빙",
    step_present: "영상 재생",
    live_delay_note: "자막·더빙과 맞추려고 영상을 방송보다 {n}초 늦게 보여 드려요.",
    autoplay_muted: "브라우저가 영상을 소리 없이 시작했어요. ‘원본 소리’를 올리면 들립니다.",
    st_preparing: "자막과 더빙을 먼저 준비하는 중이에요. 준비되는 대로 영상이 시작됩니다.",
    busy_title: "실시간 최대 접속자수 {max}를 넘었습니다.",
    busy_body: "잠시 후에 다시 시도 부탁드립니다.", busy_status: "지금은 자리가 없어요 (동시에 {max}명). 잠시 후에 다시 시도해 주세요.",
    users: "👥 지금 {n}/{max}명 사용 중", users_title: "지금 번역 중인 사용자 수 (동시에 최대 {max}명)",
    dub_meter_voice: "더빙 음성: {voice}",
    voice: "목소리", voice_auto: "🎯 자동", more: "더 보기", voice_female: "👩 여성", voice_male: "👨 남성",
    voice_ava: "👩 Ava", voice_andrew: "👨 Andrew", voice_emma: "👩 Emma",
    voice_hint: "Ava·Andrew·Emma 는 모든 언어를 말해요. 바꾸면 바로 적용돼요.",
    capture: "🖥 탭·화면 영상 번역", tab_screen: "🖥 탭·화면",
    capture_hint: "브라우저 탭을 공유하고 탭 오디오 공유를 켜세요. 유튜브가 아닌 영상도 됩니다. (전체 화면을 공유하면 더빙 소리도 같이 잡힙니다.)",
    capture_no_audio: "소리가 공유되지 않았습니다. 다시 눌러 공유 창에서 탭 오디오(또는 시스템 오디오) 공유를 켜세요.",
    capture_unsupported: "이 브라우저는 탭 소리를 공유할 수 없습니다. 컴퓨터의 Chrome 이나 Edge 를 쓰세요.",
    capture_title: "공유한 탭·화면", kind_capture: "🖥 화면",
    mic: "🎤 들리는 말 번역", camera: "📹 카메라 + 마이크", photo: "📷 사진 설명",
    phone_hint: "이어폰을 쓰면 더빙 소리가 마이크에 들어가지 않아요.",
    mic_unsupported: "마이크와 카메라는 https 주소(또는 이 PC)에서만 쓸 수 있습니다.",
    mic_denied: "마이크나 카메라 권한이 거부되었습니다.",
    describing: "사진을 보는 중…", described: "사진을 설명했습니다.", photo_title: "사진",
    time_up_title: "{n}분이 지났습니다",
    time_up_body: "이 데모는 한 번에 {n}분까지 번역합니다. 계속 보시려면 새로고침한 뒤 다시 시작을 눌러 주세요.",
    time_up_refresh: "새로고침", time_up_close: "닫기", st_time_up: "{n}분이 지나 멈췄습니다. 새로고침하면 다시 볼 수 있어요.",
  },
};
let uiLang = "en";
const t = (key, vars = {}) =>
  (I18N[uiLang][key] ?? I18N.en[key] ?? key).replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "");

function initialUiLang() {
  const fromUrl = new URLSearchParams(location.search).get("lang");
  if (I18N[fromUrl]) return fromUrl;
  try { const saved = localStorage.getItem(UI_LANG_KEY); if (I18N[saved]) return saved; } catch { /* ignore */ }
  return "en";  // English first for everyone; the KO button switches
}

function setUiLang(lang) {
  uiLang = I18N[lang] ? lang : "en";
  document.documentElement.lang = uiLang;
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  // Explanations live in tooltips so the panel stays buttons, not paragraphs.
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.title = t(el.dataset.i18nTitle);
    if (el.classList.contains("icon") || el.type === "range") el.setAttribute("aria-label", el.title);  // "A+" alone says little
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.placeholder = t(el.dataset.i18nPlaceholder);
    el.setAttribute("aria-label", el.placeholder);
  });
  document.querySelectorAll("[data-ui-lang]").forEach((b) => b.classList.toggle("active", b.dataset.uiLang === uiLang));
  try { localStorage.setItem(UI_LANG_KEY, uiLang); } catch { /* ignore */ }
  try {
    const url = new URL(location.href);
    url.searchParams.set("lang", uiLang);
    history.replaceState(null, "", url);
  } catch { /* ignore */ }
  renderDynamicTexts();
}

// ------------------------------------------------------------ status
// `msg` is an I18N key (re-translated when the UI language changes) or a raw server message.
function setStatus(msg, kind = "", vars = {}) {
  state.status = { msg, kind, vars };
  const el = $("status");
  el.textContent = I18N.en[msg] !== undefined ? t(msg, vars) : msg;
  el.className = "status" + (kind ? " " + kind : "");
}

// ------------------------------------------------------------ backend
// Where the translator server is. Empty: the server that served this page (local use).
// The public page on Azure Static Web Apps sets window.TRANSLATOR_BACKEND to the tunnel address.
const BACKEND = (window.TRANSLATOR_BACKEND || "").replace(/\/$/, "");
const api = (path) => (BACKEND && path.startsWith("/") ? BACKEND + path : path);

function wsUrl() {
  const base = BACKEND ? new URL(BACKEND) : location;
  return `${base.protocol === "https:" ? "wss" : "ws"}://${base.host}/ws`;
}

// ------------------------------------------------------------ init
async function init() {
  let cfg;
  try {
    cfg = await (await fetch(api("/api/config"))).json();
  } catch (e) {
    setStatus("server_down", "error");
    return;
  }
  state.config = cfg;
  const prefs = loadPrefs();

  $("sourceLocale").innerHTML = `<option value="auto" data-i18n="auto_detect">${t("auto_detect")}</option>` +
    cfg.source_locales.map((s) => `<option value="${s.locale}">${s.label} (${s.locale})</option>`).join("");
  $("sourceLocale").value = prefs.sourceLocale || "auto";

  const subs = prefs.subtitles || ["en"];
  $("subtitleChoices").innerHTML = cfg.languages.map((l) =>
    `<label><input type="checkbox" name="sub" value="${l.code}" ${subs.includes(l.code) ? "checked" : ""}> ${l.label}</label>`
  ).join("");
  const dub = prefs.dubbing ?? "en";
  lastDub = dub || "en";
  $("dubToggle").checked = !!dub;
  $("dubbingChoices").innerHTML =
    `<label><input type="radio" name="dub" value="" ${!dub ? "checked" : ""}> <span data-i18n="none">None</span></label>` +
    cfg.languages.map((l) =>
      `<label><input type="radio" name="dub" value="${l.code}" ${dub === l.code ? "checked" : ""}> ${l.label}</label>`
    ).join("");

  const voice = prefs.voice || "auto";
  $("voiceChoices").innerHTML = (cfg.voices || ["auto"]).map((v) =>
    `<label><input type="radio" name="voice" value="${escapeHtml(v)}" ${v === voice ? "checked" : ""}> <span data-i18n="voice_${escapeHtml(v)}">${t("voice_" + v)}</span></label>`
  ).join("");
  if (!selectedVoice()) document.querySelector("input[name=voice]")?.click();

  if (cfg.media.length) {
    $("mediaRow").hidden = false;
    $("mediaSelect").innerHTML = `<option value="">—</option>` +
      cfg.media.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
  }

  state.volumeTouched = !!prefs.volumeTouched2;
  $("origVolume").value = state.volumeTouched ? (prefs.origVolume2 ?? DUCKED_VOLUME) : (dub ? DUCKED_VOLUME : 100);
  $("overlayToggle").checked = prefs.overlayOn ?? true;  // new key: an old saved "off" doesn't hide them
  $("dubVolume").value = prefs.dubVolume ?? 100;
  overlayLines = clamp(Number(prefs.overlayLines) || 2, 1, 4);
  $("linesValue").textContent = overlayLines;
  updateDubVolume();
  loadOverlayBox();
  placeOverlay();
  updateVolumeLabel();
  enforceSubtitleLimit();
  setUiLang(uiLang);

  $("subtitleChoices").addEventListener("change", (e) => {
    const changedChip = e.target.closest("label");
    enforceSubtitleLimit();
    savePrefs();
    if (state.running && state.ws?.readyState === WebSocket.OPEN) {  // takes effect at once, no restart
      const added = selectedSubtitles().filter((lang) => !state.subtitles.includes(lang));
      state.ws.send(JSON.stringify({ type: "subtitles", subtitles: selectedSubtitles() }));
      if (added.length) showSwitching({ langs: added, anchor: changedChip });
    }
  });
  $("dubbingChoices").addEventListener("change", changeDubbing);
  setupFolds();
  $("voiceChoices").addEventListener("change", changeVoice);
  $("dubToggle").addEventListener("change", () => {  // the switch above the video: off, or back to the last language
    const want = $("dubToggle").checked ? lastDub : "";
    const radio = document.querySelector(`input[name=dub][value="${want}"]`);
    if (radio) radio.checked = true;
    changeDubbing();
  });
  $("sourceLocale").addEventListener("change", () => { savePrefs(); renderSourceTitle(); });
  $("origVolume").addEventListener("input", () => {
    state.volumeTouched = true; updateVolumeLabel(); applyVolume(); savePrefs();
  });
  $("dubVolume").addEventListener("input", () => { updateDubVolume(); savePrefs(); });
  $("overlayToggle").addEventListener("change", () => { savePrefs(); renderOverlay(); });
  $("overlaySmaller").addEventListener("click", () => nudgeOverlay({ size: -0.5 }));
  $("overlayBigger").addEventListener("click", () => nudgeOverlay({ size: 0.5 }));
  $("overlayUp").addEventListener("click", () => nudgeOverlay({ y: -0.1 }));
  $("overlayDown").addEventListener("click", () => nudgeOverlay({ y: 0.1 }));
  $("overlayReset").addEventListener("click", () => nudgeOverlay(null));
  $("linesLess").addEventListener("click", () => setOverlayLines(overlayLines - 1));
  $("linesMore").addEventListener("click", () => setOverlayLines(overlayLines + 1));
  $("overlay").addEventListener("pointerdown", dragOverlay);
  $("fullscreenBtn").addEventListener("click", toggleFullscreen);
  $("analyzeBtn").addEventListener("click", () => { workAnchor = $("analyzeBtn"); analyzeAndStart(); });
  $("url").addEventListener("keydown", (e) => { if (e.key === "Enter") { workAnchor = $("url"); analyzeAndStart(); } });
  $("url").addEventListener("paste", () => {  // a pasted link starts at once; the value lands after this event
    $("mediaSelect").value = "";
    unlockAudio();  // the paste is the user's gesture
    workAnchor = $("url");
    setTimeout(analyzeAndStart);
  });
  $("mediaSelect").addEventListener("change", () => { if ($("mediaSelect").value) { workAnchor = $("mediaSelect"); analyzeAndStart(); } });
  $("captureBtn").addEventListener("click", () => { workAnchor = $("captureBtn"); startCapture("screen"); });
  // back to YouTube: ends a tab / screen share
  document.querySelector('#sourceToggle [data-source="youtube"]').addEventListener("click", () => {
    if (state.capture?.mode === "screen") stop();
  });
  $("micBtn").addEventListener("click", () => { workAnchor = $("micBtn"); startCapture("mic"); });
  $("cameraBtn").addEventListener("click", () => { workAnchor = $("cameraBtn"); startCapture("camera"); });
  $("workClose").addEventListener("click", () => { switching.dismissed = true; $("workCard").hidden = true; });
  addEventListener("resize", placeWorkCard);
  $("photoBtn").addEventListener("click", () => { unlockAudio(); $("photoInput").click(); });
  $("photoInput").addEventListener("change", (e) => { describePhoto(e.target.files[0]); e.target.value = ""; });
  $("stopBtn").addEventListener("click", stop);
  refreshUsage();
  setInterval(refreshUsage, 15000);
  document.addEventListener("visibilitychange", refreshUsage);
  $("timeUpRefresh").addEventListener("click", () => location.reload());
  $("timeUpClose").addEventListener("click", () => {
    const dialog = $("timeUp");
    state.dialog = null;
    if (dialog.close) dialog.close(); else dialog.removeAttribute("open");
  });
}

// Texts built from server config / state, re-rendered when the UI language changes.
function renderDynamicTexts() {
  if ($("sampleChoices")) renderSamples();
  if (state.dialog) fillDialog();
  const cfg = state.config;
  if (cfg) {
    const engine = $("engineBadge");
    engine.hidden = false;
    engine.textContent = cfg.mock ? t("mock_badge") : t("azure_badge");
    engine.className = "badge" + (cfg.mock ? " mock" : "");
    engine.title = cfg.mock ? t("mock_title") : "";
    const ai = $("aiBadge");
    ai.hidden = false;
    ai.textContent = cfg.ai_editor ? t("ai_on", { model: cfg.model }) : t("ai_off");
    ai.className = "badge" + (cfg.ai_editor ? " ai" : "");
    const dubBadge = $("dubBadge");
    dubBadge.hidden = false;
    dubBadge.textContent = t("voice_badge", { list: cfg.dubbing.map(providerLabel).join(" › ") });
    dubBadge.title = t("voice_title");
    $("subsHint").textContent = t("up_to", { n: cfg.max_subtitles });
  }
  if (state.info) { $("kindBadge").textContent = t("kind_" + state.info.kind); renderSourceTitle(); }
  if (state.status) setStatus(state.status.msg, state.status.kind, state.status.vars);
  if (!$("dubMeter").hidden) updateDubMeter();
  if (switching.timer) renderSwitching();
  renderUsage();
}

// ------------------------------------------------------------ users right now (top bar)
let usage = null;
async function refreshUsage() {
  if (document.hidden) return;
  try {
    usage = await (await fetch(api("/api/usage"))).json();
  } catch { usage = null; }
  renderUsage();
}

function renderUsage() {
  const badge = $("usersBadge");
  badge.hidden = !usage;
  if (!usage) return;
  badge.textContent = t("users", { n: usage.active, max: usage.max });
  badge.title = t("users_title", { max: usage.max });
  badge.classList.toggle("full", usage.active >= usage.max);
  // embedded in /4 or /5: the page shows the count next to its title, in place of this badge
  if (window.parent !== window) {
    parent.postMessage({ type: "translator-usage", active: usage.active, max: usage.max }, location.origin);
  }
}

// ------------------------------------------------------------ samples
// One click: fill the link, analyze it, start. Channel /live links always point at what is on air
// right now, so they don't go stale; if a channel happens to be off air the status line says so.
// Labels: channel (country, language). locale: the language the channel speaks, when "auto" might not catch it.
// target: the subtitle and dubbing language a sample switches to when pressed.
const SAMPLES = [
  { url: "https://www.youtube.com/@DDnews/live", en: "DD News (India, Hindi)", ko: "DD News (인도, 힌디어)", live: true, locale: "hi-IN", target: "en" },
  { url: "https://www.youtube.com/@NHKWORLDJAPAN/live", en: "NHK WORLD (Japan, English)", ko: "NHK WORLD (일본, 영어)", live: true, target: "hi" },
  { url: "https://www.youtube.com/@markets/live", en: "Bloomberg TV (USA, English)", ko: "Bloomberg TV (미국, 영어)", live: true, target: "hi" },
  { url: "https://www.youtube.com/@i24NEWS_HE/live", en: "i24NEWS (Israel, Hebrew)", ko: "i24NEWS (이스라엘, 히브리어)", live: true, target: "en" },
];

// Samples taken off the page for now (they work; move one back into SAMPLES to show it again).
const SAMPLES_PARKED = [
  { url: "https://www.youtube.com/@LiveNOWFOX/live", en: "FOX LiveNOW (USA, English)", ko: "FOX LiveNOW (미국, 영어)", live: true },
];

function renderSamples() {
  $("sampleChoices").replaceChildren(...SAMPLES.map((s) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "sample" + (s.live ? " live" : "");
    b.textContent = (s.live ? "" : "▶ ") + (s[uiLang] || s.en);  // live: a pulsing dot (style.css)
    b.title = `${t("samples")}\n${s.url}`;
    b.addEventListener("click", () => { workAnchor = b; playSample(s); });
    return b;
  }));
}

async function playSample(sample) {
  $("mediaSelect").value = "";
  $("url").value = sample.url;
  if ([...$("sourceLocale").options].some((o) => o.value === (sample.locale || "auto"))) {
    $("sourceLocale").value = sample.locale || "auto";
  }
  if (sample.target) useLanguage(sample.target);
  await analyzeAndStart();
}

// Subtitles and dubbing both in one language (a sample's target); the viewer can change them after.
function useLanguage(code) {
  const sub = document.querySelector(`input[name=sub][value="${code}"]`);
  const dub = document.querySelector(`input[name=dub][value="${code}"]`);
  if (!sub || !dub) return;  // not offered by this server
  document.querySelectorAll("input[name=sub]").forEach((box) => { box.checked = box === sub; });
  dub.checked = true;
  lastDub = code;
  $("dubToggle").checked = true;
  enforceSubtitleLimit();
  if (!state.volumeTouched) { $("origVolume").value = DUCKED_VOLUME; updateVolumeLabel(); applyVolume(); }
  savePrefs();
}

// A link straight to subtitles and dubbing: no separate Analyze step (samples, ▶, Enter and paste).
async function analyzeAndStart() {
  if (state.running) stop();
  unlockAudio();  // inside the click, before any await (browser autoplay rule)
  if (!(await analyze())) return;
  start();
}

// ------------------------------------------------------------ form helpers
const selectedSubtitles = () => [...document.querySelectorAll("input[name=sub]:checked")].map((i) => i.value);
const selectedDubbing = () => document.querySelector("input[name=dub]:checked")?.value || "";
const selectedVoice = () => document.querySelector("input[name=voice]:checked")?.value || "";
const currentSource = () => ($("mediaSelect").value ? "file:" + $("mediaSelect").value : $("url").value.trim());
const PROVIDERS = { elevenlabs: "ElevenLabs", grok: "Grok", foundry: "Foundry", mock: "Mock" };
const providerLabel = (name) => PROVIDERS[name] || name;
const labelOf = (code) => state.config.languages.find((l) => l.code === code)?.label || code;

function enforceSubtitleLimit() {
  const max = state.config.max_subtitles;
  const full = selectedSubtitles().length >= max;
  document.querySelectorAll("input[name=sub]").forEach((box) => {
    box.disabled = full && !box.checked;
    box.parentElement.classList.toggle("disabled", box.disabled);
  });
}

function updateVolumeLabel() {
  $("origVolumeValue").textContent = `${$("origVolume").value}%`;
}

// Dubbing loudness, live: the Web Audio gain every dubbing clip goes through.
function updateDubVolume() {
  const v = Number($("dubVolume").value);
  $("dubVolumeValue").textContent = `${v}%`;
  const a = state.audio;
  if (a.gain) a.gain.gain.value = v / 100;
}

function setRunning(running) {
  state.running = running;
  setTimeout(refreshUsage, 1500);  // this run joined or left the count
  $("stopBtn").disabled = !running;
  $("analyzeBtn").disabled = running;
  document.querySelectorAll(".controls input, .controls select").forEach((el) => {
    if (!["sub", "dub", "voice"].includes(el.name)) el.disabled = running;  // these change mid-run
  });
  enforceSubtitleLimit();
}

// A voice picked mid-run: what is queued stops at once; the server says the upcoming lines again.
function changeVoice() {
  savePrefs();
  if (!state.running) return;
  state.voice = selectedVoice();
  stopDubbing(false);
  if (state.ws?.readyState === WebSocket.OPEN) state.ws.send(JSON.stringify({ type: "voice", voice: state.voice }));
  if (state.dubbing) showSwitching({ voice: true, anchor: document.querySelector("input[name=voice]:checked")?.closest("label") });
}

// ------------------------------------------------------------ "working on it" popover
// Starting a run or changing a language/voice mid-run takes a few seconds. A small card pops up
// right above what was pressed (a sample, ▶, a language chip) and says what is happening, step by
// step, with the seconds waited. It is a non-modal popover: no backdrop, no focus taken, so the rest
// of the page keeps working (change languages, volume, anything) while it is up. × hides it. In
// full screen the same text shows on the video instead.
const STAGES = ["connecting", "analyzing", "briefing", "starting", "streaming", "present"];
const switching = { langs: [], dub: "", voice: false, starting: "", liveDelay: 0, since: 0, timer: 0, dismissed: false };
let workAnchor = null;  // the element the card points at

function showSwitching({ langs = [], dub = "", voice = false, starting = "", anchor = null }) {
  switching.langs = [...new Set([...switching.langs, ...langs])];
  if (dub) switching.dub = dub;
  if (voice) switching.voice = true;
  if (starting) switching.starting = starting;
  if (anchor) workAnchor = anchor;
  if (!switching.timer) {
    switching.since = nowS();
    switching.dismissed = false;
    switching.timer = setInterval(renderSwitching, 1000);
  }
  renderSwitching();
}

function workTitleLines() {
  const lines = [];
  if (switching.starting === "done") lines.push(t("work_done"));
  else if (switching.starting) lines.push(t("work_title_start"));
  if (switching.langs.length) lines.push(t("switching_subs", { what: switching.langs.map(labelOf).join(", ") }));
  if (switching.dub) lines.push(t("switching_dub", { what: labelOf(switching.dub) }));
  if (switching.voice) lines.push(t("switching_voice"));
  return lines;
}

function renderSwitching() {
  const lines = workTitleLines();
  const waited = Math.round(nowS() - switching.since);
  if (!lines.length || !state.running || waited > 120) { hideSwitching(); return; }
  const elapsed = t("switching_elapsed", { s: waited });
  const note = switching.liveDelay ? t("live_delay_note", { n: switching.liveDelay }) : "";
  // on the video (shown in full screen only, style.css)
  $("switchingText").textContent = lines.join(" ");
  $("switchingWait").textContent = elapsed + (note ? " · " + note : "");
  $("switching").hidden = false;
  // the card
  const card = $("workCard");
  $("workTitle").textContent = lines.join(" ");
  $("workSpinner").hidden = switching.starting === "done";
  const steps = $("workSteps");
  if (switching.starting) {
    const at = switching.starting === "done" ? STAGES.length : STAGES.indexOf(switching.starting);
    steps.replaceChildren(...STAGES.map((stage, i) => {
      const li = document.createElement("li");
      li.className = i < at ? "done" : i === at ? "now" : "todo";
      li.textContent = stage === "streaming" && state.dubbing ? t("step_streaming_dub") : t("step_" + stage);
      return li;
    }));
    steps.hidden = false;
  } else {
    steps.hidden = true;
  }
  $("workFoot").textContent = [elapsed, note || t("work_hint")].join(" · ");
  card.hidden = switching.dismissed;
  placeWorkCard();
}

// Right above the pressed element (below it when there is no room); on narrow screens, where a run
// scrolls the page to the video, above the video.
function placeWorkCard() {
  const card = $("workCard");
  if (card.hidden) return;
  const narrow = matchMedia("(max-width: 999px)").matches;
  const usable = workAnchor && document.body.contains(workAnchor) && workAnchor.getClientRects().length;
  const anchor = !narrow && usable ? workAnchor : document.querySelector(".player-bar");
  const r = anchor.getBoundingClientRect();
  const w = card.offsetWidth, h = card.offsetHeight, gap = 12;
  const below = r.top - h - gap < 8;
  const top = (below ? r.bottom + gap : r.top - h - gap) + scrollY;
  const width = document.documentElement.clientWidth;
  const left = clamp(r.left + scrollX, scrollX + 8, scrollX + width - w - 8);
  card.style.top = `${top}px`;
  card.style.left = `${left}px`;
  card.style.setProperty("--arrow-x", `${clamp(r.left + scrollX + Math.min(r.width / 2, 40) - left, 16, w - 16)}px`);
  card.classList.toggle("below", below);
}

function hideSwitching() {
  clearInterval(switching.timer);
  Object.assign(switching, { langs: [], dub: "", voice: false, starting: "", liveDelay: 0, timer: 0 });
  $("switching").hidden = true;
  $("workCard").hidden = true;
}

// The start is over (the picture plays, or the first sentence is out): "Ready!" for a moment.
function finishStarting() {
  if (!switching.starting || switching.starting === "done") return;
  switching.starting = "done";
  renderSwitching();
  setTimeout(() => {
    if (switching.starting !== "done") return;
    switching.starting = "";
    if (switching.timer) renderSwitching();
  }, 1600);
}

// Called as sentences and dubbing clips appear: each part of the notice goes once it has happened.
function switchingSeen({ subtitles = null, dubLang = "", pick = "" }) {
  if (!switching.timer) return;
  if (!sync.gated && ((subtitles && Object.values(subtitles).some(Boolean)) || dubLang)) finishStarting();
  if (subtitles) switching.langs = switching.langs.filter((lang) => !subtitles[lang]);
  if (dubLang && dubLang === switching.dub) switching.dub = "";
  if (pick && pick === state.voice) switching.voice = false;
  renderSwitching();
}

// Dubbing picked, changed or switched off, before or during a run. Mid-run the old language stops at
// once and the server dubs the next sentences in the new one.
let lastDub = "en";
function changeDubbing() {
  const dub = selectedDubbing();
  if (dub) lastDub = dub;
  $("dubToggle").checked = !!dub;
  if (!state.volumeTouched) {  // the original sound steps back under the dubbing (9%), full without it
    $("origVolume").value = dub ? DUCKED_VOLUME : 100;
    updateVolumeLabel();
    applyVolume();
  }
  savePrefs();
  if (!state.running) return;
  state.dubbing = dub;
  stopDubbing(false);
  if (dub) showSwitching({ dub, anchor: document.querySelector("input[name=dub]:checked")?.closest("label") });
  else switching.dub = "";
  // Nothing left to show (no subtitles, no dubbing) is not a valid run: then only this page goes quiet.
  if (state.ws?.readyState === WebSocket.OPEN && (dub || selectedSubtitles().length)) {
    state.ws.send(JSON.stringify({ type: "dubbing", dubbing: dub || null }));
  }
}

// ------------------------------------------------------------ source + player
async function analyze() {
  const source = currentSource();
  if (!source) { setStatus("need_link", "error"); return false; }
  savePrefs();
  setStatus("analyzing_short");
  try {
    const res = await fetch(api("/api/analyze"), {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ source }),
    });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || res.statusText);
    showSource(body);
    setStatus("ready_pick");
    return true;
  } catch (e) {
    setStatus(e.message, "error");
    return false;
  }
}

function showSource(info) {
  const sameVideo = state.info && state.info.source === info.source && state.player;
  state.info = info;
  const badge = $("kindBadge");
  badge.textContent = t("kind_" + info.kind);
  badge.className = "badge " + info.kind;
  state.spokenLang = info.language || null;
  renderSourceTitle();
  $("sourceInfo").hidden = false;
  if ($("sourceLocale").value === "auto" && info.spoken && !info.language) {
    setStatus("unsupported_lang", "warn", { tag: info.spoken });
  }
  if (!sameVideo) {
    const play = state.wantPlay;
    loadPlayer(info);
    if (play) playVideo();
  }
}

function renderSourceTitle() {
  const info = state.info;
  if (!info) return;
  const spoken = $("sourceLocale").value === "auto" && state.spokenLang
    ? ` · ${t("detected", { lang: labelOf(state.spokenLang) })}` : "";
  const title = info.kind === "capture" ? t("capture_title") : info.title;
  $("sourceTitle").textContent = title + (info.channel ? ` · ${info.channel}` : "") + spoken;
}

function loadPlayer(info) {
  destroyPlayer();
  const slot = $("player");
  if (info.video_id) {
    slot.innerHTML = `<div id="ytplayer"></div>`;
    state.playerKind = "yt";
    loadYouTubeApi().then(() => {
      state.player = new YT.Player("ytplayer", {
        videoId: info.video_id,
        playerVars: { playsinline: 1, rel: 0, modestbranding: 1 },
        events: {
          onReady: () => {
            state.playerReady = true;
            applyVolume();
            if (sync.gated && !sync.presented && state.info?.kind === "live") state.player.mute();  // waits silently
            if (state.wantPlay) playVideo();
          },
          // 1 playing, 2 paused, 0 ended: the dubbing pauses with the picture
          onStateChange: (e) => {
            if (e.data === 1) { resumeDubbing(); markLiveBase(); }
            else if (e.data === 2 && state.wantPlay) pauseDubbing();  // the viewer paused it (not this page)
          },
        },
      });
    });
  } else if (info.media_url) {
    const video = document.createElement("video");
    video.src = api(info.media_url);
    video.controls = true;
    video.playsInline = true;
    video.preload = "auto";
    video.addEventListener("error", () => setStatus("cant_play", "warn"));
    video.addEventListener("play", resumeDubbing);
    video.addEventListener("pause", () => { if (state.wantPlay && !video.ended) pauseDubbing(); });
    slot.replaceChildren(video);
    state.player = video;
    state.playerKind = "video";
    state.playerReady = true;
    applyVolume();
  } else if (info.kind === "capture" && state.capture) {
    if (state.capture.stream.getVideoTracks().length) {
      const video = document.createElement("video");
      video.srcObject = state.capture.stream;
      video.muted = true;  // the original sound already plays in the shared tab / the room
      video.autoplay = true;
      video.playsInline = true;
      slot.replaceChildren(video);
    } else {
      slot.innerHTML = `<p class="placeholder">🎤</p>`;
    }
    state.playerKind = "capture";
  } else {
    slot.innerHTML = `<p class="placeholder" data-i18n="no_embed">${t("no_embed")}</p>`;
  }
}

function destroyPlayer() {
  if (state.playerKind === "yt" && state.player?.destroy) state.player.destroy();
  state.player = null;
  state.playerKind = null;
  state.playerReady = false;
  state.wantPlay = false;
}

let ytApiPromise = null;
function loadYouTubeApi() {
  if (window.YT?.Player) return Promise.resolve();
  if (!ytApiPromise) {
    ytApiPromise = new Promise((resolve) => {
      window.onYouTubeIframeAPIReady = resolve;
      const s = document.createElement("script");
      s.src = "https://www.youtube.com/iframe_api";
      document.head.appendChild(s);
    });
  }
  return ytApiPromise;
}

function playVideo() {
  state.wantPlay = true;
  if (!state.playerReady || !state.player) return;
  try {
    if (state.playerKind === "yt") {
      // The server restarts a VOD from 0:00, so the picture must too (live: stay at the live edge).
      if (state.info?.kind !== "live") state.player.seekTo(0, true);
      state.player.playVideo();
      checkAutoplay();
    }
    else if (state.playerKind === "video") {
      const video = state.player;
      video.currentTime = 0;
      video.play().catch(() => {  // sound blocked: start muted rather than not at all
        video.muted = true;
        video.play().then(() => setStatus("autoplay_muted", "warn")).catch(() => setStatus("press_play", "warn"));
      });
    }
  } catch { /* player not ready */ }
}

// Browsers may refuse to start a video with sound without a fresh click (the YouTube player then just
// sits there). A muted video is always allowed, so try that; "Original audio" unmutes it.
let autoplayTimer = 0;
function checkAutoplay() {
  clearTimeout(autoplayTimer);
  autoplayTimer = setTimeout(() => {
    const player = state.player;
    if (!state.wantPlay || state.playerKind !== "yt" || !player?.getPlayerState) return;
    const s = player.getPlayerState();
    if (s !== 1 && s !== 3) {  // neither playing nor buffering
      player.mute();
      player.playVideo();
      setStatus("autoplay_muted", "warn");
    }
  }, 2500);
}

function pauseVideo() {
  state.wantPlay = false;
  try {
    if (state.playerKind === "yt") state.player?.pauseVideo();
    else if (state.playerKind === "video") state.player?.pause();
  } catch { /* ignore */ }
}

function applyVolume() {
  const v = Number($("origVolume").value);
  try {
    if (state.playerKind === "yt" && state.playerReady) {
      state.player.setVolume(v);
      if (v > 0 && state.volumeTouched && state.player.isMuted()) state.player.unMute();
    } else if (state.playerKind === "video") {
      state.player.volume = v / 100;
      if (v > 0 && state.volumeTouched) state.player.muted = false;
    }
  } catch { /* ignore */ }
}

// ------------------------------------------------------------ prepare first, then present
// The server reads the audio ahead of the picture; the page holds every sentence until it is
// finished (polished by the editor agent) and shows it at its moment, so the viewer sees whole,
// calm sentences and hears the dubbing with them, never text rewriting itself on screen.
// The picture itself waits too: it starts only once the first finished sentence (and, with dubbing
// on, its dubbing) has arrived, plus `ready_margin` seconds, so picture, subtitles and voice match.
//   VOD / file: held at 0:00, then played from 0:00. Offsets are seconds into the video.
//   live YouTube: played muted until the server starts reading; that moment's position is the
//     server's second 0 (`base`), and the picture waits there. When ready it plays from just before
//     the first sentence, as far behind the broadcast as the preparation took.
//   tab / screen / mic: no picture to hold back; sentences show as they are finished.
// With dubbing on, each subtitle appears when its sentence is spoken (the audio names its sentences).
const DUB_GRACE = 8;  // s a due sentence waits for its dubbing before it shows without it

const sync = {
  pending: [],        // finished sentences waiting for their moment, in order
  held: new Map(),    // id -> { msg, at }: recognised, waiting for the editor's version
  clips: [],          // scheduled dubbing { at, ids, starts, shares, next }, in audio-clock order
  claimed: new Set(), // sentence ids a scheduled clip will speak
  dubGen: 0,          // bumped when queued dubbing is dropped: clips decoded after that are ignored
  base: null,         // player time of the server's second 0 (null: no picture to line up with)
  gated: false,       // this run's picture waits until subtitles and dubbing are ready
  presented: false,   // the picture has started
  streamAt: 0,        // when the server started reading (performance clock, s)
  readySince: 0,      // when the first sentence (and its dubbing) became ready
  audioHold: [],      // dubbing that arrived before the picture started
  replay: null,       // { target, at }: replay audioHold once the player shows `target`
  ticker: null, holdUntil: 0, clockAt: 0,
};

const isLiveLike = () => state.info?.kind === "live" || state.info?.kind === "capture";
const nowS = () => performance.now() / 1000;
const onTimeline = () => sync.base != null && !!state.player && state.playerReady;

function videoTime() {
  try {
    if (state.playerKind === "yt") return state.player.getCurrentTime();
    if (state.playerKind === "video") return state.player.currentTime;
  } catch { /* player not ready */ }
  return null;
}

// Seconds until the picture reaches `offset` (negative: already past it). null: no timeline, show now.
function untilOffset(offset) {
  if (!onTimeline() || offset == null) return null;
  const t = videoTime();
  return t == null ? null : sync.base + offset - t;
}

function resetTimeline() {
  clearInterval(sync.ticker);
  Object.assign(sync, { pending: [], held: new Map(), clips: [], base: null, gated: false, presented: false,
    streamAt: 0, readySince: 0, audioHold: [], replay: null, ticker: null, holdUntil: 0, clockAt: 0 });
  sync.claimed.clear();
}

function startTimeline() {
  resetTimeline();
  sync.ticker = setInterval(flushTimeline, 100);
}

// The server started reading. VOD: second 0 is 0:00. Live: second 0 is where the (muted) player is now.
function onStreamStart() {
  sync.streamAt = nowS();
  if (!sync.gated) return;
  if (state.info?.kind !== "live") { sync.base = 0; return; }
  markLiveBase();
}

function markLiveBase() {
  // only before the start: afterwards a live stream without a rewind window has no timeline (base
  // null) on purpose, and pausing it here on a later "playing" event would stop the video for good
  if (sync.presented || sync.base != null || !sync.streamAt || state.playerKind !== "yt" || !state.playerReady) return;
  try {
    if (state.player.getPlayerState() !== 1) return;  // not playing yet: try again when it does
    sync.base = state.player.getCurrentTime() - (nowS() - sync.streamAt);
    state.player.pauseVideo();                        // wait here until subtitles and dubbing are ready
  } catch { /* player not ready */ }
}

// Ready: the first finished sentence is here and, with dubbing on, some dubbing too.
function presentationReady() {
  return sync.pending.length > 0 && (!state.dubbing || sync.audioHold.length > 0);
}

function maybePresent(now) {
  if (!sync.gated || sync.presented || !sync.streamAt) return;
  if (presentationReady()) sync.readySince ||= now;
  const margin = Number(state.config?.ready_margin) || 0;
  const cap = Number(state.config?.ready_wait) || 60;
  if ((sync.readySince && now - sync.readySince >= margin) || now - sync.streamAt >= cap) present();
}

function present() {
  sync.presented = true;
  const first = sync.pending[0];
  let target = 0;
  if (state.info?.kind === "live" && sync.base != null) {
    target = Math.max(0, sync.base + (first ? first.offset : 0) - 1);
    try { state.player.seekTo(target, true); } catch { /* ignore */ }
    const behind = Math.round(nowS() - sync.streamAt - (first ? first.offset : 0) + 1);
    if (switching.timer && behind > 0) switching.liveDelay = behind;
    if (!state.volumeTouched || Number($("origVolume").value) > 0) { try { state.player.unMute(); } catch { /* ignore */ } }
  }
  playVideo();
  sync.replay = { target, at: nowS() };
  finishStarting();
  setTimeout(() => { if (switching.liveDelay) { switching.liveDelay = 0; renderSwitching(); } }, 6000);
  if (state.running) setStatus("st_streaming_limit", "", { n: state.config.max_minutes });
}

// Dubbing held back for the start goes on once the player really shows the start position, so each
// clip is scheduled against the right picture time (a live seek takes a moment).
function replayHeldAudio(now) {
  const r = sync.replay;
  if (!r) return;
  const t = videoTime();
  const expected = r.target + Math.max(0, now - r.at - 0.5);
  if (t == null || (Math.abs(t - expected) > 2.5 && now - r.at < 4)) return;
  if (state.info?.kind === "live" && Math.abs(t - expected) > 10) sync.base = null;  // no rewind window
  sync.replay = null;
  const held = sync.audioHold;
  sync.audioHold = [];
  held.forEach(queueDubbing);
}

function addPending(line) {
  line.arrivedAt = nowS();
  sync.pending.push(line);
}

const dubbingLeads = () => !!(state.running && state.dubbing && state.audio.ctx);

function flushTimeline() {
  const now = nowS();
  for (const [id, h] of sync.held) {  // the editor is late: show the sentence as recognised
    if (now - h.at < HOLD_MAX) break;
    sync.held.delete(id);
    addPending(h.msg);
  }
  if (sync.gated && !sync.presented) { maybePresent(now); return; }  // nothing shows before the picture
  replayHeldAudio(now);
  if (state.running && onTimeline() && now - sync.clockAt >= 1 && state.ws?.readyState === WebSocket.OPEN) {
    sync.clockAt = now;  // the server keeps its read-ahead in step with the picture
    const t = videoTime();
    if (t != null) state.ws.send(JSON.stringify({ type: "clock", t: Math.max(0, t - sync.base) }));
  }
  if (dubbingLeads()) flushWithDubbing(now);
  else flushPaced(now);
}

const isDue = (line) => { const wait = untilOffset(line.offset); return wait == null || wait <= 0.25; };

// No dubbing: one sentence at a time, at its moment, staying about as long as it took to say
// (shorter when sentences queue up, so the subtitles never fall further behind).
function flushPaced(now) {
  if (now < sync.holdUntil || !sync.pending.length || !isDue(sync.pending[0])) return;
  const line = sync.pending.shift();
  const said = clamp(Number(line.duration) || 2, 1.5, 6);
  const steps = showFinal(line, said);
  const hold = Math.max(said, steps * PIECE_MIN);
  const backlog = sync.pending.length;
  sync.holdUntil = now + (backlog > 1 ? Math.max(1, hold / backlog) : hold);
}

// Dubbing on: a sentence shows when its dubbing reaches it. A sentence no clip will speak (no text
// in the dubbing language, a failed or dropped clip) shows once it is due and has waited DUB_GRACE.
function flushWithDubbing(now) {
  const t = state.audio.ctx.currentTime;  // freezes while the video (and so the dubbing) is paused
  const showBefore = (id) => {  // older sentences nobody will speak go first, in order
    while (sync.pending.length && sync.pending[0].id < id && !sync.claimed.has(sync.pending[0].id)) {
      showFinal(sync.pending.shift(), 2);
    }
  };
  for (const clip of sync.clips) {
    if (t < clip.at) break;
    while (clip.next < clip.ids.length && t >= clip.at + clip.starts[clip.next]) {
      const id = clip.ids[clip.next];
      showBefore(id);
      const k = sync.pending.findIndex((l) => l.id === id);
      if (k >= 0) showFinal(sync.pending.splice(k, 1)[0], clip.shares[clip.next]);
      sync.claimed.delete(id);
      clip.next += 1;
    }
  }
  sync.clips = sync.clips.filter((c) => c.next < c.ids.length);
  for (const line of [...sync.pending]) {
    if (sync.claimed.has(line.id)) continue;
    if (!line.dueAt && isDue(line)) line.dueAt = now;
    if (line.dueAt && now - line.dueAt >= DUB_GRACE) {
      showBefore(line.id);
      const k = sync.pending.indexOf(line);
      if (k >= 0) showFinal(sync.pending.splice(k, 1)[0], 2);
    }
  }
}

// Returns how many two-line pieces the sentence took on the video (long sentences are split).
function showFinal(line, seconds) {
  for (const [lang, text] of Object.entries(line.subtitles)) addLine(lang, line.id, text, line.refined);
  switchingSeen({ subtitles: line.subtitles });
  return showOverlay(line.subtitles, seconds);
}

// ------------------------------------------------------------ run
function start() {
  $("endedNote").hidden = true;
  const source = state.capture ? `capture:${state.capture.mode === "screen" ? "tab" : state.capture.mode}` : currentSource();
  const subtitles = selectedSubtitles();
  const dubbing = selectedDubbing();
  if (!source) { setStatus("need_link", "error"); return; }
  if (!subtitles.length && !dubbing) { setStatus("need_output", "error"); return; }
  showStage();
  if (!state.volumeTouched) {  // duck the original voice under the dubbing by default
    $("origVolume").value = dubbing ? DUCKED_VOLUME : 100;
    updateVolumeLabel();
    applyVolume();
  }
  savePrefs();
  unlockAudio();           // must happen inside the click handler (autoplay policy)
  buildLanes(subtitles);
  startTimeline();
  stopDubbing();
  state.dubbing = dubbing;
  state.voice = selectedVoice();
  state.hadError = false;
  state.timeUp = false;
  $("briefing").hidden = true;
  setRunning(true);
  setStatus("connecting");
  hideSwitching();
  showSwitching({ starting: "connecting" });
  // The picture waits for subtitles and dubbing. VOD: held at 0:00. Live: plays muted until the
  // server starts reading (that position becomes the start), then waits there.
  sync.gated = !state.capture && (state.playerKind === "yt" || state.playerKind === "video");
  if (sync.gated && state.info?.kind === "live") {
    try { state.player?.mute?.(); } catch { /* not ready: muted in onReady */ }
    playVideo();
  } else if (sync.gated) {
    pauseVideo();
  }

  state.runId += 1;
  const run = state.runId;
  const send = () => {
    state.ws.send(JSON.stringify({
      type: "start", run,
      config: { source, source_locale: $("sourceLocale").value, subtitles, dubbing: dubbing || null, voice: state.voice,
                visitor: visitorId() },
    }));
    // Tab / screen capture: the audio follows the start message on the same socket.
    if (state.capture) pumpCapture(run).catch((e) => console.warn("capture failed", e));
  };
  if (state.ws && state.ws.readyState === WebSocket.OPEN) { send(); return; }
  const ws = new WebSocket(wsUrl());
  state.ws = ws;
  ws.onopen = send;
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.run !== undefined && msg.run !== state.runId) return;  // late message from an earlier run
    handleMessage(msg);
  };
  ws.onclose = () => {
    if (state.ws === ws) state.ws = null;
    if (state.running) { setStatus("conn_closed", "error"); finishRun(); showEnded(); }
  };
}

function stop() {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) state.ws.send(JSON.stringify({ type: "stop" }));
  finishRun();
  setStatus("stopped");
}

function finishRun(pause = true) {
  clearInterval(state.tailTimer);
  hideSwitching();
  setRunning(false);
  resetTimeline();
  if (pause) pauseVideo();
  stopDubbing();
  releaseCapture();
}

// The public demo's two cost guards, said plainly in a popup: every run stops after
// MAX_SESSION_MINUTES (refresh to watch more), and at most MAX_SESSIONS people translate at once.
// The translation stopped by itself (an error, the connection, the time limit): say so on the video,
// where the viewer is looking. The video is paused; playing it again plays only the original.
function showEnded() {
  $("endedText").textContent = $("status").textContent;
  $("endedNote").hidden = false;
}

function showTimeUp(minutes) {
  state.timeUp = true;
  finishRun();
  setStatus("st_time_up", "error", { n: minutes });
  showEnded();
  showDialog({ title: "time_up_title", body: "time_up_body", vars: { n: minutes }, refresh: true });
}

function showBusy(max) {
  setStatus("busy_status", "error", { max });
  showDialog({ title: "busy_title", body: "busy_body", vars: { max }, refresh: false });
  refreshUsage();
}

function showDialog(d) {
  state.dialog = d;
  fillDialog();
  const dialog = $("timeUp");
  if (dialog.showModal && !dialog.open) dialog.showModal();
  else dialog.setAttribute("open", "");
}

function fillDialog() {  // also on a UI language change
  const d = state.dialog;
  $("timeUpTitle").textContent = t(d.title, d.vars);
  $("timeUpBody").textContent = t(d.body, d.vars);
  $("timeUpRefresh").hidden = !d.refresh;
}

function handleMessage(msg) {
  switch (msg.type) {
    case "time_limit":
      showTimeUp(msg.minutes);
      break;
    case "status":
      if (msg.state === "ended" && state.timeUp) {
        finishRun();
      } else if (msg.state === "ended") {
        for (const h of sync.held.values()) addPending(h.msg);  // the editor won't answer now
        sync.held.clear();
        if (state.running && !state.hadError && (onTimeline() || sync.pending.length)) {
          // The server is done, the presentation isn't: keep showing the queued sentences and
          // dubbing at their moments, then finish without stopping the video.
          setStatus("tail");
          clearInterval(state.tailTimer);
          state.tailTimer = setInterval(() => {
            const a = state.audio;
            const dubbingLeft = a.ctx && a.nextAt > a.ctx.currentTime;
            if (!sync.pending.length && !sync.clips.length && !dubbingLeft) finishRun(false);
          }, 1000);
        } else {
          const broke = state.running && state.hadError;
          if (state.running && !state.hadError) setStatus("finished");
          finishRun();
          if (broke) showEnded();
        }
      } else {
        if (switching.starting && switching.starting !== "done" && STAGES.includes(msg.state)) { switching.starting = msg.state; renderSwitching(); }
        if (msg.state === "streaming" && sync.gated && !sync.presented) {
          setStatus("st_preparing");
        } else if (msg.state === "streaming" && state.config?.max_minutes) {
          setStatus("st_streaming_limit", "", { n: state.config.max_minutes });
        } else {
          setStatus(I18N.en["st_" + msg.state] !== undefined ? "st_" + msg.state : msg.state);
        }
        if (msg.state === "streaming") onStreamStart();
      }
      break;
    case "source":
      showSource(msg.info);
      if (msg.info.kind === "live") playVideo();  // live: join at once
      break;
    case "briefing":
      renderBriefing(msg);
      break;
    case "subtitles":  // the server confirmed a language change mid-run
      buildLanes(msg.subtitles, true);
      break;
    case "final":
      if (msg.lang && msg.lang !== "auto" && msg.lang !== state.spokenLang) { state.spokenLang = msg.lang; renderSourceTitle(); }
      if (msg.polish) sync.held.set(msg.id, { msg, at: nowS() });  // shown once the editor has finished it
      else addPending(msg);
      break;
    case "refined": {
      const held = sync.held.get(msg.id);
      if (held) {
        for (const [id, h] of sync.held) {  // in order: anything older goes first
          if (id >= msg.id) break;
          sync.held.delete(id);
          addPending(h.msg);
        }
        sync.held.delete(msg.id);
        addPending({ ...held.msg, subtitles: { ...held.msg.subtitles, ...msg.subtitles }, refined: !!msg.changed });
        break;
      }
      if (!msg.changed) break;
      const waiting = sync.pending.find((p) => p.id === msg.id);
      if (waiting) waiting.subtitles = { ...waiting.subtitles, ...msg.subtitles };  // not on screen yet
      else for (const [lang, text] of Object.entries(msg.subtitles)) refineLine(lang, msg.id, text);
      break;
    }
    case "audio":
      queueDubbing(msg);
      break;
    case "warning":
      console.warn(msg.message);
      setStatus(msg.message, "warn");
      break;
    case "error":
      state.hadError = true;
      if (msg.busy) showBusy(msg.max);
      else setStatus(msg.message, "error");
      break;
  }
}

// ------------------------------------------------------------ tab / screen capture
// "Any video playing on screen": the viewer shares a browser tab (or the screen with system audio);
// this page turns the shared sound into 16 kHz mono 16-bit PCM and streams it to the server over
// the run's WebSocket, where it replaces yt-dlp/ffmpeg. Like a live stream there is no timeline
// to line up with, so subtitles and dubbing play as soon as they arrive.
// mode: "screen" (a shared tab / screen), "mic" or "camera" (the phone's microphone, with or
// without the camera picture). All three stream the same PCM to the server.
const CAPTURE_RATE = 16000;
const CAPTURE_FRAME = CAPTURE_RATE / 10;  // samples per WebSocket frame (100 ms)

// Mixes the channels to mono and decimates with a box filter (each output sample = mean of the
// input samples it covers). The AudioWorklet below runs this same function.
function makeDownsampler(inRate, outRate, frameSize, onFrame) {
  const ratio = inRate / outRate;
  let pos = 0, acc = 0, n = 0, filled = 0;
  let out = new Int16Array(frameSize);
  return (channels) => {
    const len = channels.length ? channels[0].length : 0;
    for (let i = 0; i < len; i++) {
      let v = 0;
      for (const ch of channels) v += ch[i];
      acc += v / channels.length;
      n += 1;
      pos += 1;
      if (pos >= ratio) {
        pos -= ratio;
        const s = Math.max(-1, Math.min(1, acc / n));
        acc = 0;
        n = 0;
        out[filled++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (filled === frameSize) { onFrame(out); out = new Int16Array(frameSize); filled = 0; }
      }
    }
  };
}

const CAPTURE_WORKLET = `${makeDownsampler.toString()}
class CaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const { outRate, frameSize } = options.processorOptions;
    this.push = makeDownsampler(sampleRate, outRate, frameSize, (f) => this.port.postMessage(f, [f.buffer]));
  }
  process(inputs) {
    if (inputs[0] && inputs[0].length) this.push(inputs[0]);
    return true;
  }
}
registerProcessor("capture-processor", CaptureProcessor);`;

async function startCapture(mode = "screen") {
  const md = navigator.mediaDevices;
  if (mode === "screen" && !md?.getDisplayMedia) { setStatus("capture_unsupported", "error"); return; }
  if (mode !== "screen" && !md?.getUserMedia) { setStatus("mic_unsupported", "error"); return; }
  if (!selectedSubtitles().length && !selectedDubbing()) { setStatus("need_output", "error"); return; }
  if (state.running) stop();
  unlockAudio();  // inside the click, before any await (browser autoplay rule)
  let stream;
  try {
    if (mode === "screen") {
      // Keep this page out of the picker (it would hear its own dubbing) and offer system audio
      // when a whole screen is shared, for videos playing outside the browser.
      stream = await md.getDisplayMedia({
        video: true, audio: true, selfBrowserSurface: "exclude", systemAudio: "include",
      });
    } else {
      // Echo cancellation keeps our own dubbing (played by this page) out of the microphone.
      stream = await md.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: mode === "camera" ? { facingMode: "environment" } : false,
      });
    }
  } catch (e) {
    if (mode === "screen") setStatus("ready");  // the viewer closed the share dialog
    else setStatus(e?.name === "NotAllowedError" ? "mic_denied" : "mic_unsupported", "error");
    return;
  }
  if (!stream.getAudioTracks().length) {
    stream.getTracks().forEach((track) => track.stop());
    setStatus("capture_no_audio", "error");
    return;
  }
  state.capture = { stream, ctx: null, node: null, mode };
  markSource();
  // "Stop sharing" in the browser bar ends the run like the Stop button.
  stream.getTracks().forEach((track) => track.addEventListener("ended", () => {
    if (state.capture?.stream === stream) stop();
  }));
  $("mediaSelect").value = "";
  start();
}

async function pumpCapture(run) {
  const cap = state.capture;
  if (!cap || cap.ctx) return;
  const send = (frame) => {
    if (state.capture === cap && state.running && state.runId === run && state.ws?.readyState === WebSocket.OPEN) {
      state.ws.send(frame.buffer);
    }
  };
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  cap.ctx = ctx;
  let node;
  try {
    const url = URL.createObjectURL(new Blob([CAPTURE_WORKLET], { type: "text/javascript" }));
    try { await ctx.audioWorklet.addModule(url); } finally { URL.revokeObjectURL(url); }
    if (state.capture !== cap) return;  // stopped while the worklet was loading
    node = new AudioWorkletNode(ctx, "capture-processor",
      { processorOptions: { outRate: CAPTURE_RATE, frameSize: CAPTURE_FRAME } });
    node.port.onmessage = (e) => send(e.data);
  } catch {
    if (state.capture !== cap) return;
    // No AudioWorklet (old browser): ScriptProcessorNode is deprecated but still works.
    node = ctx.createScriptProcessor(4096, 2, 1);
    const push = makeDownsampler(ctx.sampleRate, CAPTURE_RATE, CAPTURE_FRAME, send);
    node.onaudioprocess = (e) =>
      push(Array.from({ length: e.inputBuffer.numberOfChannels }, (_, c) => e.inputBuffer.getChannelData(c)));
  }
  cap.node = node;
  // A processing node only runs while connected to the speakers; a zero gain keeps it silent.
  const mute = ctx.createGain();
  mute.gain.value = 0;
  ctx.createMediaStreamSource(cap.stream).connect(node);
  node.connect(mute);
  mute.connect(ctx.destination);
  if (ctx.state === "suspended") await ctx.resume();
}

// ------------------------------------------------------------ photo → description (phone mode)
// The browser shrinks the photo (long side 1280 px, JPEG) before sending, so uploads stay small
// on a phone connection; the server answers with text and the same text spoken.
async function describePhoto(file) {
  if (!file) return;
  const lang = selectedDubbing() || selectedSubtitles()[0] || uiLang;
  setStatus("describing");
  try {
    const img = await createImageBitmap(file);
    const scale = Math.min(1, 1280 / Math.max(img.width, img.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
    const pic = document.createElement("img");
    pic.src = dataUrl;
    pic.alt = t("photo_title");
    pic.className = "photo";
    $("player").replaceChildren(pic);
    state.playerKind = "photo";
    showStage();
    const res = await fetch(api("/api/describe"), {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ image_b64: dataUrl.split(",")[1], media_type: "image/jpeg", lang }),
    });
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || res.statusText);
    buildLanes([lang]);
    addLine(lang, "photo", body.text);
    showOverlay({ [lang]: body.text });
    playClip(body.audio_b64);
    setStatus("described");
  } catch (e) {
    setStatus(e.message || String(e), "error");
  }
}

// Phones and narrow windows stack the settings above the video: bring the video into view.
function showStage() {
  if (matchMedia("(max-width: 999px)").matches) {
    document.querySelector(".stage").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function playClip(b64) {
  const a = state.audio;
  if (!a.ctx || !b64) return;
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  a.ctx.decodeAudioData(bytes.buffer).then((buffer) => {
    const src = a.ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(a.gain);
    src.start();
  }).catch((e) => console.warn("could not play the description", e));
}

// Lights YouTube, or Tab or Screen while a tab / screen is being shared.
function markSource() {
  const active = state.capture?.mode === "screen" ? "screen" : "youtube";
  document.querySelectorAll("#sourceToggle button").forEach((b) => {
    b.classList.toggle("active", b.dataset.source === active);
    b.setAttribute("aria-pressed", String(b.dataset.source === active));
  });
}

// Each chip list shows one row; ▾ on the right opens the rest. The arrow only shows when there
// is a second row (it depends on the width and the UI language, so it is measured).
function setupFolds() {
  document.querySelectorAll(".fold").forEach((fold) => {
    const chips = fold.querySelector(".chips");
    const btn = fold.querySelector(".fold-btn");
    const update = () => {
      const tops = [...chips.children].map((c) => c.offsetTop);  // folded, chosen chips move first
      btn.hidden = !tops.length || Math.max(...tops) - Math.min(...tops) <= 4;
      btn.setAttribute("aria-label", t("more"));
    };
    btn.addEventListener("click", () => {
      const open = fold.classList.toggle("collapsed") === false;
      btn.setAttribute("aria-expanded", String(open));
    });
    if (window.ResizeObserver) new ResizeObserver(update).observe(chips);
    new MutationObserver(update).observe(chips, { childList: true, subtree: true, characterData: true });
  });
}

function releaseCapture() {
  const cap = state.capture;
  if (!cap) return;
  state.capture = null;
  markSource();
  cap.stream.getTracks().forEach((track) => track.stop());
  if (cap.ctx) cap.ctx.close().catch(() => { /* already closed */ });
  if (state.playerKind === "capture") {
    $("player").innerHTML = `<p class="placeholder" data-i18n="${PLACEHOLDER}">${t(PLACEHOLDER)}</p>`;
    state.playerKind = null;
  }
}

// ------------------------------------------------------------ subtitles
function makeLane(lang) {
  const lane = document.createElement("article");
  lane.className = "lane";
  lane.innerHTML = `<h2>${labelOf(lang)}</h2><div class="lines"></div>`;
  return { el: lane, lines: lane.querySelector(".lines") };
}

// keep = true (languages changed mid-run): lanes that stay keep their lines.
function buildLanes(langs, keep = false) {
  const old = keep ? state.lanes : {};
  state.subtitles = langs;
  state.lanes = Object.fromEntries(langs.map((lang) => [lang, old[lang] || makeLane(lang)]));
  const root = $("lanes");
  root.className = `lanes n${Math.min(langs.length, 3)}`;
  root.replaceChildren(...langs.map((lang) => state.lanes[lang].el));
  if (!keep) for (const lang of Object.keys(overlayText)) { delete overlayText[lang]; delete overlayPiece[lang]; }
  renderOverlay();
}

function addLine(lang, id, text, refined = false) {
  const lane = state.lanes[lang];
  if (!lane || !text) return;
  const p = document.createElement("p");
  p.dir = "auto";
  p.dataset.id = id;
  p.textContent = text;
  if (refined) { p.classList.add("refined"); p.title = t("refined_title"); }
  lane.lines.appendChild(p);
  while (lane.lines.children.length > MAX_LINES) lane.lines.firstChild.remove();
  [...lane.lines.children].forEach((el, i, all) => el.classList.toggle("old", i < all.length - 1));
}

function refineLine(lang, id, text) {
  const p = state.lanes[lang]?.lines.querySelector(`p[data-id="${id}"]`);
  if (!p || !text || p.textContent === text) return;
  p.textContent = text;
  p.classList.add("refined", "flash");
  p.title = t("refined_title");
  if (p === p.parentElement.lastElementChild) showOverlay({ [lang]: text }, 2);
}

// ------------------------------------------------------------ subtitles on the video
// A box over the picture with every chosen language. The words update live; where the box sits
// and how big it is are the viewer's choice: drag it to move, drag its corner to resize, or use the
// A−/A+/↑/↓ buttons. Saved per browser. x and width are fractions of the video width; y is
// where the box sits in the free height (0 = top edge, 1 = bottom edge, so it never runs off the
// picture whatever its size). The text size is a share of the video width (cqw), so it scales with
// the player and in full screen.
const OVERLAY_KEY = "live-translator-overlay-v2";  // v2: y became a share of the free height
const OVERLAY_DEFAULT = { x: 0.05, y: 0.92, w: 0.9, size: 3 };
const overlayBox = { ...OVERLAY_DEFAULT };
const overlayText = {};
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function loadOverlayBox() {
  try { Object.assign(overlayBox, JSON.parse(localStorage.getItem(OVERLAY_KEY)) || {}); } catch { /* ignore */ }
}
function saveOverlayBox() {
  try { localStorage.setItem(OVERLAY_KEY, JSON.stringify(overlayBox)); } catch { /* ignore */ }
}

function placeOverlay() {
  const el = $("overlay");
  el.style.left = `${overlayBox.x * 100}%`;
  el.style.top = `${overlayBox.y * 100}%`;
  el.style.transform = `translateY(${-overlayBox.y * 100}%)`;
  el.style.width = `${overlayBox.w * 100}%`;
  el.style.setProperty("--overlay-size", overlayBox.size);
}

// The A−/A+/↑/↓ buttons: one step each (null = back to the default box), then a short preview.
function nudgeOverlay(step) {
  if (!step) Object.assign(overlayBox, OVERLAY_DEFAULT);
  else {
    overlayBox.size = clamp(overlayBox.size + (step.size || 0), 1.5, 8);
    overlayBox.y = clamp(Math.round((overlayBox.y + (step.y || 0)) * 100) / 100, 0, 1);
  }
  placeOverlay();
  saveOverlayBox();
  previewOverlay();
}

// Before any subtitles arrive the box is hidden, so moving a slider shows a sample for a moment.
let overlayPreviewTimer = 0;
function previewOverlay() {
  clearTimeout(overlayPreviewTimer);
  overlayPreviewTimer = setTimeout(() => { overlayPreviewTimer = 0; renderOverlay(); }, 2000);
  renderOverlay();
}

// Lines per language on the video, picked by the viewer (1-4, "−  2  +"), the same for every
// language. A longer sentence is shown in pieces that fit, one after another.
let overlayLines = 2;
const lineBudget = (n) => Array(Math.max(n, 1)).fill(overlayLines);

function setOverlayLines(n) {
  overlayLines = clamp(n, 1, 4);
  $("linesValue").textContent = overlayLines;
  savePrefs();
  if (overlayLangs().length) showOverlay({}, 3);  // re-split what is on screen now
  else previewOverlay();
}
const overlayPiece = {};  // lang -> the piece on screen now
let overlayPieceTimer = 0;

function overlayLangs() {
  return (state.subtitles || []).filter((lang) => overlayText[lang]);
}

function renderOverlay() {
  const langs = overlayLangs();
  const budget = lineBudget(langs.length);
  // two or three languages: each line gets its own background tint so they are easy to tell apart
  const lines = langs.map((lang, i) => ({ text: overlayPiece[lang] ?? overlayText[lang], max: budget[i], more: i > 0,
                                          slot: langs.length > 1 ? i + 1 : 0 }));
  if (!lines.length && overlayPreviewTimer) lines.push({ text: t("overlay_preview") });
  if (!$("overlayToggle").checked || !lines.length) { $("overlay").hidden = true; return; }
  $("overlayText").replaceChildren(...lines.map((line) => {
    const p = document.createElement("p");
    p.dir = "auto";
    p.textContent = line.text;
    p.className = [line.more ? "more" : "", line.slot ? "l" + line.slot : ""].join(" ").trim();
    if (line.max) p.style.webkitLineClamp = String(line.max);
    return p;
  }));
  $("overlay").hidden = false;
}

// Splits `text` into pieces that each fit `lines` lines of the box on the video (measured, so it
// follows the box size and the viewer's text size). Words stay whole; CJK text breaks anywhere.
function splitToFit(text, lines, more) {
  const box = $("overlay");
  if (!$("overlayToggle").checked) return [text];
  const wasHidden = box.hidden;
  box.hidden = false;
  const probe = document.createElement("p");
  probe.className = "probe" + (more ? " more" : "");
  probe.dir = "auto";
  $("overlayText").appendChild(probe);
  const lineHeight = parseFloat(getComputedStyle(probe).lineHeight);
  const fits = (s) => { probe.textContent = s; return probe.scrollHeight <= lineHeight * lines + 2; };
  const pieces = [];
  if (!(lineHeight > 0) || fits(text)) pieces.push(text);
  else {
    const words = /\s/.test(text.trim()) ? text.match(/\S+\s*/g) : Array.from(text);
    let cur = "";
    for (const w of words) {
      if (cur && !fits(cur + w)) { pieces.push(cur.trim()); cur = w; } else cur += w;
    }
    if (cur.trim()) pieces.push(cur.trim());
  }
  probe.remove();
  box.hidden = wasHidden;
  return pieces;
}

// Shows a sentence on the video over `seconds`; returns how many pieces it took.
function showOverlay(subtitles, seconds = 2) {
  for (const [lang, text] of Object.entries(subtitles)) if (text) overlayText[lang] = text;
  clearTimeout(overlayPieceTimer);
  const langs = overlayLangs();
  const budget = lineBudget(langs.length);
  const pieces = langs.map((lang, i) => splitToFit(overlayText[lang], budget[i], i > 0));
  const steps = Math.max(1, ...pieces.map((p) => p.length));
  const each = Math.max(PIECE_MIN, seconds / steps);
  let step = 0;
  const next = () => {
    langs.forEach((lang, i) => { overlayPiece[lang] = pieces[i][Math.min(step, pieces[i].length - 1)]; });
    renderOverlay();
    if (++step < steps) overlayPieceTimer = setTimeout(next, each * 1000);
  };
  next();
  return steps;
}

function dragOverlay(e) {
  const el = $("overlay");
  const wrap = el.parentElement.getBoundingClientRect();
  const resizing = !!e.target.closest(".overlay-grip");
  const start = { px: e.clientX, py: e.clientY, ...overlayBox };
  el.setPointerCapture(e.pointerId);
  el.classList.add("dragging");
  e.preventDefault();
  const move = (ev) => {
    const dx = (ev.clientX - start.px) / wrap.width;
    const dy = (ev.clientY - start.py) / wrap.height;
    if (resizing) {  // the corner: wider to the right, bigger text downwards
      overlayBox.w = clamp(start.w + dx, 0.2, 1 - overlayBox.x);
      overlayBox.size = clamp(start.size + dy * 8, 1.5, 8);
    } else {
      overlayBox.x = clamp(start.x + dx, 0, 1 - overlayBox.w);
      const free = wrap.height - el.offsetHeight;  // y is a share of the height the box can move in
      if (free > 0) overlayBox.y = clamp(start.y + (ev.clientY - start.py) / free, 0, 1);
    }
    placeOverlay();
  };
  const end = () => {
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerup", end);
    el.removeEventListener("pointercancel", end);
    el.classList.remove("dragging");
    saveOverlayBox();
  };
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
}

// The player's own full screen would hide our subtitles, so the whole video box goes full screen.
function toggleFullscreen() {
  const wrap = $("overlay").parentElement;
  if (document.fullscreenElement) document.exitFullscreen();
  else wrap.requestFullscreen?.().catch(() => {});
}

function renderBriefing(msg) {
  $("briefingTopic").textContent = msg.topic;
  $("briefingGlossary").replaceChildren(...msg.glossary.map((g) => {
    const chip = document.createElement("span");
    chip.innerHTML = `${escapeHtml(g.term)} <small>${escapeHtml(g.note)}</small>`;
    return chip;
  }));
  $("briefing").hidden = false;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ------------------------------------------------------------ dubbing (Web Audio)
function unlockAudio() {
  const a = state.audio;
  if (!a.ctx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    a.ctx = new Ctx();
    a.gain = a.ctx.createGain();
    a.gain.gain.value = Number($("dubVolume").value) / 100;
    a.gain.connect(a.ctx.destination);
  }
  if (a.ctx.state === "suspended") a.ctx.resume();
}

function queueDubbing(msg) {
  const a = state.audio;
  if (!a.ctx || msg.lang !== state.dubbing || (msg.pick && msg.pick !== state.voice)) return;
  if (sync.gated && (!sync.presented || sync.replay)) { sync.audioHold.push(msg); return; }  // the picture hasn't started
  a.voice = { provider: msg.provider, voice: msg.voice, speaker: msg.speaker };
  const bytes = Uint8Array.from(atob(msg.audio_b64), (c) => c.charCodeAt(0));
  const run = state.runId, gen = sync.dubGen;
  // Decode in arrival order: decodeAudioData promises can resolve out of order.
  a.chain = a.chain.then(() => a.ctx.decodeAudioData(bytes.buffer)).then((buffer) => {
    if (!state.running || state.runId !== run || gen !== sync.dubGen || msg.lang !== state.dubbing) return;
    const now = a.ctx.currentTime;
    const wait = untilOffset(msg.offset);  // speak when the speaker does, not when the audio arrives
    if (wait != null && wait < -MAX_DUB_BACKLOG) return;  // long past on the picture: its subtitles show without it
    const due = now + Math.max(0, wait ?? 0);
    let late = Math.max(0, a.nextAt - due);  // still speaking earlier lines
    if (late > MAX_DUB_BACKLOG) {            // hopelessly behind: drop what is queued and restart
      stopDubbing(false);
      late = 0;
    }
    const src = a.ctx.createBufferSource();
    src.buffer = buffer;
    src.playbackRate.value = late > 4 ? 1.15 : 1;
    src.connect(a.gain);
    const at = Math.max(now + 0.05, a.nextAt, due);
    src.start(at);
    const length = buffer.duration / src.playbackRate.value;
    a.nextAt = at + length;
    a.sources.add(src);
    src.onended = () => { a.sources.delete(src); updateDubMeter(); };
    scheduleClipSubtitles(at, length, msg);
    switchingSeen({ dubLang: msg.lang, pick: msg.pick || state.voice });
    updateDubMeter();
  }).catch((e) => console.warn("dubbing decode failed", e));
}

// The subtitles of a clip's sentences appear as the clip reaches them (by their share of its text).
function scheduleClipSubtitles(at, length, msg) {
  const ids = (msg.ids || []).filter((id) => !sync.claimed.has(id));
  if (!ids.length) return;
  const sizes = ids.map((id) => {
    const line = sync.pending.find((l) => l.id === id) || sync.held.get(id)?.msg;
    return Math.max(1, (line?.subtitles?.[msg.lang] || line?.source || "x").length);
  });
  const total = sizes.reduce((x, y) => x + y, 0);
  let acc = 0;
  const starts = sizes.map((n) => { const s0 = (acc / total) * length; acc += n; return s0; });
  const shares = sizes.map((n) => (n / total) * length);
  ids.forEach((id) => sync.claimed.add(id));
  sync.clips.push({ at, ids, starts, shares, next: 0 });
  sync.clips.sort((x, y) => x.at - y.at);
}

function stopDubbing(hideMeter = true) {
  const a = state.audio;
  for (const src of a.sources) { try { src.stop(); } catch { /* already stopped */ } }
  a.sources.clear();
  a.nextAt = 0;
  sync.clips = [];       // their sentences show on their own now
  sync.claimed.clear();
  sync.dubGen += 1;      // clips still decoding belong to what was just dropped
  if (hideMeter) $("dubMeter").hidden = true;
}

// The dubbing pauses with the video: the audio clock stops, so do the clips and their subtitles.
function pauseDubbing() {
  const ctx = state.audio.ctx;
  if (ctx && ctx.state === "running") ctx.suspend().catch(() => {});
}

function resumeDubbing() {
  const ctx = state.audio.ctx;
  if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
}

function updateDubMeter() {
  const a = state.audio;
  $("dubMeter").hidden = !state.running;
  const v = a.voice;
  const voice = v ? `${providerLabel(v.provider)} · ${v.voice}` + (v.speaker ? t("speaker", { desc: v.speaker }) : "") : "";
  if (onTimeline()) {  // clips wait for their moment in the video: a queue length would mislead
    $("dubMeter").textContent = t("dub_meter_voice", { voice });
    return;
  }
  const lag = a.ctx ? Math.max(0, a.nextAt - a.ctx.currentTime) : 0;
  $("dubMeter").textContent = t("dub_meter", { voice, lag: lag.toFixed(1) });
}

document.querySelectorAll("[data-ui-lang]").forEach((b) =>
  b.addEventListener("click", () => setUiLang(b.dataset.uiLang)));

// Embedded in the public /3 page (an iframe on the same site): that page owns the language switch,
// and an iframe doesn't grow with its content, so we tell the page our height.
if (window.parent !== window) {
  document.documentElement.classList.add("embedded");
  window.addEventListener("message", (e) => {
    if (e.origin === location.origin && e.data?.type === "translator-lang") setUiLang(e.data.lang);
  });
  const reportHeight = () => parent.postMessage(
    { type: "translator-height", height: document.documentElement.scrollHeight }, location.origin);
  new ResizeObserver(reportHeight).observe(document.body);
}
uiLang = initialUiLang();
setUiLang(uiLang);
init();
