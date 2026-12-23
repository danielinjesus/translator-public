"""The server PC's hourly record as a graph page (/api/metrics), with updates marked on it.

Rows come from logs/metrics.csv (scripts/metrics.py, one per hour). Events come from update.log, which
scripts/auto_update.py and scripts/budget_guard.py already write: each deploy with the commits it brought (from
git), roll-backs, budget pauses, yt-dlp upgrades; restarts of the PC come from the uptime column. Runs per hour
come from the usage log. Nothing new is stored for the graph.
"""
from __future__ import annotations

import csv
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$")
UPDATE = re.compile(r"^update ([0-9a-f]{7,40}) -> ([0-9a-f]{7,40}) \((\d+) files?\)")


def read_rows(path: Path, limit: int = 24 * 400) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))[-limit:]


def commits(root: Path, old: str, new: str) -> list[str]:
    """'abc1234 subject' for each commit a deploy brought, newest first (empty if git cannot tell)."""
    try:
        p = subprocess.run(["git", "log", "--format=%h %s", f"{old}..{new}"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    return p.stdout.splitlines()[:30] if p.returncode == 0 else []


def events(root: Path, log_paths: list[Path], git_log=commits) -> list[dict]:
    """Deploys, roll-backs, budget pauses and yt-dlp upgrades from update.log (oldest first)."""
    lines: list[str] = []
    for path in log_paths:
        if path.exists():
            lines += path.read_text(encoding="utf-8", errors="replace").splitlines()
    out, pending = [], None
    for line in lines:
        m = LINE.match(line)
        if not m:
            continue
        time, msg = m.groups()
        u = UPDATE.match(msg)
        if u:
            pending = {"old": u.group(1), "new": u.group(2), "files": int(u.group(3))}
        elif msg.startswith("deployed") and pending:
            out.append({"time": time, "kind": "deploy", "title": f"업데이트 {pending['old'][:7]} → {pending['new'][:7]}",
                        "detail": f"파일 {pending['files']}개", "commits": git_log(root, pending["old"], pending["new"])})
            pending = None
        elif msg.startswith("rolled back") and pending:
            out.append({"time": time, "kind": "rollback", "title": f"되돌림 → {pending['old'][:7]}",
                        "detail": msg.split(":", 1)[-1].strip(),
                        "commits": git_log(root, pending["old"], pending["new"])})
            pending = None
        elif msg.startswith("budget: paused") or msg.startswith("budget: below"):
            out.append({"time": time, "kind": "budget", "title": "예산: 번역 중지" if "paused" in msg else "예산: 다시 켬",
                        "detail": msg.removeprefix("budget: "), "commits": []})
        elif msg.startswith("restarted the server on"):
            out.append({"time": time, "kind": "deploy", "title": "서버 재시작 (이 PC 에서 한 커밋 반영)",
                        "detail": msg, "commits": []})
        elif msg.startswith("yt-dlp updated"):
            out.append({"time": time, "kind": "ytdlp", "title": "yt-dlp 업데이트", "detail": msg, "commits": []})
        elif msg.startswith("cloudflared updated"):
            out.append({"time": time, "kind": "ytdlp", "title": "cloudflared 업데이트", "detail": msg, "commits": []})
    return out


def restarts(rows: list[dict]) -> list[dict]:
    """A PC restart shows as uptime going down between two hours."""
    out, prev = [], None
    for r in rows:
        try:
            up = float(r.get("uptime_h") or "")
            end = datetime.strptime(r["hour"], "%Y-%m-%d %H:00") + timedelta(hours=1)
        except (ValueError, KeyError):
            continue
        if prev is not None and up < prev:
            out.append({"time": f"{end - timedelta(hours=up):%Y-%m-%d %H:%M:%S}", "kind": "restart",
                        "title": "PC 재시작", "detail": f"재시작 뒤 {up:.1f}시간 지난 시점에 기록", "commits": []})
        prev = up
    return out


def runs_per_hour(usage_rows: list[dict]) -> dict:
    """{hour: {"runs": n, "refused": n}} from the usage log (refused = full or budget paused)."""
    out: dict[str, dict] = {}
    for r in usage_rows:
        hour = (r.get("start") or "")[:13] + ":00"
        if len(hour) != 16:
            continue
        slot = out.setdefault(hour, {"runs": 0, "refused": 0})
        slot["refused" if r.get("end_reason") in ("busy", "budget") else "runs"] += 1
    return out


def data(root: Path, metrics_csv: Path, usage_rows: list[dict], budget_limit: float) -> dict:
    rows = read_rows(metrics_csv)
    evs = events(root, [root / "update.old.log", root / "update.log"]) + restarts(rows)
    return {"rows": rows, "events": sorted(evs, key=lambda e: e["time"]), "runs": runs_per_hour(usage_rows),
            "budget_limit": budget_limit}


PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Server record</title>
<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer">
<style>
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;
--grid:#e1e0d9;--axis:#c3c2b7;--ring:rgba(11,11,11,.10);--s1:#2a78d6;--s2:#eb6834;--good:#0ca30c;--bad:#d03b3b;
--warn:#fab219}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--page:#0d0d0d;
--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);
--s1:#3987e5;--s2:#d95926}}
:root[data-theme="dark"]{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;
--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);--s1:#3987e5;--s2:#d95926}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--page);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif}
h1{font-size:18px;margin:0 0 4px} .sub{color:var(--ink2);margin:0 0 12px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}
.bar button{font:inherit;padding:4px 12px;border-radius:999px;border:1px solid var(--ring);background:var(--surface);color:var(--ink);cursor:pointer}
.bar button[aria-pressed=true]{background:var(--ink);color:var(--surface)}
.bar a{color:var(--ink2);margin-left:auto}
.card{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:12px 12px 4px;margin-bottom:12px}
.card h2{font-size:14px;margin:0;font-weight:600} .card .note{color:var(--ink2);font-size:12px;margin:0 0 4px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--ink2);margin:2px 0 4px}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:6px;border-radius:1px}
svg{display:block;width:100%;overflow:visible} text{fill:var(--muted);font-size:11px;font-variant-numeric:tabular-nums}
.tip{position:fixed;pointer-events:none;z-index:9;max-width:360px;background:var(--surface);color:var(--ink);
border:1px solid var(--ring);border-radius:8px;padding:8px 10px;font-size:12px;box-shadow:0 4px 16px rgba(0,0,0,.18);display:none}
.tip b{font-size:13px} .tip .k{color:var(--ink2)} .tip .row{display:flex;gap:8px;align-items:center;justify-content:space-between}
.tip .row span:first-child{display:flex;gap:6px;align-items:center} .tip i{display:inline-block;width:12px;height:2px;border-radius:1px}
.tip ul{margin:4px 0 0;padding-left:16px} .tip hr{border:0;border-top:1px solid var(--ring);margin:6px 0}
.ev{cursor:default} .empty{color:var(--ink2);padding:24px 0}
details{margin-top:8px} table{border-collapse:collapse;width:100%;font-size:12px;font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--grid);padding:3px 6px;text-align:right} th:first-child,td:first-child{text-align:left}
.tablewrap{overflow-x:auto}
</style></head><body>
<h1>번역 서버 기록</h1>
<p class="sub">1시간마다 한 줄 (KST). 위쪽 줄의 표시에 마우스를 올리면 업데이트 내용이 보여요.</p>
<div class="bar" role="group" aria-label="기간">
<button data-h="24" aria-pressed="true">24시간</button><button data-h="168">7일</button>
<button data-h="720">30일</button><button data-h="0">전체</button><a id="csv">CSV</a></div>
<div id="charts"></div>
<details><summary>표로 보기</summary><div class="tablewrap"><table id="table"></table></div></details>
<div class="tip" id="tip" role="status"></div>
<script>
"use strict";
const qs = new URLSearchParams(location.search), key = qs.get("key") || "";
document.getElementById("csv").href = "?format=csv" + (key ? "&key=" + encodeURIComponent(key) : "");
const HOUR = 3600e3, $ = s => document.querySelector(s), tip = $("#tip");
const KIND = {deploy: ["업데이트", "var(--ink2)", "◆"], rollback: ["되돌림", "var(--bad)", "✕"],
  budget: ["예산", "var(--warn)", "■"], ytdlp: ["yt-dlp", "var(--muted)", "●"], restart: ["PC 재시작", "var(--s2)", "▲"]};
