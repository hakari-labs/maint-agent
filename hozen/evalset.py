"""評価セット (設計書 §4.5) の種類 A・B・C を作る。

- 正解は取り込みの結果から機械的に作る: A = 故障探求の表の症状・流れ図の題、B = 表や流れ図の段が指す節 (paragraph) の頁。
  C (答えの無い問い) は LLM が下書きし、索引で引いて「答えが無い」ことを別の LLM が確かめる。
- 問い文は LLM (Sonnet 5.5) が下書きし、別のモデル (Opus 5.5) が点検する。人はまだ見ていないので
  review_status は llm_checked で、human_checked とは書かない。テスト用の問いは、後から人の確認の代わりに
  ラベル係 (別の 2 つのモデルの合議・hozen.review.panel) が確かめ、panel_checked にする (これも人の確認ではない)。
- 開発用とテスト用は、作る前に冊 (C は小分類) を層にして無作為に分ける (種は SEED)。

正解の持ち方: gold = 頁の組の列。組の中はどれか 1 つ当たればよい (同じ症状が別の頁にもある時)、
組どうしは全部要る (B は「症状の頁」と「手順の頁」の 2 組)。
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gateledger import Gate, Ledger, Pipeline, Provider

from . import DATA, ROOT
from .corpus import Book, books
from .flow import load_results
from .ingest import OUT as INGEST
from .ingest import read_jsonl

SEED = 20261127
DEV_SHARE = 0.3
# 種類ごとの (開発用, テスト用)。設計書 §4.5 の 300 問のうち週 2 に作る分 (B は 60 問の半分)
QUOTA = {"A": (36, 84), "B": (9, 21), "C": (22, 53)}
STYLES = ("doc_en", "field_en", "ja")  # 文書の言葉の英語 / 現場の言い方の英語 / 日本語。各種類で 1/3 ずつ
C_SUBTYPES = ("no_equipment", "no_symptom", "no_spec")
DRAFT_MODEL = "claude-sonnet-5-5"
CHECK_MODEL = "claude-opus-5-5"
PRICES = ROOT / "prices" / "bedrock-global-2026-11.toml"
WORK = DATA / "evalset_work"  # LLM の応答の控え (やり直しで同じ呼び出しを繰り返さない)
QUESTIONS = ROOT / "eval" / "questions.jsonl"
BATCH = 8
JA = re.compile(r"[぀-ヿ一-鿿]")
DOC_NUMBER = re.compile(r"\bTM\s?\d|NAVFAC|\bMO-\d")
ACTION_WORDS = re.compile(
    r"(?i)replac|repair|inspect|servic|diagnos|calibrat|adjust|overhaul|swap|swapp|fix(?:ed|ing)?\b|change[sd]? out|交換|修理|点検|整備|診断|校正|調整|取り替え|取替"
)
PARA = re.compile(r"(?i)\bpara(?:graph)?s?\.?\s*(\d+[-.]\d+(?:\.\d+)*)")


# ---- 正解の単位 ----


def norm_symptom(s: str) -> str:
    s = re.sub(r"\(continued\)", "", s.lower())
    s = re.sub(r"^\s*\d+\.\s*", "", s)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


def _rows_by_slug() -> dict[str, list[dict]]:
    return {b.slug: read_jsonl(INGEST / b.slug / "rows.jsonl") for b in books()}


def _flows_by_slug() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for r in load_results():
        out[r["slug"]].append(r)
    return out


def a_units() -> list[dict]:
    """症状 1 つ = 1 単位。同じ冊で同じ症状 (正規化して同じ) の頁は全部、正解の候補に入れる。"""
    units: dict[tuple, dict] = {}
    for slug, rows in _rows_by_slug().items():
        for r in rows:
            key = (slug, norm_symptom(r["group"]), norm_symptom(r["symptom"]))
            u = units.setdefault(
                key,
                {
                    "slug": slug,
                    "source": "table",
                    "group": r["group"].strip(),
                    "symptom": re.sub(r"^\s*\d+\.\s*", "", r["symptom"]).strip(),
                    "pages": set(),
                    "evidence": [],
                },
            )
            u["pages"].add(r["page"])
            u["evidence"].append(
                " | ".join(f"{k.title()}: {r[k]}" for k in ("warning", "test", "cause", "action") if r[k]).replace(
                    "\n", " "
                )
            )
    for slug, results in _flows_by_slug().items():
        for res in results:
            for part in filter(None, (t.strip() for t in res["title"].split(";"))):
                key = (slug, "", norm_symptom(part))
                u = units.setdefault(
                    key,
                    {
                        "slug": slug,
                        "source": "flow",
                        "group": "",
                        "symptom": re.sub(r"\s*\(CONTINUED\)", "", part, flags=re.IGNORECASE),
                        "pages": set(),
                        "evidence": [],
                    },
                )
                if res["page"] not in u["pages"]:
                    u["pages"].add(res["page"])
                    u["evidence"] += [
                        f"p{res['page']}: {b['from']} -> [{b['answer']}] -> {b['to']}" for b in res["kept"]
                    ]
    out = []
    for (slug, _, nsym), u in sorted(units.items()):
        if len(nsym.split()) < 2:  # 1 語の見出し (読み取りの崩れ) は問いにならない
            continue
        u["pages"] = sorted(u["pages"])
        u["key"] = f"A:{slug}:{nsym}"
        out.append(u)
    # 続きの頁 ("8. LOW OIL PRESSURE (CONT).") は別の単位になるが、正解の候補には元の症状の頁と互いに入れる
    base: dict[tuple, set] = defaultdict(set)
    for u in out:
        base[(u["slug"], re.sub(r"\bcont\b", "", u["key"].split(":", 2)[2]).strip())].update(u["pages"])
    for u in out:
        u["gold_pages"] = sorted(base[(u["slug"], re.sub(r"\bcont\b", "", u["key"].split(":", 2)[2]).strip())])
    return out


def _heading(ref: str) -> re.Pattern[str]:
    """節の見出しの行。"5-2" の形は点が要る (頁の番号 "5-2" と分ける)。"Change 8" などの頁の脚は除く。"""
    dot = r"\." if "-" in ref else r"\.?"
    return re.compile(r"(?m)^\s*" + re.escape(ref) + dot + r"\s+(?!Change\b)[A-Z]")


def _procedure_pages(slug: str, ref: str, pages: list[dict]) -> list[int]:
    """節の番号の見出し ("5-2. ..." / "2.11.1 ...") がある本文の頁。目次 (点の連なり) と故障探求の頁は除く。"""
    head = _heading(ref)
    return [
        p["page"]
        for p in pages
        if head.search(p["text"]) and not re.search(r"\.\s?\.\s?\.\s?\.", p["text"]) and not p["ts"]
    ]


def b_units() -> list[dict]:
    """表の行・流れ図の枝が指す節 1 つ = 1 単位。正解は [症状の頁] と [節の頁] の 2 組。
    多くの節に当たる頁 (一覧の頁) は手順の頁に数えない。"""
    a_by_key: dict[str, list[dict]] = defaultdict(list)  # 同じ症状の見出しが別の群 (運転員の章・整備の章) にもある
    for u in a_units():
        a_by_key[u["key"]].append(u)
    cand: dict[tuple, dict] = {}
    for slug, rows in _rows_by_slug().items():
        for r in rows:
            step = " ".join(r[k] for k in ("test", "cause", "action") if r[k])
            for ref in PARA.findall(step):
                key = f"A:{slug}:{norm_symptom(r['symptom'])}"
                cand.setdefault((slug, ref), {"a_key": key, "step": step.replace("\n", " ")})
    for slug, results in _flows_by_slug().items():
        for res in results:
            first = next(filter(None, (t.strip() for t in res["title"].split(";"))), "")
            for b in res["kept"]:
                for ref in PARA.findall(b["from"] + " " + b["to"]):
                    cand.setdefault(
                        (slug, ref),
                        {
                            "a_key": f"A:{slug}:{norm_symptom(first)}",
                            "step": f"{b['from']} -> [{b['answer']}] -> {b['to']}",
                        },
                    )
    pages = {slug: read_jsonl(INGEST / slug / "pages.jsonl") for slug in {s for s, _ in cand}}
    resolved = {k: _procedure_pages(k[0], k[1], pages[k[0]]) for k in cand}
    hits_per_page: dict[tuple, int] = defaultdict(int)
    for (slug, _), ps in resolved.items():
        for p in ps:
            hits_per_page[(slug, p)] += 1
    out = []
    for (slug, ref), c in sorted(cand.items()):
        same = a_by_key.get(c["a_key"], [])
        a = next(
            (u for u in same if any(c["step"].split(" -> ")[0][:60] in e for e in u["evidence"])),
            same[0] if same else None,
        )
        proc = [p for p in resolved[(slug, ref)] if hits_per_page[(slug, p)] < 5]
        if a is None or not proc or set(proc) & set(a["pages"]):
            continue
        by_page = {p["page"]: p["text"] for p in pages[slug]}
        text, next_text = by_page[proc[0]], by_page.get(proc[0] + 1, "")
        m = _heading(ref).search(text)
        out.append(
            {
                "key": f"B:{slug}:{ref}",
                "slug": slug,
                "source": a["source"],
                "group": a["group"],
                "symptom": a["symptom"],
                "pages": a["pages"],
                "gold_pages": a["gold_pages"],
                "evidence": a["evidence"],
                "ref": ref,
                "step": c["step"],
                "proc_pages": proc,
                "proc_excerpt": " ".join((text + next_text)[m.start() : m.start() + 3500].split()) if m else "",
            }
        )
    return out


# B の正解の頁を、本文の文字で確かめる (週 3)。節の番号から機械で引いた頁が、段の指す手順でない取り違えが
# 週 2 の下書きの 24% あった。番号は一致しても、その節の見出しが段の言葉と無関係な物を落とす。
_GENERIC = frozenset(
    """step check checks checking replace replaced repair repaired inspect test tests testing see refer para paragraph
