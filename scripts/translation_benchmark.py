"""Compare translation pipelines on human-translated sentence pairs: cost, quality and speed.

Methods (all on the same Foundry resource, same endpoint host and key):
  nmt             Azure Translator 2026-06-06, default NMT model ("general")
  translator_llm  Azure Translator 2026-06-06 with an LLM deployment (deploymentName)
  nmt_edit        NMT draft, then the LLM subtitle editor (this app's design: prebuilt draft + LLM polish)
  llm_direct      the LLM translates on its own (prompt only)

Quality: corpus chrF against the human reference, plus two LLM judges from different vendors
that score every candidate 0-100 with the reference in view (labels shuffled per sentence).
Speed: wall time per sentence, one request at a time per method.
Cost: from the usage each response reports, at Azure retail prices (see PRICES).

Usage: python scripts/translation_benchmark.py pairs.json out.json [target_lang]
       python scripts/translation_benchmark.py --rejudge out.json   (score an earlier run again)
pairs.json: [{"en": "...", "ko": "..."}, ...]  (source text in "en", reference in the target key)
"""
from __future__ import annotations

import asyncio
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import httpx
from openai import AsyncOpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agents import EDITOR_INSTRUCTIONS  # noqa: E402  the editor prompt the app really uses
from app.config import settings  # noqa: E402

# USD, Azure retail prices API (prices.azure.com), checked 2026-10-13.
# Translator S1 text: per character. gpt-5.4-mini Global Standard: per token.
PRICES = {"nmt_char": 10 / 1e6, "llm_in": 0.75 / 1e6, "llm_cached": 0.075 / 1e6, "llm_out": 4.5 / 1e6}
LLM = "gpt-5.4-mini"
JUDGES = ["gpt-6-astra", "Mistral-Large-3"]
BASELINE = "nmt_edit"  # the app's current design; the others are compared with it
CONTEXT = 3  # previous sentences the LLM methods see (the app's editor keeps a rolling window)

DIRECT_INSTRUCTIONS = """\
You translate a live broadcast into subtitles. Translate the sentence into natural, concise {lang}
subtitles. Use the recent sentences only to resolve references. Never add or drop content; keep
names, numbers and quotes exact. Output only the translation."""

JUDGE_INSTRUCTIONS = """\
You are a professional translation evaluator. For one source sentence you get a human reference
translation and several candidate translations into {lang}. Score each candidate from 0 to 100 for
meaning accuracy (most important), completeness and natural, subtitle-like fluency. The reference is
one good translation, not the only correct one: do not penalise valid paraphrases.
Return JSON only: {{"scores": {{"A": <int>, "B": <int>, ...}}}}"""


def chrf(hyps: list[str], refs: list[str], n: int = 6, beta: float = 2.0) -> float:
    """Corpus chrF (character n-grams 1..6, recall weighted), spaces removed. 0-100."""
    match, hyp_tot, ref_tot = [0] * n, [0] * n, [0] * n
    for h, r in zip(hyps, refs):
        h, r = h.replace(" ", ""), r.replace(" ", "")
        for k in range(1, n + 1):
            hc = Counter(h[i:i + k] for i in range(len(h) - k + 1))
            rc = Counter(r[i:i + k] for i in range(len(r) - k + 1))
            match[k - 1] += sum((hc & rc).values())
            hyp_tot[k - 1] += sum(hc.values())
            ref_tot[k - 1] += sum(rc.values())
    p = statistics.mean(m / t for m, t in zip(match, hyp_tot) if t)
    r = statistics.mean(m / t for m, t in zip(match, ref_tot) if t)
    return 0.0 if p + r == 0 else 100 * (1 + beta ** 2) * p * r / (beta ** 2 * p + r)


