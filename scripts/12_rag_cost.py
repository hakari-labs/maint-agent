"""1 問の費用の実測 (設計書 §5.2 の「1 回きりの RAG」の行を置き換える・週 2)。

開発用から 10 問 (種類の比で層にして無作為・種は固定) を、素の RAG (英訳 Haiku 5.5 → 検索 → 回答 Sonnet 5.5) で流す。
LLM は claude -p。トークンは gateledger の記録 (data/runs/) から読み、金額は Bedrock global の単価。
検索は 11_retrieval_compare.py で一番良かった埋め込みと方式 (英訳ありの中で) を使う。埋め込みの費用も足す。
CLI のトークンには CLI の指示の枠 (約 0.6k) が入るので、Bedrock へ直接送る時より少し多めに出る。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/12_rag_cost.py
"""

import json
import random
import statistics
from collections import defaultdict

from gateledger import Ledger

from hozen import DATA, ROOT
from hozen.evalset import SEED, allocate, load_questions
from hozen.llm import ClaudeCLIProvider
from hozen.rag import make_rag_pipeline
from hozen.search import Index, make_embedder

N = 10
retr = json.loads((ROOT / "eval" / "retrieval_dev.json").read_text())
q1_configs = {k: v for k, v in retr["configs"].items() if k.endswith("|q1")}
best = max(q1_configs, key=lambda k: (q1_configs[k]["all"]["MRR"][0], q1_configs[k]["all"]["R@10"][0]))
emb_name, mode, _ = best.split("|")

dev = load_questions("dev")
rng = random.Random(SEED)
by_type = defaultdict(list)
for r in dev:
    by_type[r["type"]].append(r)
take = allocate({t: len(v) for t, v in by_type.items()}, N)
sample = [r for t in sorted(by_type) for r in rng.sample(by_type[t], take[t])]

emb = make_embedder(emb_name)
ledger = Ledger(DATA / "runs")
pipe = make_rag_pipeline(ClaudeCLIProvider(raw_dir=DATA / "rag_raw"), ledger, Index.open(emb_name, embedder=emb), mode)
runs = []
for r in sample:
    before = getattr(emb, "tokens", 0)
    res = pipe.run(r["question"])
    calls = [json.loads(line) for line in (DATA / "runs" / f"{res.run_id}.jsonl").read_text().splitlines()]
    per_stage = {
        c["stage"]: {
            "input": c["usage"]["input"],
            "output": c["usage"]["output"],
            "usd": c["cost_usd"],
            "ms": c["latency_ms"],
            "served": c["model_served"],
        }
        for c in calls
        if c["type"] == "call"
    }
    end = next(c for c in calls if c["type"] == "run_end")
    embed_usd = (getattr(emb, "tokens", 0) - before) * getattr(emb, "PRICES", {}).get(emb_name, 0) / 1e6
    llm_ms = sum(s["ms"] for s in per_stage.values())
    runs.append(
        {
            "id": r["id"],
            "type": r["type"],
            "lang": r["lang"],
            "run_id": res.run_id,
            "stages": per_stage,
            "llm_usd": res.cost,
            "embed_usd": embed_usd,
            "usd": res.cost + embed_usd,
            "llm_ms": llm_ms,
            "no_evidence": res.output["answer"].get("no_evidence"),
            "status": end.get("status"),
        }
    )
    print(
        r["id"],
        r["type"],
        f"${res.cost + embed_usd:.4f}",
        f"{llm_ms / 1000:.1f}s",
        "no_evidence",
        res.output["answer"].get("no_evidence"),
        flush=True,
    )

usd = [x["usd"] for x in runs]
secs = sorted(x["llm_ms"] / 1000 for x in runs)
stage_tok = {
    s: {k: statistics.median(x["stages"][s][k] for x in runs) for k in ("input", "output", "usd")}
    for s in ("Q1_translate", "answer")
}
out = {
    "n": len(runs),
    "retrieval": best,
    "models": {"Q1": "claude-haiku-5-5", "answer": "claude-sonnet-5-5"},
    "prices": "prices/bedrock-global-2026-11.toml",
    "usd": {"median": statistics.median(usd), "mean": statistics.mean(usd), "max": max(usd)},
    "seconds_llm": {"p50": statistics.median(secs), "max": secs[-1]},
    "stage_median": stage_tok,
    "runs": runs,
}
(ROOT / "eval" / "rag_cost_dev10.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
print(json.dumps({k: out[k] for k in ("retrieval", "usd", "seconds_llm", "stage_median")}, indent=1))