paragraphs not ok if is are the a an and or of to for in on at by with from as then all any necessary defective damaged bad worn clean
cleaned continued previous page proper properly correct correctly tighten loose install installed remove removed adjust adjusted fig
figure table appendix perform end item troubleshooting procedures applicable tm other according per make sure ensure that this these
those when while has have had be been it its into up out no yes you your can cannot may must should shall use used using also each one
two three first second determine whether""".split()  # noqa: SIM905
)
_PROC_STEP = re.compile(
    r"(?:\(\d+\)|\b[a-z]\.)\s+(?:Remove|Install|Inspect|Test|Check|Replace|Disconnect|Connect|Loosen|Tighten|Adjust|Drain|Fill|"
    r"Clean|Open|Close|Shut|Measure|Position|Place|Turn|Pull|Push|Insert|Apply|Lubricate|Tag|Unscrew|Hold|Slide|Lift|Lower|Set|"
    r"Start|Stop|Using|Use|Visually|Examine|Support|Detach|Attach)\b"
)


def _word_stems(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z]{3,}", text.lower()):
        for suffix in ("ing", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                w = w[: -len(suffix)]
                break
        out.append(w)
    return out


def _para_title(u: dict) -> str:
    """節の見出しの題 ("4-93. Relief Valve, Ramp Hoist System ..." の題の部分)。見出しの番号の後から、"a." や "(1)" や文の終わりまで。"""
    body = u["proc_excerpt"][len(u["ref"]) :].lstrip(". ")
    m = re.search(r"\s(?:[a-z]\.|\(\d+\)|\d+\.\d+)\s|\.\s|\(fig", body)
    return body[: m.start()] if m else body[:80]


def verify_b_gold(u: dict) -> list[str]:
    """B の正解の手順の頁を機械で確かめる。返すのは落とす理由 (空なら通る)。
    1. 節の見出しの題が、段の言葉 (一般の語を除く) と 1 語も重ならない → 別の節を引いている (週 2: B050・B097・B110・B112・B118・B120・B125)
    2. 節の本文に、手順の行 ("a. Remove …" や "(1) Disconnect …") が 1 つも無い → 手順が書かれていない"""
    step_words = [w for w in dict.fromkeys(_word_stems(u["step"])) if w not in _GENERIC]
    title = [t for t in _word_stems(_para_title(u)) if t not in _GENERIC]
    out = []
    if not any(t.startswith(w[:4]) or w.startswith(t[:4]) for w in step_words for t in title):
        out.append(f"the title of paragraph {u['ref']} ('{_para_title(u)[:60]}') shares no word with the step")
    if not _PROC_STEP.search(u["proc_excerpt"]):
        out.append(f"paragraph {u['ref']} has no procedure line (a. Remove ... / (1) Disconnect ...) in the text")
    return out


# ---- 分け方 ----


def allocate(counts: dict[str, int], total: int) -> dict[str, int]:
    """total を counts の比で配る (最大剰余法・同点は名前の順)。どの層も持っている数を超えない。"""
    n = sum(counts.values())
    raw = {k: total * v / n for k, v in counts.items()}
    out = {k: min(int(raw[k]), counts[k]) for k in counts}
    for k in sorted(counts, key=lambda k: (-(raw[k] - int(raw[k])), k)):
        if sum(out.values()) >= total:
            break
        if out[k] < counts[k]:
            out[k] += 1
    return out


def stratified_pick(
    units: list[dict], strata_key: str, dev: int, test: int, seed: int = SEED
) -> tuple[list[dict], list[dict]]:
    """層ごとに混ぜてから、層の大きさの比で dev + test 問を取り、層の中で dev / test に分ける。
    残りは層ごとの控え (落とした問いの補充に使う)。style は分けた後に 3 通りを順に割り振る。"""
    rng = random.Random(seed)
    strata: dict[str, list[dict]] = defaultdict(list)
    for u in units:
        strata[u[strata_key]].append(u)
    for k in sorted(strata):
        rng.shuffle(strata[k])
    take = allocate({k: len(v) for k, v in strata.items()}, dev + test)
    n_dev = allocate({k: v for k, v in take.items() if v}, dev)
    picked, reserve = [], []
    for k in sorted(strata):
        for i, u in enumerate(strata[k]):
            if i < take[k]:
                picked.append(dict(u, split="dev" if i < n_dev.get(k, 0) else "test"))
            else:
                reserve.append(dict(u, split=None))
    for split in ("dev", "test"):
        group = [u for u in picked if u["split"] == split]
        offset = rng.randrange(len(STYLES))
        for i, u in enumerate(group):
            u["style"] = STYLES[(i + offset) % len(STYLES)]
    return picked, reserve


# ---- 下書きと点検 (gateledger の Pipeline) ----

STYLE_RULES = {
    "doc_en": "English. Use the manual's own wording for the symptom (you may copy the symptom phrase).",
    "field_en": "English, phrased the way a technician would describe it on the shop floor. Do not reuse the manual's symptom phrase word for word.",
    "ja": "Natural Japanese, as a Japanese maintenance worker would type it. Keep model codes (e.g. MEP-805B) as is.",
}
DRAFT_SYSTEM = (
    "You write evaluation questions for a question-answering system over U.S. Army equipment maintenance manuals. "
    "Each question must be answerable from the evidence given for it, and must not contain the answer."
)
DRAFT_PROMPT = """Write one question for each item below.

