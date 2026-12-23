"""The admin landing page (/api/admin): the server's state at a glance and links to every admin page.

Under /api/ because the tunnel only lets /api/..., /ws and /healthz out; same key rule as the other admin pages.
"""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path

COOKIE = "translator_admin"
COOKIE_DAYS = 30
MAX_TRIES, LOCK_SECONDS = 5, 600   # 5 wrong keys from one address: wait 10 minutes


def token(key: str) -> str:
    """What the sign-in cookie holds: derived from the key, so the cookie is not the key itself and a new key
    signs everyone out."""
    return hashlib.sha256(f"translator-admin|{key}".encode()).hexdigest()


def login_page(error: str = "") -> str:
    message = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    return LOGIN.replace("<!--error-->", message)


LOGIN = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Translator admin</title>
<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer">
<style>
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--ring:rgba(11,11,11,.14);
--accent:#2a78d6;--bad:#d03b3b}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--page:#0d0d0d;
--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--ring:rgba(255,255,255,.16);--accent:#3987e5}}
:root[data-theme="dark"]{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;
--ring:rgba(255,255,255,.16);--accent:#3987e5}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:var(--page);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif}
form{width:100%;max-width:340px;background:var(--surface);border:1px solid var(--ring);border-radius:14px;padding:24px}
h1{font-size:19px;margin:0 0 4px} p{color:var(--ink2);margin:0 0 16px;font-size:13px}
label{display:block;font-size:13px;color:var(--ink2);margin-bottom:6px}
input{width:100%;font:inherit;padding:10px 12px;border-radius:10px;border:1px solid var(--ring);background:var(--page);color:var(--ink)}
input:focus{outline:2px solid var(--accent);outline-offset:1px;border-color:transparent}
button{width:100%;margin-top:12px;font:inherit;font-weight:600;padding:10px;border:0;border-radius:10px;
background:var(--accent);color:#fff;cursor:pointer}
.err{color:var(--bad);margin:12px 0 0}
</style></head><body>
<form method="post" action="/api/login">
<h1>번역 서버 관리</h1><p>translator.cloudaimarket.com</p>
<input type="text" name="username" value="admin" autocomplete="username" hidden>
<label for="key">키</label>
<input id="key" name="key" type="password" autocomplete="current-password" required autofocus>
<button type="submit">들어가기</button>
<!--error-->
</form>
<script>document.getElementById("key").focus()</script>
</body></html>"""


def budget(root: Path) -> dict | None:
    """What scripts/budget_guard.py read last (cost so far this billing month and the stop limit)."""
    try:
        return json.loads((root / ".budget-last.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def update_blocked(root: Path) -> dict | None:
    """Why GitHub's code is not coming in, while it is not (scripts/auto_update.py writes .update-blocked)."""
    try:
        d = json.loads((root / ".update-blocked").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


PAGE ="""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Translator admin</title>
<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer">
<style>
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;
--grid:#e1e0d9;--ring:rgba(11,11,11,.10);--accent:#2a78d6;--good:#0ca30c;--bad:#d03b3b;--warn:#fab219;--goodtext:#006300}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--page:#0d0d0d;
--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--grid:#2c2c2a;--ring:rgba(255,255,255,.10);--accent:#3987e5;--goodtext:#0ca30c}}
:root[data-theme="dark"]{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;
--grid:#2c2c2a;--ring:rgba(255,255,255,.10);--accent:#3987e5;--goodtext:#0ca30c}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif}
main{max-width:1040px;margin:0 auto;padding:24px 16px 40px}
h1{font-size:22px;margin:0} .sub{color:var(--ink2);margin:4px 0 20px}
h2{font-size:15px;margin:28px 0 10px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.tile{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:14px 16px}
.tile .label{color:var(--ink2);font-size:13px} .tile .value{font-size:24px;font-weight:600;margin:2px 0}
.tile .note{color:var(--muted);font-size:12px}
.ok{color:var(--goodtext)} .bad{color:var(--bad)}
.meter{height:8px;border-radius:4px;background:var(--grid);overflow:hidden;margin:8px 0 4px}
.meter i{display:block;height:100%;border-radius:4px;background:var(--accent)}
.links{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px}
.links a{display:block;background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:12px 14px;
color:var(--ink);text-decoration:none} .links a:hover{border-color:var(--accent)}
.links b{display:block} .links span{color:var(--ink2);font-size:12px}
.list{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:4px 14px}
.list div{padding:8px 0;border-bottom:1px solid var(--grid);display:flex;gap:12px}
.list div:last-child{border-bottom:0} .list time{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.list small{color:var(--ink2);display:block}
.empty{color:var(--ink2)}
.alert{background:var(--surface);border:1px solid var(--bad);color:var(--bad);border-radius:12px;padding:10px 14px;margin:0 0 16px}
</style></head><body><main>
<h1>번역 서버 관리</h1>
<p class="sub">translator.cloudaimarket.com · 집 서버 PC (RF410) · <span id="now"></span> · <a href="logout">로그아웃</a></p>
<p class="alert" id="blocked" role="alert" hidden></p>
<div class="tiles">
  <div class="tile"><div class="label">서버</div><div class="value" id="up">…</div><div class="note" id="ver"></div></div>
  <div class="tile"><div class="label">지금 번역 중</div><div class="value" id="users">…</div><div class="note">동시 최대 인원 기준</div></div>
  <div class="tile"><div class="label">이번 청구 월 Azure 사용액</div><div class="value" id="cost">…</div>
    <div class="meter"><i id="costbar" style="width:0"></i></div><div class="note" id="costnote"></div></div>
  <div class="tile"><div class="label">최근 1시간 (서버 기록)</div><div class="value" id="cpu">…</div><div class="note" id="mem"></div></div>
</div>
<h2>관리 페이지</h2>
<div class="links" id="links"></div>
<h2>최근 업데이트</h2><div class="list" id="events"><div class="empty">불러오는 중…</div></div>
<h2>최근 번역</h2><div class="list" id="runs"><div class="empty">불러오는 중…</div></div>
</main>
<script>
"use strict";
const key = new URLSearchParams(location.search).get("key") || "", $ = id => document.getElementById(id);
const withKey = (path, extra = "") => path + "?" + [extra, key ? "key=" + encodeURIComponent(key) : ""].filter(Boolean).join("&");
const won = v => "₩" + Math.round(v).toLocaleString("ko-KR");
const text = (id, t, cls) => { const e = $(id); e.textContent = t; if (cls) e.className = "value " + cls; };
$("now").textContent = new Date().toLocaleString("ko-KR");
const LINKS = [
  [withKey("metrics"), "서버 기록 그래프", "시간별 CPU·메모리·사용자·가동, 업데이트 표시"],
  [withKey("usage/log"), "사용 로그", "번역마다 누가·언제·어떤 영상"],
  [withKey("usage/log", "format=csv"), "사용 로그 CSV", "엑셀로 받기"],
  [withKey("metrics", "format=csv"), "서버 기록 CSV", "엑셀로 받기"],
  ["https://copilot.cloudaimarket.com/4/live", "공개 번역 화면", "방문자가 보는 /4/live"],
  ["https://github.com/danielinjesus/translator", "GitHub 저장소", "코드와 작업 로그"],
  ["https://github.com/danielinjesus/translator/actions", "GitHub Actions", "화면(/4/live) 자동 배포 기록"],
  ["https://portal.azure.com/#view/Microsoft_Azure_CostManagement/Menu/~/costanalysis", "Azure 비용 분석", "청구 월 사용액, 예산 알림"],
  ["https://one.dash.cloudflare.com/", "Cloudflare", "터널 translator, DNS"],
];
for (const [href, title, note] of LINKS) {
  const a = document.createElement("a"); a.href = href; if (href.startsWith("http")) { a.target = "_blank"; a.rel = "noopener noreferrer"; }   // the key in this URL stays here
  const b = document.createElement("b"); b.textContent = title; const s = document.createElement("span"); s.textContent = note;
  a.append(b, s); $("links").appendChild(a);
}
function item(time, title, detail) {
  const d = document.createElement("div"), t = document.createElement("time"), body = document.createElement("span");
  t.textContent = time; body.textContent = title;
  if (detail) { const s = document.createElement("small"); s.textContent = detail; body.appendChild(s); }
  d.append(t, body); return d;
}
fetch(withKey("admin", "format=json")).then(r => r.json()).then(d => {
  const h = d.health;
  text("up", "✓ 정상", "ok");
  $("ver").textContent = `버전 ${(h.version || "?").slice(0, 7)}` + (h.budget_paused ? " · 예산 초과로 번역 중지" : "");
  const ub = d.update_blocked;
  if (ub) {
    $("blocked").hidden = false;
    $("blocked").textContent = `⚠ ${ub.since}부터 GitHub 코드를 못 받고 있어요: ` + (ub.reason === "diverged"
      ? "GitHub 의 main 이 이 PC 의 커밋에서 이어지지 않아요 (기록을 고쳐 썼나요?)"
      : `이 PC 에서 고친 파일을 GitHub 도 고쳤어요 (${(ub.files || []).join(", ")}). 서버 PC 에서 커밋하거나 되돌리면 5분 안에 받아요.`);
  }
  text("users", `${h.active_sessions} / ${d.max_sessions}명`);
  if (d.budget) {
    const pct = Math.min(100, 100 * d.budget.cost / d.budget.limit);
    text("cost", won(d.budget.cost)); $("costbar").style.width = pct.toFixed(1) + "%";
    $("costnote").textContent = `중지 기준 ${won(d.budget.limit)}의 ${pct.toFixed(0)}% · 1시간마다 확인`;
  } else { text("cost", "-"); $("costnote").textContent = "아직 확인 전"; }
  const last = d.last_hour;
  if (last) { text("cpu", `CPU ${last.cpu_pct || "-"}%`);
    $("mem").textContent = `${last.hour} · 남은 RAM ${last.ram_free_gb} GB · 서버 ${Math.round(Number(last.server_mb) || 0)} MB`; }
  else { text("cpu", "-"); $("mem").textContent = "첫 기록은 정각이 지나면 생겨요"; }
  $("events").textContent = "";
  if (!d.events.length) $("events").appendChild(item("", "아직 기록이 없어요"));
  for (const e of d.events) $("events").appendChild(item(e.time.slice(5, 16), e.title, [e.detail, ...(e.commits || []).slice(0, 3)].filter(Boolean).join(" · ")));
  $("runs").textContent = "";
  if (!d.runs.length) $("runs").appendChild(item("", "아직 번역 기록이 없어요"));
  for (const r of d.runs) $("runs").appendChild(item(r.start.slice(5, 16), r.title || r.source,
    `${r.minutes}분 · ${r.subtitles}${r.dubbing ? " · 더빙 " + r.dubbing : ""} · ${r.end_reason} · ${r.ip}`));
}).catch(() => { text("up", "✕ 응답 없음", "bad"); $("events").textContent = ""; $("runs").textContent = ""; });
</script></body></html>"""