class Bench:
    def __init__(self, target: str):
        host = httpx.URL(settings.speech_endpoint).host.split(".")[0]
        key = settings.speech_key
        self.target = target
        self.tr_url = f"https://{host}.cognitiveservices.azure.com/translator/text/translate?api-version=2026-06-06"
        self.tr_headers = {"Ocp-Apim-Subscription-Key": key, "Ocp-Apim-Subscription-Region": "eastus2"}
        self.http = httpx.AsyncClient(timeout=60)
        self.llm = AsyncOpenAI(base_url=f"https://{host}.openai.azure.com/openai/v1/", api_key=key, max_retries=3)

    async def translator(self, text: str, deployment: str | None) -> tuple[str, float, float]:
        tgt = {"language": self.target}
        if deployment:
            tgt |= {"deploymentName": deployment, "allowFallback": False}
        t0 = time.perf_counter()
        r = await self.http.post(self.tr_url, headers=self.tr_headers,
                                 json={"inputs": [{"text": text, "language": "en", "targets": [tgt]}]})
        sec = time.perf_counter() - t0
        r.raise_for_status()
        h = {k.lower(): v for k, v in r.headers.items()}
        if deployment:  # LLM mode: billed by tokens (Translator's own instruction prompt included)
            cost = (int(h.get("sourcetokenscharged", 0)) * PRICES["llm_in"]
                    + int(h.get("targettokenscharged", 0)) * PRICES["llm_out"])
        else:
            cost = int(h.get("sourcecharacterscharged", len(text))) * PRICES["nmt_char"]
        return r.json()["value"][0]["translations"][0]["text"], sec, cost

    async def chat(self, model: str, system: str, user: str, json_mode: bool = False) -> tuple[str, float, float]:
        t0 = time.perf_counter()
        r = await self.llm.chat.completions.create(
            model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            **({"response_format": {"type": "json_object"}} if json_mode else {}))
        sec = time.perf_counter() - t0
        u = r.usage
        cached = getattr(u.prompt_tokens_details, "cached_tokens", 0) or 0
        cost = ((u.prompt_tokens - cached) * PRICES["llm_in"] + cached * PRICES["llm_cached"]
                + u.completion_tokens * PRICES["llm_out"])
        return r.choices[0].message.content.strip(), sec, cost

    def context(self, pairs: list[dict], i: int) -> str:
        prev = [p["en"] for p in pairs[max(0, i - CONTEXT):i]]
        return ("Recent sentences (oldest first):\n" + "\n".join(prev) + "\n\n") if prev else ""

    async def run_method(self, name: str, pairs: list[dict], drafts: list[dict] | None = None) -> list[dict]:
        out = []
        for i, p in enumerate(pairs):
            if name == "nmt":
                text, sec, cost = await self.translator(p["en"], None)
            elif name == "translator_llm":
                text, sec, cost = await self.translator(p["en"], LLM)
            elif name == "llm_direct":
                text, sec, cost = await self.chat(LLM, DIRECT_INSTRUCTIONS.format(lang=self.target),
                                                  self.context(pairs, i) + "Sentence:\n" + p["en"])
            else:  # nmt_edit: same input shape as the app's SubtitleEditorAgent, JSON output
                d = drafts[i]
                user = (self.context(pairs, i) + json.dumps({
                    "source_language": "en", "source": p["en"],
                    "machine_translations": [{"lang": self.target, "text": d["text"]}]}, ensure_ascii=False)
                    + '\nReturn JSON: {"source": str, "translations": [{"lang": str, "text": str}], "changed": bool}')
                raw, sec_e, cost_e = await self.chat(LLM, EDITOR_INSTRUCTIONS, user, json_mode=True)
                try:
                    text = json.loads(raw)["translations"][0]["text"]
                except (ValueError, KeyError, IndexError):
                    text = d["text"]  # the app keeps the draft when the editor fails
                # first subtitle = the draft (shown at once); final = after the edit
                out.append({"text": text, "sec": d["sec"] + sec_e, "first_sec": d["sec"], "cost": d["cost"] + cost_e})
                continue
            out.append({"text": text, "sec": sec, "first_sec": sec, "cost": cost})
            print(f"\r{name}: {i + 1}/{len(pairs)}", end="", file=sys.stderr)
        return out

    async def judge(self, model: str, pairs: list[dict], results: dict[str, list[dict]]) -> list[dict | None]:
        """Per sentence: {method: score} from one judge, or None if it never answered."""
        names = list(results)
        sem = asyncio.Semaphore(4 if model.startswith("gpt") else 2)
        rng = random.Random(7)

        async def one(i: int, order: list[str]):
            labels = "ABCDEFG"[:len(order)]
            user = (f"Source (en): {pairs[i]['en']}\nReference ({self.target}): {pairs[i][self.target]}\n\n"
                    + "\n".join(f"{lab}: {results[n][i]['text']}" for lab, n in zip(labels, order)))
            async with sem:
                err = None
                for attempt in range(5):
                    try:
                        raw, _, _ = await self.chat(model, JUDGE_INSTRUCTIONS.format(lang=self.target), user,
                                                    json_mode=True)
                        s = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])["scores"]
                        return {n: float(s[lab]) for lab, n in zip(labels, order)}
                    except Exception as e:  # malformed JSON or a rate limit (429): wait, then ask again
                        err = e
                        await asyncio.sleep(2 ** attempt)
                print(f"\njudge {model} failed on {i}: {err}", file=sys.stderr)
                return None

        orders = [rng.sample(names, len(names)) for _ in pairs]
        return list(await asyncio.gather(*(one(i, orders[i]) for i in range(len(pairs)))))