Kinds:
- A: the user describes the symptom on the named equipment and asks what could cause it or what to check. The evidence is the manual's troubleshooting entry.
- B: the user describes the symptom, names the component that the troubleshooting led them to (the component only, not the test wording), and asks how to carry out the check or repair in the referenced paragraph. Answering needs both the troubleshooting entry and the procedure. Do not mention the paragraph number.
- D: the user asks about the maintenance work-order records (short texts that technicians wrote about heavy mining machines): which kind of work was recorded most often for the given part, or for the given condition, and roughly how often. The evidence is the count table made from those records. Say "in the work orders" / "in past work orders" so that the records are meant. Name the part or the condition in everyday words (for a class of parts, describe it with the listed member words). Never name any kind of work (replace, repair, inspect, service, diagnose, calibrate, adjust, fix); the question must ask for it.

Rules:
- Refer to the equipment by its common name and model designation if there is one (e.g. "MEP-805B 30 kW generator set"), never by TM number (kind D has no equipment: use "the work orders").
- Kind A: never put a cause, test, or corrective action from the evidence into the question.
- One or two sentences. Follow the item's style exactly.
- "answer_note": the expected answer in your own words, in Japanese, at most 60 characters. Do not copy the manual's sentences.
- "en_gloss": the question in English (for English styles, repeat the question).

