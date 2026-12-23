"""Turn a translation_benchmark.py result into a one-page visual report (self-contained HTML, Korean).

Usage: python scripts/benchmark_report.py result.json report.html

Charts are inline SVG, so the file opens anywhere offline. The 15-minute cost and live-latency
sections use the measurements in EXTRA (dated); update them when you measure again.
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

NAMES = {"nmt": "NMT 단독", "translator_llm": "Translator LLM 모드",
         "nmt_edit": "NMT 초안 + LLM 다듬기", "llm_direct": "LLM 직접 번역"}
COLORS = {"nmt": "#2D5BFF", "translator_llm": "#8B5CF6", "nmt_edit": "#00B368", "llm_direct": "#FF9500"}

# Measured 2026-10-13 on the main PC (see 설계_고려안.txt 7-8).
EXTRA = {
    "session": {  # USD for one 15-minute run, 2 subtitle languages + Korean dubbing
        "지금 구조 (성능 우선)": [("음성→글자 (Speech 번역)", 0.625), ("LLM 다듬기", 0.10), ("더빙 TTS", 0.12)],
        "비용 우선": [("음성→글자 (STT)", 0.25), ("LLM 번역 2개 언어", 0.085), ("더빙 TTS", 0.12)],
    },
    "live": {  # seconds from the start of a sentence to its final subtitle, i24NEWS Hebrew, 75 s each
        "Semantic (문장부호 기준)": [18.5, 14.7],
        "Time (0.5초 쉼, 최대 20초)": [11.6, 7.7, 1.9, 3.7],
    },
}
PART_COLORS = ["#2D5BFF", "#00B368", "#FF9500", "#8B5CF6", "#E8484A"]


def esc(s) -> str:
    return html.escape(str(s))


def hbar(rows: list[tuple[str, float, str, str]], lo: float, hi: float, unit: str = "", width: int = 760,
         marks: dict[str, list[float]] | None = None) -> str:
    """Horizontal bars: (label, value, color, value text). marks: extra dots per label (e.g. each judge)."""
    left, right, row_h = 210, 90, 46
    h = row_h * len(rows) + 34
    span = width - left - right
    x = lambda v: left + (max(lo, min(hi, v)) - lo) / (hi - lo) * span
    out = [f'<svg viewBox="0 0 {width} {h}" role="img" class="chart">']
    for k in range(5):  # grid
        v = lo + (hi - lo) * k / 4
        out.append(f'<line x1="{x(v):.1f}" y1="6" x2="{x(v):.1f}" y2="{h - 24}" class="grid"/>'
                   f'<text x="{x(v):.1f}" y="{h - 6}" class="tick" text-anchor="middle">{v:g}{unit}</text>')
    for i, (label, value, color, text) in enumerate(rows):
        y = 10 + i * row_h
        text_x = x(max([value] + (marks or {}).get(label, []))) + 12  # clear of the bar and the dots
        out.append(f'<text x="{left - 12}" y="{y + 22}" class="lab" text-anchor="end">{esc(label)}</text>'
                   f'<rect x="{left}" y="{y + 6}" width="{x(value) - left:.1f}" height="24" rx="6" fill="{color}"/>'
                   f'<text x="{text_x:.1f}" y="{y + 23}" class="val">{esc(text)}</text>')
        for m in (marks or {}).get(label, []):
            out.append(f'<circle cx="{x(m):.1f}" cy="{y + 18}" r="5" class="mark"/>')
    out.append("</svg>")
    return "".join(out)


def grouped(cats: list[str], series: list[tuple[str, list[float], str]], hi: float, unit: str, width: int = 760) -> str:
    """Vertical grouped bars: one group per category, one bar per series."""
    top, bottom, left = 16, 64, 50
    h = 300
    plot_h = h - top - bottom
    gw = (width - left - 10) / len(cats)
    bw = min(34, (gw - 24) / len(series))
    y = lambda v: top + plot_h - v / hi * plot_h
    out = [f'<svg viewBox="0 0 {width} {h}" role="img" class="chart">']
    for k in range(5):
        v = hi * k / 4
        out.append(f'<line x1="{left}" y1="{y(v):.1f}" x2="{width - 10}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{left - 8}" y="{y(v) + 5:.1f}" class="tick" text-anchor="end">{v:g}{unit}</text>')
    for i, cat in enumerate(cats):
        gx = left + i * gw + (gw - bw * len(series)) / 2
        for j, (_, values, color) in enumerate(series):
            v = values[i]
            bx = gx + j * bw
            out.append(f'<rect x="{bx:.1f}" y="{y(v):.1f}" width="{bw - 4:.1f}" height="{y(0) - y(v):.1f}" rx="5" fill="{color}"/>'
                       f'<text x="{bx + (bw - 4) / 2:.1f}" y="{y(v) - 6:.1f}" class="val sm" text-anchor="middle">{v:g}</text>')
        out.append(f'<text x="{left + i * gw + gw / 2:.1f}" y="{h - 38}" class="lab" text-anchor="middle">{esc(cat)}</text>')
    lx = left
    for name, _, color in series:  # legend
        out.append(f'<rect x="{lx}" y="{h - 22}" width="14" height="14" rx="3" fill="{color}"/>'
                   f'<text x="{lx + 20}" y="{h - 10}" class="lab sm">{esc(name)}</text>')
        lx += 30 + 9 * len(name) + 40
    out.append("</svg>")
    return "".join(out)


def scatter(points: list[tuple[str, float, float, str]], width: int = 760) -> str:
    """Cost (x, $ per 1,000 sentences) against quality (y, judge average). Up and left is better."""
    left, right, top, bottom = 70, 30, 20, 50
    h = 340
    xs, ys = [p[1] for p in points], [p[2] for p in points]
    x0, x1 = 0, max(xs) * 1.15
    y0 = int(min(ys)) - 2
    y0 -= y0 % 2
    y1 = y0 + 8
    X = lambda v: left + (v - x0) / (x1 - x0) * (width - left - right)
    Y = lambda v: top + (y1 - v) / (y1 - y0) * (h - top - bottom)
    out = [f'<svg viewBox="0 0 {width} {h}" role="img" class="chart">']
    for k in range(5):
        vx, vy = x0 + (x1 - x0) * k / 4, y0 + (y1 - y0) * k / 4
        out.append(f'<line x1="{X(vx):.1f}" y1="{top}" x2="{X(vx):.1f}" y2="{h - bottom}" class="grid"/>'
                   f'<text x="{X(vx):.1f}" y="{h - bottom + 20}" class="tick" text-anchor="middle">${vx:.2f}</text>'
                   f'<line x1="{left}" y1="{Y(vy):.1f}" x2="{width - right}" y2="{Y(vy):.1f}" class="grid"/>'
                   f'<text x="{left - 8}" y="{Y(vy) + 5:.1f}" class="tick" text-anchor="end">{vy:g}</text>')
    out.append(f'<text x="{(left + width - right) / 2}" y="{h - 8}" class="lab" text-anchor="middle">1,000문장당 비용 →</text>'
               f'<text x="{left + 8}" y="{top + 16}" class="lab">↑ 정확도</text>')
    for label, cx, cy, color in points:
        anchor = "end" if X(cx) > width - 220 else "start"
        dx = -14 if anchor == "end" else 14
        out.append(f'<circle cx="{X(cx):.1f}" cy="{Y(cy):.1f}" r="11" fill="{color}"/>'
                   f'<text x="{X(cx) + dx:.1f}" y="{Y(cy) - 14:.1f}" class="lab" text-anchor="{anchor}">{esc(label)}</text>')
    out.append("</svg>")
    return "".join(out)


def stacked(groups: dict[str, list[tuple[str, float]]], width: int = 760) -> str:
    left, right, row_h = 210, 110, 58
    h = row_h * len(groups) + 20
    hi = max(sum(v for _, v in parts) for parts in groups.values()) * 1.05
    span = width - left - right
    out = [f'<svg viewBox="0 0 {width} {h + 70}" role="img" class="chart">']
    names: list[str] = list(dict.fromkeys(name for parts in groups.values() for name, _ in parts))
    color = {name: PART_COLORS[k % len(PART_COLORS)] for k, name in enumerate(names)}
    for i, (g, parts) in enumerate(groups.items()):
        y, x = 10 + i * row_h, left
        out.append(f'<text x="{left - 12}" y="{y + 26}" class="lab" text-anchor="end">{esc(g)}</text>')
        for k, (name, v) in enumerate(parts):
            w = v / hi * span
            out.append(f'<rect x="{x:.1f}" y="{y + 8}" width="{w:.1f}" height="28" fill="{color[name]}"/>')
            if w > 44:
                out.append(f'<text x="{x + w / 2:.1f}" y="{y + 27}" class="val sm inv" text-anchor="middle">${v:.2f}</text>')
            x += w
        total = round(sum(v for _, v in parts) + 1e-9, 2)
        out.append(f'<text x="{x + 10:.1f}" y="{y + 28}" class="val">${total:.2f}</text>')
    lx, ly = left, h + 18
    for k, name in enumerate(names):
        if lx + 30 + 9 * len(name) > width:
            lx, ly = left, ly + 24
        out.append(f'<rect x="{lx}" y="{ly}" width="14" height="14" rx="3" fill="{color[name]}"/>'
                   f'<text x="{lx + 20}" y="{ly + 12}" class="lab sm">{esc(name)}</text>')
        lx += 40 + 9 * len(name)
    out.append("</svg>")
    return "".join(out)


def dots(groups: dict[str, list[float]], width: int = 760) -> str:
    left, right, row_h = 230, 40, 56
    h = row_h * len(groups) + 52
    hi = 20
    X = lambda v: left + v / hi * (width - left - right)
    out = [f'<svg viewBox="0 0 {width} {h}" role="img" class="chart">']
    for v in range(0, hi + 1, 5):
        out.append(f'<line x1="{X(v):.1f}" y1="6" x2="{X(v):.1f}" y2="{h - 28}" class="grid"/>'
                   f'<text x="{X(v):.1f}" y="{h - 8}" class="tick" text-anchor="middle">{v}초</text>')
    for i, (g, vals) in enumerate(groups.items()):
        y = 34 + i * row_h
        color = "#E8484A" if i == 0 else "#00B368"
        out.append(f'<text x="{left - 12}" y="{y + 6}" class="lab" text-anchor="end">{esc(g)}</text>')
        for v in vals:
            out.append(f'<circle cx="{X(v):.1f}" cy="{y}" r="9" fill="{color}"/>'
                       f'<text x="{X(v):.1f}" y="{y - 14}" class="val sm" text-anchor="middle">{v:g}</text>')
    out.append("</svg>")
    return "".join(out)


def build(result: dict) -> str:
    S = result["summary"]
    order = list(NAMES)
    base = "nmt_edit"
    judges = result["judges"]
    best_q = max(order, key=lambda n: S[n]["judge_avg"])
    cheapest = min(order, key=lambda n: S[n]["cost_usd_per_1k_sentences"])
    fastest_t = min(S[n]["first_subtitle_s_median"] for n in order)

    cards = []
    for n in order:
        s = S[n]
        badges = [b for b, ok in (("정확도 1위", n == best_q), ("가장 쌈", n == cheapest),
                                  ("첫 자막 가장 빠름", S[n]["first_subtitle_s_median"] == fastest_t), ("지금 앱 방식", n == base)) if ok]
        ci = s.get(f"vs_{base}")
        ci_txt = (f"{base and NAMES[base]} 대비 {ci[0]:+g}점 (95% 구간 {ci[1]:+g} ~ {ci[2]:+g})"
                  + (" · 차이 없음" if ci[1] <= 0 <= ci[2] else " · 확실히 낮음" if ci[2] < 0 else " · 확실히 높음")
                  if ci else "비교 기준")
        cards.append(f'''<div class="card" style="--k:{COLORS[n]}">
  <div class="cn">{esc(NAMES[n])}</div>
  <div class="badges">{"".join(f'<span>{esc(b)}</span>' for b in badges)}</div>
  <div class="big">{s["judge_avg"]}<small>점</small></div>
  <div class="row"><b>첫 자막</b> {s["first_subtitle_s_median"]}초 · <b>최종</b> {s["final_s_median"]}초</div>
  <div class="row"><b>1,000문장당</b> ${s["cost_usd_per_1k_sentences"]}</div>
  <div class="ci">{esc(ci_txt)}</div>
</div>''')

    quality = hbar([(NAMES[n], S[n]["judge_avg"], COLORS[n], f'{S[n]["judge_avg"]}점') for n in order], 84, 100,
                   marks={NAMES[n]: [S[n][f"judge_{j}"] for j in judges] for n in order})
    cost = hbar([(NAMES[n], S[n]["cost_usd_per_1k_sentences"], COLORS[n], f'${S[n]["cost_usd_per_1k_sentences"]}')
                 for n in order], 0, 1.4)
    speed = grouped([NAMES[n] for n in order], [
        ("첫 자막 (중앙값)", [S[n]["first_subtitle_s_median"] for n in order], "#2D5BFF"),
        ("최종 자막 (중앙값)", [S[n]["final_s_median"] for n in order], "#00B368"),
        ("최종 자막 (90%)", [S[n]["final_s_p90"] for n in order], "#FF9500"),
    ], 2.0, "초")
    tradeoff = scatter([(NAMES[n], S[n]["cost_usd_per_1k_sentences"], S[n]["judge_avg"], COLORS[n]) for n in order])
    session = stacked(EXTRA["session"])
    live = dots(EXTRA["live"])

    # sentences where the methods differed most (average of both judges)
    def avg(row, n):
        sc = [row["scores"][j][n] for j in judges if row.get("scores", {}).get(j)]
        return sum(sc) / len(sc) if sc else None
    rows = [r for r in result["rows"] if avg(r, "nmt") is not None]
    rows.sort(key=lambda r: avg(r, base) - avg(r, "nmt"), reverse=True)
    examples = "".join(
        f'<tr><td class="src">{esc(r["en"])}</td><td>{esc(r["ref"])}</td>'
        + "".join(f'<td>{esc(r[n])}<div class="sc">{avg(r, n):.0f}점</div></td>' for n in order) + "</tr>"
        for r in rows[:3])
    judge_names = " · ".join(judges)

    return f'''<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>번역 방식 비교 보고서</title>
<link rel="icon" href="data:,">
<style>
:root{{--bg:#FFFFFF;--panel:#F3F6FF;--ink:#0B1033;--mute:#4A5290;--line:#D8E1FB;--brand:#2D5BFF;--good:#00B368}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{--bg:#070B22;--panel:#111845;--ink:#EEF2FF;--mute:#A9B2E6;--line:#26306B}}}}
:root[data-theme="dark"]{{--bg:#070B22;--panel:#111845;--ink:#EEF2FF;--mute:#A9B2E6;--line:#26306B}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:"Segoe UI",system-ui,-apple-system,"Malgun Gothic",sans-serif;font-size:16px;line-height:1.6}}
.wrap{{max-width:1040px;margin:0 auto;padding:28px 16px 60px}}
h1{{font-size:clamp(26px,4vw,38px);line-height:1.15;margin:0 0 8px;letter-spacing:-.02em}}
h2{{font-size:22px;margin:44px 0 6px}}
.sub{{color:var(--mute);margin:0}}
.lede{{font-size:18px;background:var(--panel);border-left:5px solid var(--good);padding:14px 18px;border-radius:12px;margin:22px 0 0}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin:22px 0 0}}
.card{{border:2px solid var(--k);border-radius:16px;padding:14px 16px;background:var(--panel)}}
.cn{{font-weight:700;font-size:17px;color:var(--k)}}
.badges span{{display:inline-block;font-size:13px;padding:2px 9px;border-radius:999px;background:var(--k);color:#fff;margin:6px 6px 0 0}}
.big{{font-size:40px;font-weight:800;line-height:1.1;margin:10px 0 4px}}
.big small{{font-size:16px;font-weight:600;margin-left:4px}}
.row{{font-size:15px}} .ci{{font-size:14px;color:var(--mute);margin-top:6px}}
.box{{border:1.5px solid var(--line);border-radius:16px;padding:12px 14px 6px;margin:12px 0 0;overflow-x:auto}}
.chart{{width:100%;min-width:560px;height:auto;display:block}}
.chart .grid{{stroke:var(--line);stroke-width:1}}
.chart .tick{{fill:var(--mute);font-size:13px}}
.chart .lab{{fill:var(--ink);font-size:15px;font-weight:600}}
.chart .val{{fill:var(--ink);font-size:15px;font-weight:700}}
.chart .sm{{font-size:13px}} .chart .inv{{fill:#fff}}
.chart .mark{{fill:#fff;stroke:var(--ink);stroke-width:2}}
.note{{color:var(--mute);font-size:15px;margin:6px 2px 0}}
table{{border-collapse:collapse;width:100%;font-size:14.5px;margin-top:12px}}
th,td{{border:1px solid var(--line);padding:8px 10px;vertical-align:top;text-align:left}}
th{{background:var(--panel)}} td.src{{font-weight:600}}
.sc{{font-size:13px;color:var(--brand);font-weight:700;margin-top:4px}}
ul{{padding-left:20px}} li{{margin:4px 0}}
@media (max-width:640px){{.big{{font-size:34px}}}}
</style>
</head>
<body>
<div class="wrap">
<h1>번역 방식 비교 보고서</h1>
<p class="sub">003 Live Translator · {esc(result["sentences"])}문장 영어→한국어 · 2026-10-13 측정 · 모델 {esc(result["llm"])}</p>
<p class="lede">지금 앱 방식(<b>NMT 초안 + LLM 다듬기</b>)이 정확도 1위이고 첫 자막도 가장 빨라요.
<b>LLM 직접 번역</b>은 정확도가 통계적으로 같은 수준인데 비용은 6분의 1이에요.
<b>Translator LLM 모드</b>는 NMT 단독보다 나은 점이 없었어요.</p>

<div class="cards">{"".join(cards)}</div>

<h2>1. 정확도</h2>
<p class="note">막대 = 판정관 둘의 평균 점수(0~100). 흰 점 = 판정관 각각의 점수 ({esc(judge_names)}). 사람 번역을 정답으로 보여 주고 채점했어요.</p>
<div class="box">{quality}</div>
<p class="note">글자 일치도(chrF, 사람 번역과 글자가 얼마나 겹치나): {" · ".join(f'{NAMES[n]} {S[n]["chrF"]}' for n in order)}. 의역도 감점하므로 참고용이에요.</p>

<h2>2. 비용</h2>
<p class="note">1,000문장을 번역하는 데 드는 돈. 응답에 찍힌 사용량 × Azure 공식 단가 (NMT $10/백만 자, gpt-5.4-mini 입력 $0.75·출력 $4.5/백만 토큰).</p>
<div class="box">{cost}</div>
<p class="note">짧은 문장에서는 LLM 이 NMT 보다 싸요. Translator LLM 모드는 요청마다 지시문 약 312토큰이 붙어 LLM 직접의 약 2배예요.</p>

<h2>3. 속도</h2>
<p class="note">문장 하나를 보내고 결과를 받기까지. 다듬기 방식은 NMT 초안을 먼저 띄우고(첫 자막), 다듬은 자막으로 바꿔 끼워요(최종 자막).</p>
<div class="box">{speed}</div>

<h2>4. 비용 대비 정확도</h2>
<p class="note">왼쪽 위로 갈수록 좋아요 (싸고 정확함).</p>
<div class="box">{tradeoff}</div>

<h2>5. 15분 한 번의 비용 (추정)</h2>
<p class="note">자막 2개 언어 + 한국어 더빙, 15분에 187문장 기준. 앱의 초안은 Speech 번역이라 시간당 요금($2.5)이에요.</p>
<div class="box">{session}</div>
<p class="note">$150 크레딧으로 지금 구조는 약 170번, 비용 우선안은 약 330번이에요. 3번째 자막 언어는 지금 구조에서 약 $0.44, 비용 우선안에서 약 $0.04 가 더 들어요.</p>

<h2>6. 라이브 방송 자막 지연</h2>
<p class="note">이스라엘 i24NEWS(히브리어) 라이브, 75초씩. 점 하나 = 확정 자막 하나가 늦은 시간. 쉬지 않고 말하는 앵커에게는 쉬는 지점으로 끊는 Time 방식이 빨랐어요. 지금은 라이브에 Time, 녹화 영상에 Semantic 을 자동으로 써요.</p>
<div class="box">{live}</div>

<h2>7. 차이가 가장 컸던 문장</h2>
<div class="box"><table>
<tr><th>원문</th><th>사람 번역(정답)</th>{"".join(f"<th>{esc(NAMES[n])}</th>" for n in order)}</tr>
{examples}
</table></div>
<p class="note">짧고 앞 문장에 기대는 문장에서 차이가 컸어요. 다듬기와 LLM 직접은 앞 3문장을 보고, NMT 와 Translator LLM 모드는 문장 하나만 봐요.</p>

<h2>8. 어떻게 쟀나, 그리고 한계</h2>
<ul>
<li>데이터: TED 강연 1편(Kat Cole, "Hot Shot Rule")의 영어 원문과 사람이 번역한 한국어 자막.</li>
<li>판정: 회사가 다른 AI 판정관 둘이 0~100점. 후보 이름은 문장마다 섞었어요. 두 번 돌려 1점 안에서 같았어요.</li>
<li>차이의 확실성: 문장 단위 부트스트랩 95% 구간. 구간이 0을 걸치면 "차이 없음"으로 봤어요.</li>
<li>깨끗한 원고로 쟀어요. 실제 앱은 음성 인식 오류가 섞인 문장이 들어오므로 다듬기의 효과는 더 클 수 있어요.</li>
<li>영어→한국어, 강연 한 편이에요. 뉴스와 다른 언어는 따로 재야 해요.</li>
<li>같은 Foundry 리소스, 같은 키로 Speech·Translator·LLM 을 모두 불렀어요.</li>
</ul>
<p class="note">자세한 설계안: 설계_고려안.txt · 원자료: 번역방식_테스트결과.json · 스크립트: C:\\code\\translator\\scripts\\translation_benchmark.py</p>
</div>
</body>
</html>
'''


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(build(data), encoding="utf-8")
    print("wrote", sys.argv[2])
