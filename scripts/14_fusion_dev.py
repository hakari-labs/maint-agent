"""bm25 を RRF で軽く混ぜるか と、G1 の類似度のしきい値を、開発用だけで決める (設計書 §4.3・§4.4・週 3)。

- 混ぜ方: dense は元の問いで引き (週 2 で英訳は dense に効かなかった)、bm25 は週 2 の英訳 (eval/retrieval_dev.json の
  q1_queries) で引く。点 = 1/(60 + dense の順位) + w/(60 + bm25 の順位)。w = 0 (dense だけ)・0.25・0.5・1 を比べる。
- G1: 答えのある開発用 43 問を誤って打ち切る率が 2% 以下になる、いちばん高いしきい値を、密ベクトルの類似度の最大値に置く。
  そのしきい値で、答えの無い開発用 22 問 (C) を何問打ち切れるかも出す。
- LLM は呼ばない。Bedrock は問い文の埋め込み (Titan v2) だけ。テスト用は開かない。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/14_fusion_dev.py
"""

import json
from typing import Any

from hozen import ROOT
from hozen.evalset import load_questions
from hozen.metrics import bootstrap_ci, gold_ranks, holm, paired_test, recall_at, reciprocal_rank
from hozen.search import RRF_K, BedrockEmbedder, Index

EMBEDDER = "amazon.titan-embed-text-v2:0"
WEIGHTS = (0.0, 0.25, 0.5, 1.0)
K = 8
MAX_FALSE_STOP = 0.02


def fuse(dense: list[dict[str, Any]], bm25: list[dict[str, Any]], w: float) -> list[dict[str, Any]]:
    score: dict[str, float] = {}
    rows: dict[str, dict[str, Any]] = {}
    for weight, hits in ((1.0, dense), (w, bm25)):
        for rank, h in enumerate(hits, 1):
            score[h["id"]] = score.get(h["id"], 0.0) + weight / (RRF_K + rank)
            rows.setdefault(h["id"], h)
    return [rows[i] for i in sorted(score, key=lambda i: -score[i])]


def main() -> None:
    dev = load_questions("dev")
    q1 = json.loads((ROOT / "eval" / "retrieval_dev.json").read_text())["q1_queries"]
    emb = BedrockEmbedder(EMBEDDER)
    idx = Index.open(EMBEDDER, embedder=emb)
    answerable = [q for q in dev if q["gold"]]
    unanswerable = [q for q in dev if q["type"] == "C"]

    ranks: dict[float, dict[str, list[int | None]]] = {w: {} for w in WEIGHTS}
    top_sim: dict[str, float] = {}
    for q in dev:
        dense = idx.dense(q["question"])
        top_sim[q["id"]] = max(h["dense_sim"] for h in dense)
        if not q["gold"]:
            continue
        bm25 = idx.bm25(q1[q["id"]])
        for w in WEIGHTS:
            ranks[w][q["id"]] = gold_ranks(fuse(dense, bm25, w), q["gold"])

    ids = [q["id"] for q in answerable]
    table = {}
    for w in WEIGHTS:
        r8 = [recall_at(ranks[w][i], K) for i in ids]
        mrr = [reciprocal_rank(ranks[w][i]) for i in ids]
        table[str(w)] = {
            "R@8": [round(x, 3) for x in bootstrap_ci(r8)],
            "MRR": [round(x, 3) for x in bootstrap_ci(mrr)],
        }
    compare = {}
    for metric, f in (("R@8", lambda r: recall_at(r, K)), ("MRR", reciprocal_rank)):
        base = [f(ranks[0.0][i]) for i in ids]
        tests = {str(w): paired_test([f(ranks[w][i]) for i in ids], base) for w in WEIGHTS[1:]}
        for (name, t), h in zip(tests.items(), holm([t["p"] for t in tests.values()]), strict=True):
            compare[f"{metric} w={name} - dense"] = {k: round(v, 3) for k, v in t.items() if k != "n"} | {
                "p_holm": round(h["p_holm"], 3)
            }

    # G1: 答えのある問いの類似度の最大値を小さい順に並べ、打ち切ってよい数 (2% 以下) の次の値の直前に置く
    sims = sorted(top_sim[i] for i in ids)
    allowed = int(len(sims) * MAX_FALSE_STOP)
    threshold = round(sims[allowed] - 0.0005, 3)
    caught = [q["id"] for q in unanswerable if top_sim[q["id"]] < threshold]
    out = {
        "split": "dev",
        "n_answerable": len(ids),
        "n_unanswerable": len(unanswerable),
        "embedder": EMBEDDER,
        "k": K,
        "fusion": table,
        "compare": compare,
        "g1": {
            "threshold": threshold,
            "max_false_stop": MAX_FALSE_STOP,
            "false_stops_allowed": allowed,
            "answerable_min_top_sim": round(sims[0], 4),
            "unanswerable_caught": caught,
            "unanswerable_top_sim": {q["id"]: round(top_sim[q["id"]], 4) for q in unanswerable},
            "answerable_top_sim": {i: round(top_sim[i], 4) for i in ids},
        },
        "embed_tokens": emb.tokens,
        "embed_cost_usd": emb.cost_usd,
    }
    (ROOT / "eval" / "fusion_dev.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({k: out[k] for k in ("fusion", "compare")}, indent=1))
    print(json.dumps({k: v for k, v in out["g1"].items() if "top_sim" not in k}, ensure_ascii=False))
    print("埋め込み", emb.tokens, "トークン", f"${emb.cost_usd:.5f}")


if __name__ == "__main__":
    main()
