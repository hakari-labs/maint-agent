"""G4 (警告文の引き継ぎ) を狭めた時の取りこぼしを、保存済みの開発用 10 問で数える (週 3 の審査の 5・LLM なし)。

旧い規則: 原因が引いた塊の中の警告文すべて (設計書 §4.4 の「引いた手順の塊に警告文があれば」)。
新しい規則: 引用の位置で効いている警告文だけ (hozen.gates.warnings_for・引用より前で、段落の番号を挟まない物)。
回答 (Q4 の最後の応答) は data/ask_raw/ の claude -p の控えから、台帳の Q4 の呼び出しとトークン数で結んで読む。
塊は取り込みの結果から引き直す。どちらの規則でも、原因の warnings に既にある警告文 (先頭 6 語) は数えない。
結果は eval/g4_rule_diff.json (旧い規則だけが足す警告文の一覧つき。目で見る用)。
使い方: .venv/bin/python -I scripts/18_g4_rule_diff.py
"""

import json
from collections import Counter

from hozen import DATA, ROOT
from hozen.ask import parse_json
from hozen.gates import _warning_at, missing_warnings, norm
from hozen.search import collect_chunks


def all_warnings(chunk: dict) -> list[str]:
    """旧い規則: 塊の中の警告文すべて。"""
    lines = chunk["text"].splitlines()
    return list(dict.fromkeys(w for i in range(len(lines)) if (w := _warning_at(lines, i)[1])))


def head(warning: str) -> str:
    return " ".join(norm(warning.split(":", 1)[1]).split()[:6])


def q4_answers() -> dict[tuple[int, int], dict]:
    """claude -p の控えを (入力のトークン, 出力のトークン) で引けるようにする。"""
    out = {}
    for path in (DATA / "ask_raw").glob("*.json"):
        r = json.loads(path.read_text())
        u = r["usage"]
        prompt = u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
        out[(prompt, u["output_tokens"])] = parse_json(r["result"])
    return out


def main() -> None:
    chunks = {c["id"]: c for c in collect_chunks()}
    raws = q4_answers()
    result: dict = {
        "rule_old": "塊の中の警告文すべて",
        "rule_new": "引用の位置で効いている警告文 (hozen.gates.warnings_for)",
        "forms": {},
    }
    for form in ("rag", "agent"):
        runs = json.loads((ROOT / "eval" / f"answer_dev10_{form}.json").read_text())["runs"]
        rows, only_old = [], []
        for run in runs:
            recs = [json.loads(x) for x in (DATA / "runs" / f"{run['run_id']}.jsonl").read_text().splitlines()]
            q4 = [r for r in recs if r["type"] == "call" and r["stage"] == "Q4_answer"]
            if not q4:
                continue  # G1 で止めた問い
            u = q4[-1]["usage"]
            answer = raws[(u["input"], u["output"])]
            causes = answer.get("causes") or []
            cited = {e["source_id"] for c in causes for e in c.get("evidence") or [] if e["source_id"] in chunks}
            new = missing_warnings({"causes": causes}, [chunks[i] for i in cited])
            new_keys = {(m["cause"], head(m["warning"])) for m in new}
            n_old = 0
            for c in causes:
                given = " ".join(norm(w) for w in c.get("warnings") or [])
                seen = set()
                for e in c.get("evidence") or []:
                    for w in all_warnings(chunks[e["source_id"]]) if e["source_id"] in chunks else []:
                        key = (c.get("cause", ""), head(w))
                        if key[1] in given or key in seen:
                            continue
                        seen.add(key)
                        n_old += 1
                        if key not in new_keys:
                            only_old.append(
                                {
                                    "id": run["id"],
                                    "cause": c.get("cause", ""),
                                    "source_id": e["source_id"],
                                    "quote": e.get("quote", ""),
                                    "warning": w,
                                }
                            )
            rows.append(
                {
                    "id": run["id"],
                    "causes": len(causes),
                    "warnings_in_answer": sum(len(c.get("warnings") or []) for c in causes),
                    "add_old": n_old,
                    "add_new": len(new),
                }
            )
        result["forms"][form] = {
            "questions": len(rows),
            "add_old": sum(r["add_old"] for r in rows),
            "add_new": sum(r["add_new"] for r in rows),
            "only_old": len(only_old),
            "only_old_by_question": Counter(x["id"] for x in only_old),
            "rows": rows,
            "only_old_items": only_old,
        }
        print(form, {k: v for k, v in result["forms"][form].items() if k not in ("rows", "only_old_items")}, flush=True)
    (ROOT / "eval" / "g4_rule_diff.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
