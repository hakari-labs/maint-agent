"""検索の比べ (設計書 §4.8 の 1 行目・週 2)。開発用の問いだけを使う (テスト用は開かない)。

3 つの埋め込み × 3 つの方式 (dense / bm25 / hybrid) × 問いを英語の検索語に直す / 直さない を、
正解の頁を持つ開発用の問い (A と B) で Recall@5・@8・@10 と MRR、95% のブートストラップ区間で出す。
比べは同じ問いの対の差 (区間と並べ替え検定)。設備の名指しの加点は使わない (Q1 がまだ無いため)。

問いの英訳は hozen.rag の Q1 と同じ依頼文を claude -p (Haiku 5.5・設計書 §5.1 の正規化のモデル) で 1 問 1 回。gateledger の記録 (data/runs/) に残り、
金額は Bedrock global の単価。Bedrock の埋め込みは問い文を引く時だけ使い、トークンを数える。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/11_retrieval_compare.py
問いを減らした (審査で外した) 後は、検索も LLM も回さず、保存済みの順位 (eval/retrieval_dev.json の per_question) から出し直す:
        .venv/bin/python -I scripts/11_retrieval_compare.py --reuse
"""

import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from gateledger import Ledger, Pipeline

from hozen import DATA, ROOT
from hozen.evalset import PRICES, WORK, load_questions
from hozen.llm import ClaudeCLIProvider
from hozen.metrics import (
    bootstrap_ci,
    gold_ranks,
    holm,
    paired_test,
    recall_at,
    reciprocal_rank,
)
from hozen.rag import Q1_MODEL, Q1_PROMPT, Q1_SYSTEM
from hozen.search import Index, make_embedder

EMBEDDERS = ("BAAI/bge-small-en-v1.5", "amazon.titan-embed-text-v2:0", "cohere.embed-multilingual-v3")
MODES = ("dense", "bm25", "hybrid")
K = 10
TM_BIG = "TM 9-6115-671-14"


class CachedEmbedder:
    """同じ問い文を 2 回埋め込まない (dense と hybrid で同じ問いを引くため)。"""

    def __init__(self, inner):
        self.inner, self.name, self._cache = inner, inner.name, {}

    def embed_query(self, text):
        if text not in self._cache:
            self._cache[text] = self.inner.embed_query(text)
        return self._cache[text]


def translate_all(questions):
    pipe = Pipeline(
        "q1_translate", ledger=Ledger(DATA / "runs"), prices=PRICES, llm=ClaudeCLIProvider(raw_dir=DATA / "q1_raw")
    )

    @pipe.stage("Q1_translate", model=Q1_MODEL)
    def translate(ctx, q):
        return (
            ctx.llm.complete([{"role": "user", "content": Q1_PROMPT.format(q=q)}], system=Q1_SYSTEM)
            .text.strip()
            .strip('"')
        )

    def one(r):
        path = WORK / f"q1_{r['id']}.json"
        if not path.exists():
            res = pipe.run(r["question"])
            path.write_text(
                json.dumps({"run_id": res.run_id, "query": res.output, "cost_usd": res.cost}, ensure_ascii=False)
            )
        return json.loads(path.read_text())

    with ThreadPoolExecutor(4) as ex:
        return dict(zip((r["id"] for r in questions), ex.map(one, questions)))


def summarize(per_q, ids):
    """per_q[id] = ranks。指標ごとに (平均, 下, 上) と n。"""
    rows = [per_q[i] for i in ids]
    out = {"n": len(rows)}
    for name, f in (
        ("R@5", lambda r: recall_at(r, 5)),
        ("R@8", lambda r: recall_at(r, 8)),
        ("R@10", lambda r: recall_at(r, 10)),
        ("MRR", reciprocal_rank),
    ):
        out[name] = [round(x, 3) for x in bootstrap_ci([f(r) for r in rows])]
    return out


