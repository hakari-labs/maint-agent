"""採点役 (G3) の校正のラベル付けに、主張 150 件を用意する (設計書 §4.6「開発用の回答から主張を 150 件」・週 3)。

1. 開発用の問いだけ (テスト用は開かない) を種 SEED で並べ替え、先頭から `hozen ask` と同じ Pipeline (1 回きりの RAG・
   G3 の採点役つき) で回す。並べた順の先頭 --first 問を、--shard k/n で別のプロセスに分けて回せる。
2. 届いた原因 1 つを 1 主張とし、採点役に見せた物 (hozen.ask.claim_item) の指紋で、台帳の G3 の判定と結ぶ。
   結べない主張は無い作り (同じ物から指紋を取る) なので、結べなければ止める。結果は data/review/claims/<問>.json (回し直すと飛ばす)。
   --rejudge: 引用だけを見せていた最初の版 (100 件が全部不合格) の主張を、引用の前後の文つきで採点し直す。回答 (Q4) は
   data/ask_raw/ の控えから読み直し (LLM は採点役だけ)、判定は同じ台帳 (data/runs/) に、入力をそのまま出すステージの G3 として残す。
3. --build: 並べた順に、同じ指紋 (採点役に見せた物が同じ) を除いて先頭から 150 件を取り、ラベルの頁
   (data/review/judge_sheet.html) と、主張の偏り (冊・種類・採点役の合否) の数字 (eval/judge_labels150.json) を書く。

LLM は claude -p だけ。呼び出しは --max-calls で打ち切る (プロセスごと)。問い文の埋め込みは Titan v2 (Bedrock・1 問 $0.000001 ほど)。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/17_label_claims.py --first 42 --shard 0/3 --max-calls 115
        .venv/bin/python -I scripts/17_label_claims.py --build
"""

import argparse
import json
import random
from collections import Counter
from typing import Any

from gateledger import Gate, Ledger, Pipeline
from gateledger.records import fingerprint

from hozen import DATA, ROOT
from hozen.ask import EMBEDDER, PRICES, claim_item, default_judge, make_pipeline, parse_json
from hozen.corpus import books
from hozen.evalset import SEED, load_questions
from hozen.llm import CallBudget, ClaudeCLIProvider
from hozen.review.judge_sheet import build
from hozen.search import Index, collect_chunks

N_LABELS = 150
CLAIMS = DATA / "review" / "claims"


def dev_order() -> list[dict[str, Any]]:
    dev = load_questions("dev")
    random.Random(SEED).shuffle(dev)
    return dev


_CHUNKS: dict[str, dict[str, Any]] = {}


def chunks() -> dict[str, dict[str, Any]]:
    if not _CHUNKS:
        _CHUNKS.update({c["id"]: c for c in collect_chunks()})
    return _CHUNKS


