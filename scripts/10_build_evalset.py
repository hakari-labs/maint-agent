"""評価セットの A・C と B の半分を作る (設計書 §4.5・週 2)。

1. 正解の単位を取り込みの結果から作り (A = 症状、B = 段が指す節)、冊を層にして開発用 / テスト用に分ける (種 SEED)。
   C は LLM が候補を下書きしてから、小分類を層にして分ける。分けた後で問い文を作るので、問い文の出来は分け方に効かない。
2. 問い文を claude -p (Sonnet 5.5) で下書きし、別のモデル (Opus 5.5) が点検する。drop は同じ層・同じ分け・同じ言い方の控えで補う。
   C は索引で引いた上位を Opus に見せ、答えが無い事を確かめる (答えがあった問いは外して補う)。
3. 漏れ (問い文が正解の本文を写していないか) を測り、eval/questions.jsonl と eval/evalset_build.json に書く。

LLM の呼び出しは全部 gateledger の記録 (data/runs/) に残る。応答の控えは data/evalset_work/ (同じ呼び出しを繰り返さない)。
週 3 の B の残りと D は scripts/15_build_evalset_w3.py が足す。この 10 は最後に 15 を続けて回す (10 だけで止めると週 2 の分に戻るため)。
★ただし週 3 に点検役の直しへ機械の点検を足したので、B の 2 巡目の補いが控えと合わず、回し直すと LLM を呼んで B が変わる★
(2026-11-27 に claude を外して確かめた)。questions.jsonl の 1 問を直す時は、この 10 を回さず、その行だけを直す。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/10_build_evalset.py
"""

import json
import re
import runpy
from collections import Counter

from hozen import DATA, ROOT
from hozen.evalset import (
    QUESTIONS,
    QUOTA,
    SEED,
    a_units,
    answer_leaks,
    b_units,
    draft_and_check,
    draft_c,
    gold_of,
    make_pool,
    ngrams,
    public_record,
    stratified_pick,
    verify_c,
    write_questions,
)
from hozen.ingest import OUT as INGEST
from hozen.ingest import read_jsonl
from hozen.llm import ClaudeCLIProvider

provider = ClaudeCLIProvider(raw_dir=DATA / "evalset_raw")
_STOP_WORDS = (
    "a an the of to and or is are was be it on in at for with by from this that what which how do does did can could "
    "should i my we our you your if when why there any some not no but as so up out its into"
)
STOP = set(_STOP_WORDS.split())


def fill(picked, reserve, process, strata_key, qtype, rounds=4):
    """process で下書きと点検をし、落ちた問いを同じ層・同じ分け・同じ言い方の控えで補う (最大 rounds 回)。同じ層の控えが尽きたらほかの層の控えで補う。"""
    kept, dropped, todo = [], [], picked
    for r in range(rounds):
        if not todo:
            break
        done = process(todo, f"{qtype}_r{r}")
        bad = [
            u
            for u in done
            if (u["no_answer_check"]["answer_found"] if qtype == "C" else u["check"]["verdict"] == "drop")
        ]
        kept += [u for u in done if u not in bad]
        dropped += [
            {
                "id": u["id"],
                "split": u["split"],
                "reason": (u["no_answer_check"] if qtype == "C" else u["check"])["reason"][:200],
            }
            for u in bad
        ]
        todo = []
        for u in bad:
            # 同じ層の控えが尽きたら、ほかの層の控えで補う (問いの数を設計書のとおりにそろえる)
            rep = next((x for x in reserve if x[strata_key] == u[strata_key]), None) or next(iter(reserve), None)
            if rep is not None:
                reserve.remove(rep)
                todo.append(dict(rep, split=u["split"], style=u["style"]))
    return kept, dropped


PAGES = {}


def page_text(slug, page):
    cache = PAGES
    if slug not in cache:
        cache[slug] = {p["page"]: p["text"] for p in read_jsonl(INGEST / slug / "pages.jsonl")}
    return cache[slug].get(page, "")


def leak(u, unit):
    """問いの英語 (日本語の問いは下書きの英訳) の内容語のうち、正解の頁の文字にある割合・正解の頁と共通の最長の語の並び・
    正解の段 (試験・原因・処置。症状の語は除く) と共通の 4 語の並びの数 (A だけ・答えの写し込み)。"""
    words = [w for w in re.findall(r"[a-z0-9]+", u["en_gloss"].lower()) if w not in STOP]
    gold_text = " ".join(page_text(g["slug"], g["page"]) for grp in u["gold"] for g in grp).lower()
    vocab = set(re.findall(r"[a-z0-9]+", gold_text))
    longest = max((n for n in range(1, 30) if ngrams(u["en_gloss"], n) & ngrams(gold_text, n)), default=0)
    out = {
        "content_overlap": round(sum(w in vocab for w in words) / max(1, len(words)), 3),
        "longest_common_run": longest,
    }
    if u["type"] == "A":
        out["answer_4grams"] = len(answer_leaks(u["en_gloss"], unit))
    return out


rows, build = [], {"seed": SEED, "quota": QUOTA, "pools": {}, "dropped": {}, "unfilled": {}}
for qtype, units, key in (("A", a_units(), "book"), ("B", b_units(), "book"), ("C", None, "subtype")):
    pool = make_pool(units if units is not None else draft_c(provider), qtype)
    picked, reserve = stratified_pick(pool, key, *QUOTA[qtype])
    build["pools"][qtype] = {"units": len(pool), "by_stratum": Counter(u[key] for u in pool)}
    if qtype == "C":

        def process(todo, tag):
            for u in todo:
                u.update(question=u["variants"][u["style"]], en_gloss=u["variants"]["doc_en"])
            return verify_c(todo, provider, tag)
    else:

        def process(todo, tag):
            return draft_and_check(todo, provider, tag)

    kept, dropped = fill(picked, reserve, process, key, qtype)
    build["dropped"][qtype] = dropped
    build["unfilled"][qtype] = {
        s: QUOTA[qtype][i] - sum(u["split"] == s for u in kept) for i, s in enumerate(("dev", "test"))
    }
    for u in kept:
        u["gold"] = gold_of(u)
        rec = public_record(u)
        if qtype != "C":
            rec["leak"] = leak(rec, u)
        rows.append(rec)
    print(qtype, len(kept), "dropped", len(dropped), build["unfilled"][qtype], flush=True)

write_questions(rows)
counts = Counter((r["type"], r["split"]) for r in rows)
build["counts"] = {f"{t}_{s}": n for (t, s), n in sorted(counts.items())}
build["review_status"] = Counter(r["review_status"] for r in rows)
build["check_verdicts"] = Counter(f"{r['type']}_{r['check']['verdict']}" for r in rows)
(ROOT / "eval" / "evalset_build.json").write_text(json.dumps(build, ensure_ascii=False, indent=1, default=dict))
print(json.dumps(build["counts"]), QUESTIONS)

# 週 3 の B の残りと D を続けて足す。10 だけで止めると、評価セットが週 2 の 223 問に戻るため
runpy.run_path(str(ROOT / "scripts" / "15_build_evalset_w3.py"), run_name="__main__")
