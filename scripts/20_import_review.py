"""人が問いを確かめた結果 (scripts/13 の頁の「書き出し」human_review.json) を eval/questions.jsonl に取り込む。

「はい」の問いは review_status を human_checked にし、human_review (時刻・メモ) を足す。問いの中身は変えない。
「いいえ」と未回答の問いは触らず、id とメモを一覧に出す (直すか外すかは人が決め、直したら頁で「はい」を付け直す)。
scripts/10・15 を回し直すと questions.jsonl が書き直されて人の確認が消えるので、その後はこれをもう一度回す。
使い方: .venv/bin/python -I scripts/20_import_review.py <human_review.json>
"""

import argparse
import json
from pathlib import Path

from hozen.evalset import QUESTIONS, load_questions


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("review", type=Path, help="頁の「書き出し」で保存した human_review.json")
    args = ap.parse_args()
    answers = json.loads(args.review.read_text(encoding="utf-8"))["answers"]
    rows = load_questions()
    unknown = sorted(set(answers) - {r["id"] for r in rows})
    if unknown:
        raise SystemExit(f"評価セットに無い id があります: {unknown[:10]}")
    for r in rows:
        a = answers.get(r["id"], {})
        if a.get("ok") is True:
            r["review_status"] = "human_checked"
            r["human_review"] = {"at": a.get("at"), "memo": a.get("memo", "")}
    QUESTIONS.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    test = [r for r in rows if r["split"] == "test"]
    rejected = [r["id"] for r in test if answers.get(r["id"], {}).get("ok") is False]
    open_ = [r["id"] for r in test if r["review_status"] != "human_checked" and r["id"] not in rejected]
    print(
        f"テスト用 {len(test)} 問: 確認済み {len(test) - len(rejected) - len(open_)}・いいえ {len(rejected)}・未回答 {len(open_)}"
    )
    for qid in rejected:
        print(f"  いいえ {qid}: {answers[qid].get('memo', '')}")


if __name__ == "__main__":
    main()