def main():
    qs = [r for r in load_questions("dev") if r["gold"]]
    reuse = "--reuse" in sys.argv
    old = json.loads((ROOT / "eval" / "retrieval_dev.json").read_text()) if reuse else None
    tr = {i: {"query": q, "cost_usd": 0.0} for i, q in old["q1_queries"].items()} if reuse else translate_all(qs)
    queries = {"raw": {r["id"]: r["question"] for r in qs}, "q1": {r["id"]: tr[r["id"]]["query"] for r in qs}}
    ranks, embed_cost = {}, {}
    if reuse:
        ranks = {tuple(k.split("|")): {r["id"]: v[r["id"]] for r in qs} for k, v in old["per_question"].items()}
        embed_cost = old["embed_query_cost"]
    for name in () if reuse else EMBEDDERS:
        emb = make_embedder(name)
        idx = Index.open(name, embedder=CachedEmbedder(emb))
        for mode in MODES:
            for qv, qmap in queries.items():
                ranks[(name, mode, qv)] = {
                    r["id"]: gold_ranks(idx.search(qmap[r["id"]], k=K, mode=mode), r["gold"]) for r in qs
                }
        if hasattr(emb, "tokens"):
            embed_cost[name] = {"tokens": emb.tokens, "usd": round(emb.cost_usd, 6)}

    groups = {
        "all": [r["id"] for r in qs],
        "A": [r["id"] for r in qs if r["type"] == "A"],
        "B": [r["id"] for r in qs if r["type"] == "B"],
        "lang_en": [r["id"] for r in qs if r["lang"] == "en"],
        "lang_ja": [r["id"] for r in qs if r["lang"] == "ja"],
        **{f"style_{st}": [r["id"] for r in qs if r["style"] == st] for st in ("doc_en", "field_en", "ja")},
        f"without_{TM_BIG}": [r["id"] for r in qs if r["tm"] != TM_BIG],
    }
    by_book = defaultdict(list)
    for r in qs:
        by_book[r["tm"]].append(r["id"])
    configs = {}
    for key, per_q in ranks.items():
        configs["|".join(key)] = {g: summarize(per_q, ids) for g, ids in groups.items() if ids} | {
            "by_book": {tm: summarize(per_q, ids) for tm, ids in sorted(by_book.items())}
        }

    def scores(key, metric):
        f = (lambda r: recall_at(r, 10)) if metric == "R@10" else reciprocal_rank
        return [f(ranks[key][r["id"]]) for r in qs]

    best = max(ranks, key=lambda k: (configs["|".join(k)]["all"]["MRR"][0], configs["|".join(k)]["all"]["R@10"][0]))
    compare = {"best": "|".join(best), "vs_best": {}, "q1_vs_raw": {}, "mode_vs_mode": {}}
    for key in ranks:
        if key != best:
            compare["vs_best"]["|".join(key)] = {
                m: paired_test(scores(best, m), scores(key, m)) for m in ("R@10", "MRR")
            }
    for name in EMBEDDERS:
        for mode in MODES:
            compare["q1_vs_raw"][f"{name}|{mode}"] = {
                m: paired_test(scores((name, mode, "q1"), m), scores((name, mode, "raw"), m)) for m in ("R@10", "MRR")
            }
        for a, b in (("hybrid", "dense"), ("hybrid", "bm25"), ("dense", "bm25")):
            compare["mode_vs_mode"][f"{name}|q1|{a}-{b}"] = {
                m: paired_test(scores((name, a, "q1"), m), scores((name, b, "q1"), m)) for m in ("R@10", "MRR")
            }
    # 英訳の効き方は言語で逆向きになりうるので、言語ごとに対の差を出す (英語と日本語を混ぜた平均だけでは打ち消し合う)
    by_lang = {lang: [i for i, r in enumerate(qs) if r["lang"] == lang] for lang in ("en", "ja")}
    compare["q1_vs_raw_by_lang"] = {}
    for name in EMBEDDERS:
        for mode in ("dense", "bm25"):
            for lang, idx in by_lang.items():
                a, b = scores((name, mode, "q1"), "R@10"), scores((name, mode, "raw"), "R@10")
                compare["q1_vs_raw_by_lang"][f"{name}|{mode}|{lang}"] = paired_test(
                    [a[i] for i in idx], [b[i] for i in idx]
                )
    # 一番良い構成との比べは相手が多いので Holm で補正する。bm25 は埋め込みに依らず同じ順位なので 1 つに数える
    distinct, seen = [], {}
    for key in ranks:
        if key == best:
            continue
        profile = tuple(tuple(ranks[key][r["id"]]) for r in qs)
        if profile in seen:
            seen[profile].append("|".join(key))
        else:
            seen[profile] = ["|".join(key)]
            distinct.append("|".join(key))
    compare["holm"] = {"opponents": {k: next(v for v in seen.values() if v[0] == k) for k in distinct}}
    for m in ("R@10", "MRR"):
        res = holm([compare["vs_best"][k][m]["p"] for k in distinct])
        compare["holm"][m] = dict(zip(distinct, res, strict=True))
    q1_cost = [t["cost_usd"] for t in tr.values()]
    out = {
        "split": "dev",
        "n_questions": len(qs),
        "k": K,
        "equipment_boost": False,
        "configs": configs,
        "compare": compare,
        "q1": old["q1"]
        if reuse
        else {
            "model": Q1_MODEL,
            "calls": len(q1_cost),
            "usd_total": round(sum(q1_cost), 6),
            "usd_mean": round(sum(q1_cost) / len(q1_cost), 6),
        },
        "embed_query_cost": embed_cost,
        "per_question": {"|".join(k): v for k, v in ranks.items()},
        "q1_queries": {i: t["query"] for i, t in tr.items()},
    }
    (ROOT / "eval" / "retrieval_dev.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for key in sorted(configs, key=lambda k: -configs[k]["all"]["MRR"][0]):
        a = configs[key]["all"]
        print(
            f"{key:<45} R@5 {a['R@5'][0]:.2f} R@10 {a['R@10'][0]:.2f} [{a['R@10'][1]:.2f},{a['R@10'][2]:.2f}] MRR {a['MRR'][0]:.3f}"
        )
    print("best", compare["best"], "q1 $", out["q1"]["usd_total"], "embed", embed_cost)


if __name__ == "__main__":
    main()