def claims_of(q: dict[str, Any], out: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    """届いた原因ごとに、採点役に見せた物と、台帳の G3 の判定 (最後の試行の物) を結ぶ。"""
    recs = [json.loads(line) for line in (DATA / "runs" / f"{run_id}.jsonl").read_text().splitlines()]
    judged = {
        r["judge"]["judged_fp"]: r
        for r in recs
        if r["type"] == "gate" and r["gate"].startswith("G3_") and r.get("judge")
    }
    rows = []
    for cause in out["causes"]:
        shown = claim_item(out["question"], cause, chunks())
        fp = fingerprint(shown)
        if fp not in judged:
            raise RuntimeError(f"{q['id']} の主張 {cause['cause']!r} に G3 の判定がありません (run {run_id})")
        g = judged[fp]
        rows.append(
            {
                "judged_fp": fp,
                "rubric": g["judge"]["rubric"],
                "model_served": g["judge"]["model_served"],
                "verdict": g["verdict"],
                "findings": g["findings"],
                "shown": shown,
                "question_id": q["id"],
                "type": q["type"],
                "lang": q["lang"],
                "run_id": run_id,
                "reused_from": g["judge"]["reused_from"],
            }
        )
    return rows


def run(first: int, shard: tuple[int, int], max_calls: int) -> None:
    k, n = shard
    provider = CallBudget(ClaudeCLIProvider(raw_dir=DATA / "ask_raw"), max_calls)
    pipe = make_pipeline(
        "rag", index=Index.open(EMBEDDER), provider=provider, ledger=Ledger(DATA / "runs"), judge=default_judge()
    )
    CLAIMS.mkdir(parents=True, exist_ok=True)
    for q in dev_order()[:first][k::n]:
        path = CLAIMS / f"{q['id']}.json"
        if path.exists():
            continue
        before = provider.used
        res = pipe.run(q["question"])
        rows = claims_of(q, res.output, res.run_id)
        path.write_text(
            json.dumps(
                {
                    "id": q["id"],
                    "run_id": res.run_id,
                    "status": res.output["status"],
                    "claude_calls": provider.used - before,
                    "claims": rows,
                },
                ensure_ascii=False,
                indent=1,
            )
        )
        print(q["id"], res.output["status"], len(rows), "claims", provider.used, "calls", flush=True)


def rejudge(max_calls: int) -> None:
    """最初の版の主張を、引用の前後の文つきで採点し直す (回答は控えから読み直す・採点役だけを呼ぶ)。"""
    raws = {}
    for path in (DATA / "ask_raw").glob("*.json"):
        r = json.loads(path.read_text())
        u = r["usage"]
        prompt = u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
        raws[(prompt, u["output_tokens"])] = r["result"]
    provider = CallBudget(ClaudeCLIProvider(raw_dir=DATA / "ask_raw"), max_calls)
    pipe = Pipeline("g3_rejudge", ledger=Ledger(DATA / "runs"), prices=PRICES, llm=provider)

    @pipe.stage("claim")
    def claim(ctx: Any, shown: dict[str, Any]) -> dict[str, Any]:
        return shown

    pipe.gate("claim", Gate("G3_supported", check=default_judge(), on_fail="record"))
    order = [q["id"] for q in dev_order()]
    for path in sorted(CLAIMS.glob("*.json"), key=lambda p: order.index(p.stem)):
        done = json.loads(path.read_text())
        if not done["claims"] or "claims_quote_only" in done:
            continue
        recs = [json.loads(x) for x in (DATA / "runs" / f"{done['run_id']}.jsonl").read_text().splitlines()]
        u = [r for r in recs if r["type"] == "call" and r["stage"] == "Q4_answer" and r["gate"] is None][-1]["usage"]
        answer = parse_json(raws[(u["input"], u["output"])])
        rows = []
        for old in done["claims"]:
            src = next(c for c in answer["causes"] if c.get("cause", "") == old["shown"]["claim"]["cause"])
            ids = {(e["page"], e["quote"]): e["source_id"] for e in src["evidence"]}
            cause = old["shown"]["claim"] | {
                "evidence": [
                    {"source_id": ids[(e["page"], e["quote"])], "page": e["page"], "quote": e["quote"]}
                    for e in old["shown"]["evidence"]
                ]
            }
            shown = claim_item(old["shown"]["question"], cause, chunks())
            [g] = pipe.run(shown).verdicts
            assert g.judge is not None and g.judge.judged_fp == fingerprint(shown)
            rows.append(
                old
                | {
                    "judged_fp": g.judge.judged_fp,
                    "rubric": g.judge.rubric,
                    "model_served": g.judge.model_served,
                    "verdict": g.verdict,
                    "findings": [dict(f) if isinstance(f, dict) else f for f in g.findings],
                    "shown": shown,
                    "reused_from": g.judge.reused_from,
                }
            )
            print(done["id"], g.verdict, provider.used, "calls", flush=True)
        done["claims_quote_only"] = done["claims"]
        done["claims"] = rows
        done["rejudge_calls"] = sum(r["reused_from"] is None for r in rows)
        path.write_text(json.dumps(done, ensure_ascii=False, indent=1))


def build_sheet() -> None:
    order = [q["id"] for q in dev_order()]
    done = {p.stem: json.loads(p.read_text()) for p in CLAIMS.glob("*.json")}
    ran = [qid for qid in order if qid in done]
    rows, seen = [], set()
    for qid in ran:
        for row in done[qid]["claims"]:
            if row["judged_fp"] not in seen:
                seen.add(row["judged_fp"])
                rows.append(row)
    total = len(rows)
    rows = rows[:N_LABELS]
    slugs = {b.tm: b.slug for b in books()}
    for row in rows:
        row["slugs"] = {e["tm"]: slugs[e["tm"]] for e in row["shown"]["evidence"] if e["tm"] in slugs}
    sheet = build(rows, DATA / "review" / "judge_sheet.html")
    (DATA / "review" / "judge_items.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    used = {r["question_id"] for r in rows}
    per_q = Counter(r["question_id"] for r in rows)
    books_of = Counter(e for r in rows for e in dict.fromkeys(ev["tm"] for ev in r["shown"]["evidence"]))
    stats = {
        "n": len(rows),
        "unique_claims_before_cut": total,
        "duplicates_removed": sum(len(done[q]["claims"]) for q in ran) - total,
        "questions_run": len(ran),
        "questions_used": len(used),
        "questions_by_status": Counter(done[q]["status"] for q in ran),
        "claude_calls": sum(done[q]["claude_calls"] + done[q].get("rejudge_calls", 0) for q in ran),
        "judge_verdict_quote_only": Counter(r["verdict"] for q in ran for r in done[q].get("claims_quote_only", [])),
        "rubric": rows[0]["rubric"],
        "judge_model": rows[0]["model_served"],
        "judge_verdict": Counter(r["verdict"] for r in rows),
        "by_type": Counter(r["type"] for r in rows),
        "by_lang": Counter(r["lang"] for r in rows),
        "by_book_cited": dict(books_of.most_common()),
        "by_book_first_quote": dict(Counter(r["shown"]["evidence"][0]["tm"] for r in rows).most_common()),
        "claims_per_question": {
            "min": min(per_q.values()),
            "max": max(per_q.values()),
            "mean": round(len(rows) / len(per_q), 2),
        },
        "judge_verdict_by_type": {
            t: Counter(r["verdict"] for r in rows if r["type"] == t) for t in sorted({r["type"] for r in rows})
        },
        "question_ids": [q for q in ran if q in used],
        "sheet": str(sheet.relative_to(ROOT)),
    }
    (ROOT / "eval" / "judge_labels150.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in stats.items() if k != "question_ids"}, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--first", type=int, help="並べた開発用の問いの先頭から何問を回すか")
    ap.add_argument("--shard", default="0/1", help="k/n: 先頭 --first 問のうち k 番目から n 問おきを回す")
    ap.add_argument("--max-calls", type=int, default=0)
    ap.add_argument("--build", action="store_true", help="回した結果からラベルの頁を作る")
    ap.add_argument("--rejudge", action="store_true", help="最初の版の主張を引用の前後の文つきで採点し直す")
    args = ap.parse_args()
    if args.build:
        build_sheet()
        return
    if args.rejudge:
        rejudge(args.max_calls)
        return
    if not args.first or not args.max_calls:
        ap.error("--first と --max-calls が要ります")
    k, n = (int(x) for x in args.shard.split("/"))
    run(args.first, (k, n), args.max_calls)


if __name__ == "__main__":
    main()