def paired_ci(diffs: list[float], n: int = 2000) -> list[float]:
    """Mean difference with a 95% paired-bootstrap interval. An interval that crosses 0 = no clear winner."""
    rng = random.Random(7)
    means = sorted(statistics.mean(rng.choices(diffs, k=len(diffs))) for _ in range(n))
    return [round(statistics.mean(diffs), 1), round(means[int(0.025 * n)], 1), round(means[int(0.975 * n)], 1)]


async def score(b: Bench, report: dict, results: dict[str, list[dict]], pairs: list[dict]) -> None:
    """Judge every method, then add quality numbers to report["summary"] and per-sentence scores to rows."""
    judged = {j: await b.judge(j, pairs, results) for j in JUDGES}
    refs = [p[b.target] for p in pairs]
    both = [i for i in range(len(pairs)) if all(judged[j][i] for j in JUDGES)]  # sentences every judge scored
    avg = {n: [statistics.mean(judged[j][i][n] for j in JUDGES) for i in both] for n in results}
    for name, rows in results.items():
        q = report["summary"].setdefault(name, {})
        q["chrF"] = round(chrf([r["text"] for r in rows], refs), 1)
        for j in JUDGES:
            q[f"judge_{j}"] = round(statistics.mean(g[name] for g in judged[j] if g), 1)
        q["judge_avg"] = round(statistics.mean(avg[name]), 1)
        if name != BASELINE:
            q[f"vs_{BASELINE}"] = paired_ci([a - c for a, c in zip(avg[name], avg[BASELINE])])
    report["judged_sentences"] = len(both)
    for i, row in enumerate(report["rows"]):
        row["scores"] = {j: judged[j][i] for j in JUDGES}


async def main() -> None:
    if sys.argv[1] == "--rejudge":  # judge an earlier run again without translating again
        out_path = Path(sys.argv[2])
        report = json.loads(out_path.read_text(encoding="utf-8"))
        b = Bench(report["target"])
        pairs = [{"en": r["en"], b.target: r["ref"]} for r in report["rows"]]
        results = {n: [{"text": r[n]} for r in report["rows"]] for n in report["summary"]}
    else:
        pairs_path, out_path = Path(sys.argv[1]), Path(sys.argv[2])
        target = sys.argv[3] if len(sys.argv) > 3 else "ko"
        pairs = [p for p in json.loads(pairs_path.read_text(encoding="utf-8")) if p.get(target) and p.get("en")]
        b = Bench(target)
        nmt, tllm, direct = await asyncio.gather(
            b.run_method("nmt", pairs), b.run_method("translator_llm", pairs), b.run_method("llm_direct", pairs))
        edit = await b.run_method("nmt_edit", pairs, drafts=nmt)
        results = {"nmt": nmt, "translator_llm": tllm, "nmt_edit": edit, "llm_direct": direct}
        summary = {}
        for name, rows in results.items():
            secs, first = [r["sec"] for r in rows], [r["first_sec"] for r in rows]
            summary[name] = {
                "first_subtitle_s_median": round(statistics.median(first), 2),
                "final_s_median": round(statistics.median(secs), 2),
                "final_s_p90": round(sorted(secs)[int(0.9 * (len(secs) - 1))], 2),
                "cost_usd": round(sum(r["cost"] for r in rows), 5),
                "cost_usd_per_1k_sentences": round(1000 * sum(r["cost"] for r in rows) / len(rows), 3),
            }
        report = {"sentences": len(pairs), "source_chars": sum(len(p["en"]) for p in pairs), "target": target,
                  "llm": LLM, "judges": JUDGES, "prices": PRICES, "summary": summary,
                  "rows": [{"en": p["en"], "ref": p[target],
                            **{n: results[n][i]["text"] for n in results},
                            "sec": {n: round(results[n][i]["sec"], 3) for n in results},
                            "cost": {n: results[n][i]["cost"] for n in results}}
                           for i, p in enumerate(pairs)]}
    await score(b, report, results, pairs)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n" + json.dumps(report["summary"], indent=1))
    await b.http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