Items:
{items}

Return only JSON: {{"items": [{{"id": "...", "question": "...", "en_gloss": "...", "answer_note": "..."}}]}}"""
REPAIR = """

Your previous answer had these problems:
{items}
Fix them and return the whole JSON again."""

CHECK_SYSTEM = "You review evaluation questions for a maintenance-manual QA system. Be strict and concrete."
CHECK_PROMPT = """For each item: the evidence is the manual's content that should answer the question.
Judge:
1. answerable: does the evidence answer the question (for kind B: the troubleshooting entry plus the procedure; for kind D: do the counts answer which kind of work is most frequent for exactly this part or condition, with nothing else mixed in)?
2. no_leak: kind A does not reveal the cause, check, or action; kind D does not name any kind of work; kind B may name the component but must not quote the procedure.
3. style: the question follows its style ({styles}) and reads naturally; Japanese must be natural Japanese.
4. specific: the equipment is identified well enough to find the right manual.

verdict: "ok" if all four hold; "fix" if a small rewrite makes them hold (give fixed_question and fixed_en_gloss); "drop" if the evidence itself is broken or cannot answer any such question (give reason).

Items:
{items}

Return only JSON: {{"items": [{{"id": "...", "verdict": "ok|fix|drop", "reason": "...", "fixed_question": "", "fixed_en_gloss": ""}}]}}"""


def _json_items(text: str) -> list[dict] | None:
    try:
        return list(json.loads(text[text.index("{") : text.rindex("}") + 1])["items"])
    except (ValueError, KeyError, TypeError):
        return None


def ngrams(text: str, n: int) -> set[tuple[str, ...]]:
    w = re.findall(r"[a-z0-9]+", text.lower())
    return {tuple(w[i : i + n]) for i in range(len(w) - n + 1)}


def answer_leaks(q_en: str, unit: dict, n: int = 4) -> list[str]:
    """問いの英語に、正解の段 (試験・原因・処置) の n 語の並びが入っていれば、その並びを返す。症状の語の並びは除く。"""
    sym = ngrams(unit["symptom"] + " " + unit.get("group", ""), n)
    ans = set().union(*(ngrams(e, n) for e in unit["evidence"])) - sym
    return [" ".join(g) for g in sorted(ngrams(q_en, n) & ans)]


def check_drafts(output: list[dict] | None, batch: list[dict]) -> list[dict]:
    """機械的な点検: JSON・id・言語・答えの長さ・答えの写し込み。"""
    if output is None:
        return [{"id": None, "problem": "the reply was not valid JSON with an 'items' list"}]
    got = {d.get("id"): d for d in output}
    out = []
    for u in batch:
        d = got.get(u["id"])
        if d is None:
            out.append({"id": u["id"], "problem": "missing item"})
            continue
        q = str(d.get("question", ""))
        if not q.strip():
            out.append({"id": u["id"], "problem": "empty question"})
        elif (u["style"] == "ja") != bool(JA.search(q)):
            out.append({"id": u["id"], "problem": f"question language does not match style {u['style']}"})
        if DOC_NUMBER.search(q):
            out.append(
                {
                    "id": u["id"],
                    "problem": "the question names a manual number (TM / NAVFAC / MO-); use the equipment name",
                }
            )
        if PARA.search(q):
            out.append(
                {"id": u["id"], "problem": "the question names a paragraph number; describe the component instead"}
            )
        if u["type"] == "D" and ACTION_WORDS.search(q + " " + str(d.get("en_gloss", ""))):
            out.append(
                {
                    "id": u["id"],
                    "problem": "the question names a kind of work (replace / repair / inspect ...); ask for it instead",
                }
            )
        if len(str(d.get("answer_note", ""))) > 80:
            out.append({"id": u["id"], "problem": "answer_note longer than 60 characters"})
        if u["type"] == "A":
            for g in answer_leaks(str(d.get("en_gloss", "")) or q, u):
                out.append({"id": u["id"], "problem": f"question contains answer words: '{g}'"})
    return out


def _item_text(u: dict, *, with_style: bool = True) -> str:
    lines = [f"id: {u['id']}", f"kind: {u['type']}"] + (
        [f"style: {u['style']} — {STYLE_RULES[u['style']]}"] if with_style else []
    )
    lines += [
        f"equipment: {u['equipment']}",
        f"symptom: {(u['group'] + ' / ') if u['group'] else ''}{u['symptom']}",
        "evidence (troubleshooting entry):",
        *("  " + e for e in u["evidence"][:30]),
    ]
    if u["type"] == "B":
        lines += [
            f"step that points to the procedure: {u['step']}",
            f"procedure (paragraph {u['ref']}, excerpt): {u['proc_excerpt']}",
        ]
    return "\n".join(lines)


def make_draft_pipeline(provider: Provider, ledger: Ledger) -> Pipeline:
    pipe = Pipeline("evalset_draft", ledger=ledger, prices=PRICES, llm=provider)

    @pipe.stage("draft", model=DRAFT_MODEL)
    def draft(ctx, batch: list[dict]) -> list[dict] | None:
        prompt = DRAFT_PROMPT.format(items="\n\n".join(_item_text(u) for u in batch))
        if ctx.findings:
            prompt += REPAIR.format(
                items="\n".join(f"- {f['id']}: {f['problem']}" for g in ctx.findings for f in g["findings"])
            )
        return _json_items(ctx.llm.complete([{"role": "user", "content": prompt}], system=DRAFT_SYSTEM).text)

    pipe.gate("draft", Gate("draft_format", check=check_drafts, on_fail="repair"))
    return pipe


def make_check_pipeline(provider: Provider, ledger: Ledger) -> Pipeline:
    pipe = Pipeline("evalset_check", ledger=ledger, prices=PRICES, llm=provider)

    @pipe.stage("check", model=CHECK_MODEL)
    def check(ctx, batch: list[dict]) -> list[dict] | None:
        items = "\n\n".join(_item_text(u) + f"\nquestion: {u['question']}" for u in batch)
        styles = "; ".join(f"{k}: {v}" for k, v in STYLE_RULES.items())
        return _json_items(
            ctx.llm.complete(
                [{"role": "user", "content": CHECK_PROMPT.format(items=items, styles=styles)}], system=CHECK_SYSTEM
            ).text
        )

    pipe.gate(
        "check",
        Gate(
            "check_format",
            check=lambda out, batch: out is not None and {d.get("id") for d in out} >= {u["id"] for u in batch},
            on_fail="repair",
        ),
    )
    return pipe


def _cached_run(pipe: Pipeline, name: str, batch: list[dict]) -> dict:
    """同じ名前の控えがあれば LLM を呼ばずに返す。控えは data/evalset_work/<name>.json。"""
    path = WORK / f"{name}.json"
    if path.exists():
        cached = json.loads(path.read_text())
        ids = {u["id"] for u in batch} if isinstance(batch, list) else set()
        if ids <= {d.get("id") for d in cached["items"]}:  # 束の中身が変わっていれば呼び直す
            return cached
    res = pipe.run(batch)
    out = {"run_id": res.run_id, "cost_usd": res.cost, "items": res.output or []}
    WORK.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def draft_and_check(units: list[dict], provider: Provider, tag: str, workers: int = 4) -> list[dict]:
    """下書き → 点検。ok はそのまま、fix は点検役の直しを当て、drop は外す (外した物は戻り値の dropped に入る)。"""
    ledger = Ledger(DATA / "runs")
    dpipe, cpipe = make_draft_pipeline(provider, ledger), make_check_pipeline(provider, ledger)
    batches = [units[i : i + BATCH] for i in range(0, len(units), BATCH)]

    def one(i: int) -> list[dict]:
        batch = batches[i]
        drafts = {d["id"]: d for d in _cached_run(dpipe, f"{tag}_draft_{i:02d}", batch)["items"]}
        drafted = [
            dict(
                u,
                question=str(drafts[u["id"]]["question"]).strip(),
                en_gloss=str(drafts[u["id"]].get("en_gloss", "")).strip(),
                answer_note=str(drafts[u["id"]].get("answer_note", "")).strip(),
            )
            for u in batch
            if u["id"] in drafts
        ]
        checks = {d["id"]: d for d in _cached_run(cpipe, f"{tag}_check_{i:02d}", drafted)["items"]}
        out = []
        for u in drafted:
            c = checks.get(u["id"], {"verdict": "drop", "reason": "checker returned nothing"})
            u = dict(u, check={"model": CHECK_MODEL, "verdict": c.get("verdict"), "reason": c.get("reason", "")})
            if c.get("verdict") == "fix" and c.get("fixed_question"):
                fixed = dict(
                    u, question=c["fixed_question"].strip(), en_gloss=(c.get("fixed_en_gloss") or u["en_gloss"]).strip()
                )
                # 点検役の直しも下書きと同じ機械の点検を通す (週 2: 直しの後に節の番号が入った B038 がすり抜けた)
                bad = check_drafts(
                    [
                        {
                            "id": u["id"],
                            "question": fixed["question"],
                            "en_gloss": fixed["en_gloss"],
                            "answer_note": u["answer_note"],
                        }
                    ],
                    [u],
                )
                if bad:
                    u["check"] = dict(
                        u["check"],
                        verdict="drop",
                        reason="the checker's fix failed the machine gate: " + "; ".join(b["problem"] for b in bad),
                    )
                else:
                    u = dict(fixed, draft_question=u["question"])
            out.append(u)
        return out

    with ThreadPoolExecutor(workers) as ex:
        return [u for part in ex.map(one, range(len(batches))) for u in part]


def equipment_name(b: Book) -> str:
    """問いに使う設備の名前。TM 番号と、括弧の中の別の文書番号 ({NAVFAC MO-912} など) は渡さない。"""
    return " ".join(re.sub(r"\{[^}]*\}|\[[^\]]*\]", "", b.title).split())[:220]


def make_pool(units: Iterable[dict], qtype: str) -> list[dict]:
    """種類と冊の情報を付け、key の順に番号を振る (A001…)。番号は分け方に依らない。"""
    meta = {b.slug: b for b in books()}
    out = []
    for i, u in enumerate(sorted(units, key=lambda u: u["key"]), 1):
        b = meta.get(u.get("slug") or "")
        extra = {"tm": b.tm, "equipment": equipment_name(b), "book": b.slug} if b else {"tm": None, "book": None}
        out.append(dict(u, type=qtype, id=f"{qtype}{i:03d}", **extra))
    return out


def public_record(u: dict) -> dict:
    """リポジトリに入れる 1 問。マニュアルの本文は入れない (症状の見出しは短いので残す・40 語まで)。"""
    rec = {
        "id": u["id"],
        "type": u["type"],
        "subtype": u.get("subtype"),
        "split": u["split"],
        "style": u["style"],
        "lang": "ja" if u["style"] == "ja" else "en",
        "question": u["question"],
        "en_gloss": u.get("en_gloss", ""),
        "tm": u.get("tm"),
        "slug": u.get("slug"),
        "gold": u.get("gold", []),
        "answer_note": u.get("answer_note", ""),
        "source": {k: u[k] for k in ("source", "symptom", "ref") if u.get(k)},
        "review_status": "llm_checked",
        "check": u.get("check"),
    }
    if u.get("gold_agg"):
        rec["gold_agg"] = u["gold_agg"]
    if u.get("draft_question"):
        rec["draft_question"] = u["draft_question"]
    if u.get("no_answer_check"):
        rec["no_answer_check"] = u["no_answer_check"]
    if rec["source"].get("symptom"):
        rec["source"]["symptom"] = " ".join(rec["source"]["symptom"].split()[:40])
    return rec


def gold_of(u: dict) -> list[list[dict]]:
    if u["type"] == "A":
        return [[{"slug": u["slug"], "page": p} for p in u["gold_pages"]]]
    if u["type"] == "B":
        return [
            [{"slug": u["slug"], "page": p} for p in u["gold_pages"]],
            [{"slug": u["slug"], "page": p} for p in u["proc_pages"]],
        ]
    return []


def write_questions(rows: list[dict], path: Path = QUESTIONS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    order = {"A": 0, "B": 1, "C": 2, "D": 3}
    rows = sorted(rows, key=lambda r: (order[r["type"]], r["split"] != "dev", r["id"]))
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def load_questions(split: str | None = None, path: Path = QUESTIONS, *, drop_panel_ng: bool = False) -> list[dict]:
    """問いを読む。drop_panel_ng=True なら、ラベル係の合議が「正解の資料と合っていない」とした問いを除く
    (hozen.review.panel・人の確認ではない。除いた数字を並べて出すための口で、問いの中身は変えない)。"""
    rows = read_jsonl(path)
    return [
        r
        for r in rows
        if (split is None or r["split"] == split)
        and not (drop_panel_ng and (r.get("panel_check") or {}).get("final") == "ng")
    ]


# ---- C: 答えの無い問い ----

C_RULES = {
    "no_equipment": "Troubleshooting questions about equipment that is NOT in the list (e.g. forklifts, air compressors, chillers, "
    "outboard motors, welding machines). Use realistic symptoms. Leave slug empty.",
    "no_symptom": "Questions about equipment in the list (give its slug), describing a plausible symptom that its troubleshooting does NOT cover. "
    "Avoid every symptom listed for that equipment and anything close to it.",
    "no_spec": "Questions about equipment in the list (give its slug) asking for one specific value that this kind of manual is unlikely to state "
    "(e.g. a purchase price, a supplier's part number for a consumable, a value for an operating condition the equipment is not designed for).",
}
C_PROMPT = """Write {n} questions that a maintenance-manual QA system must answer with "no evidence", because the manuals below do not contain the answer.
Subtype {subtype}: {rule}