let DATA = null, hours = 24;
const parse = s => new Date(s.replace(" ", "T") + "+09:00").getTime();
const fmtHour = t => { const d = new Date(t + 9 * HOUR); return `${d.getUTCMonth() + 1}/${d.getUTCDate()} ${String(d.getUTCHours()).padStart(2, "0")}시`; };
const num = v => v === "" || v == null ? null : Number(v);
const won = v => "₩" + Math.round(v).toLocaleString("ko-KR");
const CHARTS = [
  {title: "CPU 사용률", note: "1시간 평균, PC 전체 대비 %", max: 100, unit: "%", series: [
    {k: "cpu_pct", label: "PC 전체", c: "var(--s1)"}, {k: "server_cpu_pct", label: "번역 서버", c: "var(--s2)"}]},
  {title: "메모리", note: "남은 RAM (그 시간 중 가장 적을 때), GB", unit: "GB", series: [
    {k: "ram_free_gb", label: "남은 RAM", c: "var(--s1)"}], max: r => Math.max(...r.map(x => num(x.ram_total_gb) || 0), 1)},
  {title: "서버·터널 메모리", note: "실제로 차지한 메모리 (가장 많을 때), MB", unit: "MB", series: [
    {k: "server_mb", label: "번역 서버", c: "var(--s1)"}, {k: "tunnel_mb", label: "터널", c: "var(--s2)"}]},
  {title: "동시 사용자", note: "5분마다 본 값 중 최대 (번역 횟수는 마우스를 올리면)", unit: "명", bars: true, series: [
    {k: "users_max", label: "동시 사용자", c: "var(--s1)"}]},
  {title: "이번 청구 월 Azure 사용액", note: "점선 = 번역을 멈추는 기준", unit: "₩", money: true, series: [
    {k: "month_cost_krw", label: "사용액", c: "var(--s1)"}]},
  {title: "가동", note: "그 시간 중 응답한 비율", status: true, series: [
    {k: "local_up_pct", label: "서버"}, {k: "public_up_pct", label: "공개 주소"}]},
];
function el(tag, attrs = {}, parent) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e); return e;
}
function span(text, cls) { const s = document.createElement("span"); s.textContent = text; if (cls) s.className = cls; return s; }
function slice() {
  const rows = DATA.rows.filter(r => r.hour);
  const last = rows.length ? parse(rows[rows.length - 1].hour) : Date.now();
  const first = hours ? last - (hours - 1) * HOUR : (rows.length ? parse(rows[0].hour) : last);
  const byHour = new Map(rows.map(r => [parse(r.hour), r]));
  const slots = []; for (let t = first; t <= last; t += HOUR) slots.push({t, r: byHour.get(t) || null});
  const evs = DATA.events.filter(e => { const t = parse(e.time); return t >= first && t < last + HOUR; });
  return {slots, evs, x0: first, x1: last + HOUR};
}
function draw() {
  const root = $("#charts"); root.textContent = "";
  if (!DATA.rows.length) { root.appendChild(span("아직 기록이 없어요. 첫 줄은 정각이 지나고 5분 안에 생겨요.", "empty")); return; }
  const {slots, evs, x0, x1} = slice(), W = root.clientWidth - 26, L = 48, R = 12;
  const X = t => L + (t - x0) / (x1 - x0) * (W - L - R), bw = Math.max(2, (W - L - R) / slots.length);
  const lines = [];   // every chart's crosshair, moved together
  // events lane
  const lane = document.createElement("div"); lane.className = "card";
  const h2 = document.createElement("h2"); h2.textContent = "업데이트·이벤트"; lane.appendChild(h2);
  const lg = document.createElement("div"); lg.className = "legend";
  for (const [k, [label, c, m]] of Object.entries(KIND)) { const s = span(m + " " + label); s.style.color = c; lg.appendChild(s); }
  lane.appendChild(lg);
  const ls = el("svg", {viewBox: `0 0 ${W} 30`, height: 30}, lane);
  el("line", {x1: L, x2: W - R, y1: 15, y2: 15, stroke: "var(--grid)"}, ls);
  const groups = [];   // events closer than 16px share one marker (its tooltip lists them all)
  for (const e of evs) { const x = X(parse(e.time)), g = groups[groups.length - 1];
    if (g && x - g.x < 16) g.evs.push(e); else groups.push({x, evs: [e]}); }
  for (const grp of groups) {
    const e = grp.evs[grp.evs.length - 1], x = grp.x;
    const [label, c, m] = KIND[e.kind] || ["", "var(--ink2)", "●"];
    const g = el("g", {class: "ev", tabindex: 0, "aria-label": grp.evs.map(v => v.title + " " + v.time).join(", ")}, ls);
    el("rect", {x: x - 12, y: 0, width: 24, height: 30, fill: "transparent"}, g);
    const t = el("text", {x, y: 20, "text-anchor": "middle", style: `fill:${c};font-size:14px`}, g); t.textContent = m;
    if (grp.evs.length > 1) { const n = el("text", {x: x + 9, y: 12}, g); n.textContent = "×" + grp.evs.length; }
    const show = ev => showTip(ev, eventTip(grp.evs));
    g.addEventListener("pointermove", show); g.addEventListener("focus", ev => show(rectEvent(g)));
    g.addEventListener("pointerleave", hideTip); g.addEventListener("blur", hideTip);
  }
  root.appendChild(lane);
  for (const spec of CHARTS) {
    const card = document.createElement("div"); card.className = "card";
    const h = document.createElement("h2"); h.textContent = spec.title; card.appendChild(h);
    const n = document.createElement("p"); n.className = "note"; n.textContent = spec.note; card.appendChild(n);
    if (spec.status) {
      const lg = document.createElement("div"); lg.className = "legend";
      for (const [c, l] of [["var(--good)", "✓ 계속 응답"], ["var(--warn)", "! 일부만"], ["var(--bad)", "✕ 응답 없음"], ["var(--grid)", "기록 없음"]]) {
        const sw = document.createElement("i"); sw.style.cssText = `background:${c};height:10px;width:10px`; const w = span(""); w.append(sw, l); lg.appendChild(w); }
      card.appendChild(lg);
    }
    if (spec.series.length > 1 && !spec.status) {
      const lg = document.createElement("div"); lg.className = "legend";
      for (const s of spec.series) { const i = document.createElement("i"); i.style.background = s.c; const w = span(""); w.append(i, s.label); lg.appendChild(w); }
      card.appendChild(lg);
    }
    const H = spec.status ? 22 * spec.series.length + 20 : 150, T = 6, B = 20;
    const svg = el("svg", {viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": spec.title}, card);
    const vals = slots.flatMap(s => spec.series.map(se => s.r ? num(s.r[se.k]) : null)).filter(v => v != null);
    if (spec.status) {
      spec.series.forEach((se, i) => {
        const y = T + i * 22, lab = el("text", {x: L - 6, y: y + 13, "text-anchor": "end"}, svg); lab.textContent = se.label;
        for (const s of slots) {
          const v = s.r ? num(s.r[se.k]) : null;
          el("rect", {x: X(s.t) + 1, y, width: Math.max(1, bw - 2), height: 16, rx: 2,
            fill: v == null ? "var(--grid)" : v >= 100 ? "var(--good)" : v > 0 ? "var(--warn)" : "var(--bad)"}, svg);
        }
      });
    } else {
      let max = typeof spec.max === "function" ? spec.max(DATA.rows) : spec.max || Math.max(...vals, 1) * 1.15;
      if (spec.money && DATA.budget_limit) max = Math.max(max, DATA.budget_limit * 1.08);
      if (spec.bars) max = Math.max(Math.ceil(max), 1);
      const Y = v => T + (1 - v / max) * (H - T - B);
      for (let i = 0; i <= 4; i++) {
        const v = max * i / 4, y = Y(v);
        el("line", {x1: L, x2: W - R, y1: y, y2: y, stroke: i ? "var(--grid)" : "var(--axis)"}, svg);
        const t = el("text", {x: L - 6, y: y + 4, "text-anchor": "end"}, svg);
        t.textContent = spec.money ? (v >= 1e4 ? Math.round(v / 1e4) + "만" : Math.round(v)) : (spec.bars ? (Number.isInteger(v) ? v : "") : +v.toFixed(v < 10 ? 1 : 0));
      }
      if (spec.money && DATA.budget_limit) {
        const y = Y(DATA.budget_limit);
        el("line", {x1: L, x2: W - R, y1: y, y2: y, stroke: "var(--bad)", "stroke-dasharray": "4 4"}, svg);
        const t = el("text", {x: W - R, y: y - 4, "text-anchor": "end"}, svg); t.textContent = "중지 기준 " + won(DATA.budget_limit);
      }
      spec.series.forEach(se => {
        if (spec.bars) {
          for (const s of slots) { const v = s.r ? num(s.r[se.k]) : null; if (!v) continue;
            const top = Y(v), x = X(s.t) + 1, w = Math.max(1, bw - 2), h = Y(0) - top, r = Math.min(4, w / 2, h);
            el("path", {d: `M${x},${Y(0)}V${top + r}Q${x},${top} ${x + r},${top}H${x + w - r}Q${x + w},${top} ${x + w},${top + r}V${Y(0)}Z`, fill: se.c}, svg); }
          return;
        }
        let d = "", open = false;
        for (const s of slots) { const v = s.r ? num(s.r[se.k]) : null;
          if (v == null) { open = false; continue; }
          d += (open ? "L" : "M") + (X(s.t) + bw / 2).toFixed(1) + "," + Y(v).toFixed(1); open = true; }
        el("path", {d, fill: "none", stroke: se.c, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round"}, svg);
        const lastS = [...slots].reverse().find(s => s.r && num(s.r[se.k]) != null);
        if (lastS && spec.series.length <= 4) el("circle", {cx: X(lastS.t) + bw / 2, cy: Y(num(lastS.r[se.k])), r: 4, fill: se.c, stroke: "var(--surface)", "stroke-width": 2}, svg);
      });
    }
    // event lines through every chart
    for (const e of evs) { const x = X(parse(e.time));
      el("line", {x1: x, x2: x, y1: T, y2: H - (spec.status ? 0 : B), stroke: (KIND[e.kind] || [0, "var(--ink2)"])[1], "stroke-dasharray": "2 3", opacity: .7}, svg); }
    if (!spec.status) {   // x labels
      const step = Math.max(1, Math.ceil(slots.length / Math.max(2, Math.floor((W - L) / 70))));
      slots.forEach((s, i) => { if (i % step) return; const t = el("text", {x: X(s.t) + bw / 2, y: H - 4, "text-anchor": "middle"}, svg); t.textContent = fmtHour(s.t); });
    }
    const cross = el("line", {y1: T, y2: H - (spec.status ? 0 : B), stroke: "var(--ink2)", "stroke-width": 1, visibility: "hidden"}, svg);
    lines.push(cross);
    const hit = el("rect", {x: L, y: 0, width: W - L - R, height: H, fill: "transparent"}, svg);
    hit.addEventListener("pointermove", ev => {
      const box = svg.getBoundingClientRect(), px = (ev.clientX - box.left) * W / box.width;
      const i = Math.min(slots.length - 1, Math.max(0, Math.floor((px - L) / bw))), s = slots[i];
      for (const l of lines) { l.setAttribute("x1", X(s.t) + bw / 2); l.setAttribute("x2", X(s.t) + bw / 2); l.setAttribute("visibility", "visible"); }
      showTip(ev, hourTip(s, evs.filter(e => { const t = parse(e.time); return t >= s.t && t < s.t + HOUR; })));
    });
    hit.addEventListener("pointerleave", () => { hideTip(); for (const l of lines) l.setAttribute("visibility", "hidden"); });
    root.appendChild(card);
  }
  table(slots);
}
function row(label, value, color) {
  const r = document.createElement("div"); r.className = "row"; const a = span("");
  if (color) { const i = document.createElement("i"); i.style.background = color; a.appendChild(i); }
  a.appendChild(span(label, "k")); const b = document.createElement("b"); b.textContent = value; r.append(a, b); return r;
}
function hourTip(s, evs) {
  const f = document.createDocumentFragment(), t = document.createElement("b"); t.textContent = fmtHour(s.t); f.appendChild(t);
  if (!s.r) { f.appendChild(row("기록", "없음 (PC 꺼짐?)")); }
  else {
    const r = s.r, v = k => num(r[k]), runs = DATA.runs[r.hour] || {runs: 0, refused: 0};
    const add = (l, val, c) => f.appendChild(row(l, val, c));
    if (v("cpu_pct") != null) add("CPU PC 전체", v("cpu_pct").toFixed(1) + "%", "var(--s1)");
    if (v("server_cpu_pct") != null) add("CPU 번역 서버", v("server_cpu_pct").toFixed(1) + "%", "var(--s2)");
    if (v("ram_free_gb") != null) add("남은 RAM", v("ram_free_gb").toFixed(2) + " GB");
    if (v("server_mb") != null) add("서버 메모리", Math.round(v("server_mb")) + " MB");
    if (v("tunnel_mb") != null) add("터널 메모리", Math.round(v("tunnel_mb")) + " MB");
    add("동시 사용자 (최대)", (v("users_max") ?? "-") + "명");
    add("번역 횟수", runs.runs + "회" + (runs.refused ? ` (거절 ${runs.refused})` : ""));
    add("서버 / 공개 주소 응답", `${r.local_up_pct || "-"}% / ${r.public_up_pct || "-"}%`);
    if (v("month_cost_krw") != null) add("Azure 사용액", won(v("month_cost_krw")));
    add("전원", r.on_ac === "no" ? "배터리로 동작함" : "어댑터") ;
    if (v("battery_pct") != null) add("배터리", v("battery_pct") + "%");
    if (r.budget_paused) add("예산", "번역 중지 상태");
  }
  if (evs.length) { f.appendChild(document.createElement("hr")); f.appendChild(eventTip(evs)); }
  return f;
}
function eventTip(evs) {
  const f = document.createDocumentFragment();
  evs.forEach((e, i) => {
    if (i) f.appendChild(document.createElement("hr"));
    const [label, c, m] = KIND[e.kind] || ["", "", ""], h = document.createElement("div");
    const b = document.createElement("b"); b.textContent = `${m} ${e.title}`; b.style.color = c; h.appendChild(b); f.appendChild(h);
    f.appendChild(span(e.time.slice(5, 16) + " · " + e.detail, "k"));
    if (e.commits && e.commits.length) { const ul = document.createElement("ul");
      for (const cm of e.commits.slice(0, 12)) { const li = document.createElement("li"); li.textContent = cm; ul.appendChild(li); }
      if (e.commits.length > 12) { const li = document.createElement("li"); li.textContent = `외 ${e.commits.length - 12}개`; ul.appendChild(li); }
      f.appendChild(ul); }
  });
  return f;
}
function rectEvent(g) { const b = g.getBoundingClientRect(); return {clientX: b.left + b.width / 2, clientY: b.bottom}; }
function showTip(ev, content) {
  tip.textContent = ""; tip.appendChild(content); tip.style.display = "block";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = ev.clientX + 14, y = ev.clientY + 14;
  if (x + w > innerWidth - 8) x = ev.clientX - w - 14; if (y + h > innerHeight - 8) y = Math.max(8, ev.clientY - h - 14);
  tip.style.left = Math.max(8, x) + "px"; tip.style.top = y + "px";
}
function hideTip() { tip.style.display = "none"; }
function table(slots) {
  const t = $("#table"); t.textContent = "";
  const cols = [["hour", "시각"], ["cpu_pct", "CPU %"], ["server_cpu_pct", "서버 CPU %"], ["ram_free_gb", "남은 RAM GB"],
    ["server_mb", "서버 MB"], ["tunnel_mb", "터널 MB"], ["users_max", "동시 사용자"], ["local_up_pct", "서버 응답 %"],
    ["public_up_pct", "공개 응답 %"], ["month_cost_krw", "Azure ₩"], ["battery_pct", "배터리 %"]];
  const hr = document.createElement("tr");
  for (const [, l] of cols) { const th = document.createElement("th"); th.textContent = l; hr.appendChild(th); } t.appendChild(hr);
  for (const s of [...slots].reverse()) { if (!s.r) continue; const tr = document.createElement("tr");
    for (const [k] of cols) { const td = document.createElement("td"); td.textContent = s.r[k] ?? ""; tr.appendChild(td); } t.appendChild(tr); }
}
document.querySelectorAll(".bar button").forEach(b => b.addEventListener("click", () => {
  hours = Number(b.dataset.h); document.querySelectorAll(".bar button").forEach(x => x.setAttribute("aria-pressed", x === b)); draw();
}));
let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(draw, 150); });
fetch("?format=json" + (key ? "&key=" + encodeURIComponent(key) : "")).then(r => r.json()).then(d => { DATA = d; draw(); })
  .catch(() => { $("#charts").appendChild(span("기록을 불러오지 못했어요.", "empty")); });
</script></body></html>"""
