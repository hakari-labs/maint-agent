"""質問の処理 (Q1〜Q4 とゲート G1〜G4) を開発用の 10 問で回す (週 3・動いた事の確かめ)。

問いは週 2 の素の RAG の費用の実測と同じ 10 問 (eval/rag_cost_dev10.json の id・A 6・B 1・C 3)。テスト用は開かない。
形を 1 つずつ回す (別のプロセスで 2 つの形を同時に回せる。埋め込みのトークンの数え方がプロセスごとのため)。
claude -p の呼び出しは --max-calls で打ち切る。結果は 1 問ごとに eval/answer_dev10_<形>.json へ書き足す。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/16_answer_dev10.py --form agent --max-calls 75
"""

import argparse
import json
from datetime import datetime
from typing import Any

from gateledger import Completion, Ledger

from hozen import DATA, ROOT
from hozen.ask import EMBEDDER, make_pipeline
from hozen.evalset import load_questions
from hozen.llm import ClaudeCLIProvider
from hozen.search import Index


class CallBudget:
    """claude -p の呼び出しの数を数え、上限を超える前に止める。"""

    def __init__(self, inner: ClaudeCLIProvider, limit: int) -> None:
        self.inner, self.limit, self.used = inner, limit, 0

    def complete(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Completion:
        if self.used >= self.limit:
            raise RuntimeError(f"claude -p の呼び出しが上限 {self.limit} 回に達しました")
        self.used += 1
        return self.inner.complete(model, messages, **kwargs)


def summarize(q: dict[str, Any], out: dict[str, Any], run_id: str) -> dict[str, Any]:
    recs = [json.loads(line) for line in (DATA / "runs" / f"{run_id}.jsonl").read_text().splitlines()]
    calls = [r for r in recs if r["type"] == "call"]
    gates = [{k: r[k] for k in ("gate", "attempt", "verdict")} | {"findings": len(r["findings"])}
             for r in recs if r["type"] == "gate"]
    cited = [(e["source_id"].split(":")[0], e["page"]) for c in out["causes"] for e in c["evidence"]]
    groups_hit = [any((g["slug"], g["page"]) in cited for g in group) for group in q["gold"]]
    stage_cost: dict[str, float] = {}
    for c in calls:
        stage_cost[c["stage"]] = stage_cost.get(c["stage"], 0.0) + c["cost_usd"]
    ts = [datetime.fromisoformat(r["ts"]) for r in recs if r["type"] in ("run_start", "run_end")]
    return {
        "id": q["id"], "type": q["type"], "lang": q["lang"], "style": q["style"], "question": q["question"],
        "gold": q["gold"], "run_id": run_id, "status": out["status"], "equipment": out["equipment"],
        "causes": [{"rank": c["rank"], "cause": c["cause"], "pages": [f"{e['tm']} p{e['page']}" for e in c["evidence"]],
                    "warnings": len(c["warnings"])} for c in out["causes"]],
        "dropped": [d["cause"] for d in out["dropped"]], "missing_info": out["missing_info"],
        "gold_groups_hit": groups_hit, "gates": gates,
        "llm_calls": sum(1 for c in calls if c["model_served"].startswith("claude")),
        "tool_calls": sum(1 for t in out["trace"] if "tool" in t),
        "cost_usd": sum(c["cost_usd"] for c in calls), "stage_cost": stage_cost,
        "embed_usd": sum(c["cost_usd"] for c in calls if not c["model_served"].startswith("claude")),
        "llm_seconds": sum(c["latency_ms"] for c in calls) / 1000, "wall_seconds": (ts[-1] - ts[0]).total_seconds(),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--form", choices=("agent", "rag"), required=True)
    ap.add_argument("--max-calls", type=int, required=True)
    args = ap.parse_args()
    ids = [r["id"] for r in json.loads((ROOT / "eval" / "rag_cost_dev10.json").read_text())["runs"]]
    dev = {q["id"]: q for q in load_questions("dev")}
    provider = CallBudget(ClaudeCLIProvider(raw_dir=DATA / "ask_raw"), args.max_calls)
    pipe = make_pipeline(args.form, index=Index.open(EMBEDDER), provider=provider, ledger=Ledger(DATA / "runs"))
    rows = []
    for qid in ids:
        res = pipe.run(dev[qid]["question"])
        row = summarize(dev[qid], res.output, res.run_id)
        rows.append(row)
        print(qid, row["status"], f"${row['cost_usd']:.4f}", f"{row['wall_seconds']:.0f}s", row["gold_groups_hit"],
              row["llm_calls"], flush=True)
        out = {"form": args.form, "n": len(rows), "claude_calls": provider.used, "embedder": EMBEDDER, "runs": rows}
        (ROOT / "eval" / f"answer_dev10_{args.form}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