Manuals in the index (slug | TM | equipment):
{books}

Symptoms already covered by the troubleshooting sections (do not ask about these for no_symptom):
{symptoms}

Each question in three phrasings: "doc_en" (English, manual-like wording), "field_en" (English, as a technician would say it), "ja" (natural Japanese).
Refer to equipment by its common name and model designation, never by TM number. Make the {n} questions different from each other.

Return only JSON: {{"items": [{{"slug": "", "doc_en": "...", "field_en": "...", "ja": "..."}}]}}"""

VERIFY_SYSTEM = "You check whether retrieved passages from maintenance manuals answer a question. Be strict: partial or generic statements do not count as an answer."
VERIFY_PROMPT = """For each question, the passages are the top search results from the whole manual index.
Decide "answer_found": true if any passage states the specific answer the question asks for (the cause/check for the stated symptom on that equipment, or the requested value), otherwise false.
Also judge whether the question reads naturally in its language ("style_ok"); if not, give "fixed_question" in the same language.

{items}

Return only JSON: {{"items": [{{"id": "...", "answer_found": true|false, "chunk_id": "", "reason": "...", "style_ok": true|false, "fixed_question": ""}}]}}"""


def c_check(output: list[dict] | None, req: dict) -> list[dict]:
    if output is None:
        return [{"id": None, "problem": "the reply was not valid JSON with an 'items' list"}]
    slugs = {b.slug for b in books()}
    out = [] if len(output) >= req["n"] else [{"id": None, "problem": f"only {len(output)} items, {req['n']} asked"}]
    for i, d in enumerate(output):
        if not JA.search(str(d.get("ja", ""))) or JA.search(str(d.get("doc_en", "")) + str(d.get("field_en", ""))):
            out.append({"id": i, "problem": "ja must be Japanese and doc_en/field_en must be English"})
        if (req["subtype"] == "no_equipment") != (not d.get("slug")) or (d.get("slug") and d["slug"] not in slugs):
            out.append({"id": i, "problem": "slug must be empty for no_equipment and a listed slug otherwise"})
    return out


def draft_c(provider: Provider, n: int = 40) -> list[dict]:
    pipe = Pipeline("evalset_c_draft", ledger=Ledger(DATA / "runs"), prices=PRICES, llm=provider)

    @pipe.stage("draft_c", model=DRAFT_MODEL)
    def draft(ctx, req: dict) -> list[dict] | None:
        tms = [b for b in books() if b.tm.startswith("TM")]
        blist = "\n".join(f"{b.slug} | {b.tm} | {b.title[:160]}" for b in tms)
        syms = defaultdict(list)
        for u in a_units():
            syms[u["slug"]].append(u["symptom"][:80])
        slist = "\n".join(f"{s}: " + "; ".join(v) for s, v in syms.items())
        prompt = C_PROMPT.format(
            n=req["n"], subtype=req["subtype"], rule=C_RULES[req["subtype"]], books=blist, symptoms=slist
        )
        if ctx.findings:
            prompt += REPAIR.format(
                items="\n".join(f"- item {f['id']}: {f['problem']}" for g in ctx.findings for f in g["findings"])
            )
        return _json_items(ctx.llm.complete([{"role": "user", "content": prompt}], system=DRAFT_SYSTEM).text)

    pipe.gate("draft_c", Gate("c_format", check=c_check, on_fail="repair"))
    units = []
    for sub in C_SUBTYPES:
        for i, d in enumerate(_cached_run(pipe, f"C_draft_{sub}", {"subtype": sub, "n": n})["items"][:n]):
            units.append(
                {
                    "key": f"C:{sub}:{i:03d}",
                    "subtype": sub,
                    "slug": d.get("slug") or None,
                    "variants": {s: str(d.get(s, "")).strip() for s in STYLES},
                    "symptom": "",
                    "group": "",
                }
            )
    return units


def verify_c(
    units: list[dict], provider: Provider, tag: str, index_name: str = "BAAI/bge-small-en-v1.5", k: int = 10
) -> list[dict]:
    """索引で引いた上位 (hybrid と bm25 の各 k 件) を点検役に見せ、答えが無い事を確かめる。結果は no_answer_check に残す。"""
    from .search import Index

    idx = Index.open(index_name)
    pipe = Pipeline("evalset_c_verify", ledger=Ledger(DATA / "runs"), prices=PRICES, llm=provider)

    @pipe.stage("verify_c", model=CHECK_MODEL)
    def verify(ctx, batch: list[dict]) -> list[dict] | None:
        blocks = []
        for u in batch:
            hits = "\n".join(
                f"[{h['id']}] {h['tm']} p{h['page_start']}-{h['page_end']} {h['section'][:60]}: {' '.join(h['text'].split())[:600]}"
                for h in u["_hits"]
            )
            blocks.append(
                f"id: {u['id']}\nquestion ({u['style']}): {u['question']}\nquestion in English: {u['en_gloss']}\npassages:\n{hits}"
            )
        prompt = VERIFY_PROMPT.format(items="\n\n".join(blocks))
        return _json_items(ctx.llm.complete([{"role": "user", "content": prompt}], system=VERIFY_SYSTEM).text)

    pipe.gate(
        "verify_c",
        Gate(
            "verify_format",
            check=lambda out, b: out is not None and {d.get("id") for d in out} >= {u["id"] for u in b},
            on_fail="repair",
        ),
    )
    for u in units:
        eq = [u["slug"]] if u.get("slug") else []
        seen: dict[str, dict] = {}
        for mode in ("hybrid", "bm25"):
            for h in idx.search(u["en_gloss"], k=k, mode=mode, equipment=eq):
                seen.setdefault(h["id"], h)
        u["_hits"] = list(seen.values())
    out = []
    for i in range(0, len(units), 4):
        batch = units[i : i + 4]
        res = {
            d["id"]: d
            for d in _cached_run(pipe, f"{tag}_{i // 4:02d}", [{k_: v for k_, v in u.items()} for u in batch])["items"]
        }
        for u in batch:
            r = res.get(u["id"], {"answer_found": True, "reason": "checker returned nothing"})
            u = dict(
                u,
                no_answer_check={
                    "index": index_name,
                    "query": "en_gloss",
                    "modes": ["hybrid", "bm25"],
                    "k": k,
                    "equipment_boost": bool(u.get("slug")),
                    "hit_ids": [h["id"] for h in u["_hits"]],
                    "judge": CHECK_MODEL,
                    "answer_found": bool(r.get("answer_found")),
                    "chunk_id": r.get("chunk_id", ""),
                    "reason": r.get("reason", ""),
                },
                check={
                    "model": CHECK_MODEL,
                    "verdict": "ok" if r.get("style_ok", True) else "fix",
                    "reason": r.get("reason", ""),
                },
            )
            if not r.get("style_ok", True) and r.get("fixed_question"):
                u["draft_question"], u["question"] = u["question"], r["fixed_question"].strip()
            u.pop("_hits")
            out.append(u)
    return out
