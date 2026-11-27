"""G1 (根拠は足りるか) を開発用の D と C の問いで確かめる (週 4・テスト用を凍結し直す前)。テスト用は開かない。

Q1 (正規化) だけを claude -p で呼び、Q2 の検索と G1 の判定は hozen.ask と同じ関数で出す (Q3・Q4 は回さない)。
見る事: D (作業記録の問い) が G1 を通るか。C (答えの無い問い) の止まり方が崩れないか。
結果は eval/g1_dev_check.json。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/21_g1_dev_check.py
"""

import json
from collections import Counter

from hozen import ROOT
from hozen.ask import EMBEDDER, Q1_MODEL, Q1_PROMPT, Q1_SYSTEM, parse_json
from hozen.corpus import books
from hozen.evalset import load_questions
from hozen.gates import grounds_findings
from hozen.llm import ClaudeCLIProvider
from hozen.search import POOL, Index

OUT = ROOT / "eval" / "g1_dev_check.json"


def main() -> None:
    questions = [q for q in load_questions("dev") if q["type"] in ("C", "D")]
    catalog = {b.tm: b.title[:160] for b in books()}
    provider, index = ClaudeCLIProvider(), Index.open(EMBEDDER)
    rows = []
    for q in questions:
        prompt = Q1_PROMPT.format(catalog="\n".join(f"{tm}: {t}" for tm, t in catalog.items()), question=q["question"])
        reply = parse_json(provider.complete(Q1_MODEL, [{"role": "user", "content": prompt}], system=Q1_SYSTEM).text)
        equipment = [str(e) for e in reply.get("equipment") or [] if e in catalog]
        pool = index.search(q["question"], k=POOL, mode="dense", equipment=equipment)
        top_sim = max((h["dense_sim"] for h in pool), default=0.0)
        named, wo = reply.get("named_equipment") or None, reply.get("asks_work_orders") is True
        reasons = grounds_findings(top_sim, named, equipment, wo)
        rows.append(
            {
                "id": q["id"],
                "type": q["type"],
                "subtype": q.get("subtype"),
                "named_equipment": named,
                "equipment": equipment,
                "asks_work_orders": wo,
                "top_sim": round(top_sim, 4),
                "g1_stops": bool(reasons),
                "reasons": reasons,
            }
        )
        print(q["id"], "止める" if reasons else "通す", named, wo, flush=True)
    summary = {
        f"{t}/{s}": dict(
            Counter("止める" if r["g1_stops"] else "通す" for r in rows if (r["type"], r["subtype"]) == (t, s))
        )
        for t, s in sorted({(r["type"], r["subtype"]) for r in rows}, key=str)
    }
    OUT.write_text(
        json.dumps(
            {"q1_model": Q1_MODEL, "embedder": EMBEDDER, "claude_calls": len(rows), "summary": summary, "rows": rows},
            ensure_ascii=False,
            indent=1,
        )
        + "\n"
    )
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
