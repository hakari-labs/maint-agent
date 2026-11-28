"""ラベルの画面 (judge_sheet) に添える「判断の助けの日本語訳」を作る。

人 (日本語話者) が英語のマニュアルの文で判定するのは重いので、問い・主張 (原因・理由・次の確認)・引用・前後の文に参考訳を付ける。
判定は原文で付ける (訳は κ の対象ではない)。訳は 1 件 (= 判定 1 件) につき `claude -p` を 1 回。技術用語は原語を括弧で残し、
部品の番号・頁番号・WARNING などは変えない。費用は CLI だけ (API キーは使わない)。

出力: data/review/judge_items_ja.json = {judged_fp: {"question", "cause", "why", "next_check", "evidence": [{"quote", "passage"}]}}。
途中で止まっても、できた件は残す (再実行は残りの件だけ)。呼び出しは --max-calls (既定 160) で打ち切る。

使い方: .venv/bin/python -I -m hozen.review.translate_ja [judge_items.jsonl] [-o judge_items_ja.json]
その後 judge_sheet に --ja で渡す: .venv/bin/python -I -m hozen.review.judge_sheet <JSONL> --ja <訳の JSON>
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from hozen import DATA
from hozen.llm import ClaudeCLIProvider

MODEL = "claude-sonnet-5-5"
SYSTEM = (
    "あなたは英語の整備マニュアル (米軍の技術マニュアル・TM) を日本語に訳す翻訳者です。"
    "読み手は日本語話者で、英語の原文が正しいかを判定する前に、意味をつかむための参考訳として使います。"
    "原文に無い内容を足さない・省かない・言い換えて要約しない。原文の意味を保ち、自然な日本語で訳す。"
)
PROMPT = """次の JSON の文字列をすべて日本語に訳し、同じ形の JSON だけを返してください (説明・コードブロックは不要)。

決まり:
- 技術用語は日本語に訳し、初出の所に原語を括弧で残す (例: 燃料フィルター (fuel filter))。
- 部品の番号 (例: (12)・WP 0005 00・TM 9-6115-671-14)・頁番号・図番号・型番・単位・WARNING / CAUTION / NOTE の語・WP や TM の名前は、訳さずそのまま残す。
- "passage" は PDF から抜いた文で、行が途中で折れていたり、見出しや頁の表題が混ざったりしている。意味が通る日本語の文に訳し、頁の表題などの断片もそのまま (訳せる所だけ訳して) 並べる。段落の区切りは改行 1 つで残す。
- 引用 ("quote") は原文に 1 文字ずつ対応する逐語訳にし、言い換えない。
- キーと配列の長さ・順番は変えない。値が空文字なら空文字のまま返す。

{payload}"""


def source_of(item: dict[str, Any]) -> dict[str, Any]:
    sh = item["shown"]
    c = sh.get("claim") or {}
    return {
        "question": sh.get("question") or "",
        "cause": c.get("cause") or "",
        "why": c.get("why") or "",
        "next_check": c.get("next_check") or "",
        "evidence": [{"quote": e.get("quote") or "", "passage": e.get("passage") or ""} for e in sh["evidence"]],
    }


def parse(text: str, src: dict[str, Any]) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    out = json.loads(m.group(0) if m else text)
    keys = ("question", "cause", "why", "next_check")
    if not all(isinstance(out.get(k), str) for k in keys):
        raise ValueError("文字列の欄が足りません")
    ev = out.get("evidence")
    if not (
        isinstance(ev, list)
        and len(ev) == len(src["evidence"])
        and all(
            isinstance(e, dict) and isinstance(e.get("quote"), str) and isinstance(e.get("passage"), str) for e in ev
        )
    ):
        raise ValueError("evidence の形が違います")
    for k in keys:  # 空の欄が空のまま・中身のある欄が空にならない
        if bool(src[k]) != bool(out[k].strip()):
            raise ValueError(f"{k} の空かどうかが原文と違います")
    for s, o in zip(src["evidence"], ev):
        if bool(s["quote"]) != bool(o["quote"].strip()) or bool(s["passage"]) != bool(o["passage"].strip()):
            raise ValueError("evidence の空かどうかが原文と違います")
    return {**{k: out[k] for k in keys}, "evidence": [{"quote": e["quote"], "passage": e["passage"]} for e in ev]}


def main() -> None:
    ap = argparse.ArgumentParser(description="ラベルの画面に添える日本語訳を作る (claude -p・件ごとに 1 回)")
    ap.add_argument("items", type=Path, nargs="?", default=DATA / "review" / "judge_items.jsonl")
    ap.add_argument("-o", "--out", type=Path, default=DATA / "review" / "judge_items_ja.json")
    ap.add_argument("--max-calls", type=int, default=160)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    items = [json.loads(line) for line in args.items.read_text(encoding="utf-8").splitlines() if line.strip()]
    done: dict[str, Any] = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {}
    todo = [i for i in items if i["judged_fp"] not in done]
    provider = ClaudeCLIProvider(raw_dir=args.out.parent / "translate_raw")
    lock = threading.Lock()
    calls = 0

    def one(item: dict[str, Any]) -> str | None:
        nonlocal calls
        src = source_of(item)
        prompt = PROMPT.format(payload=json.dumps(src, ensure_ascii=False))
        for attempt in range(2):  # 形が違う時だけ 1 回やり直す (全体の上限は --max-calls)
            with lock:
                if calls >= args.max_calls:
                    return "呼び出しの上限"
                calls += 1
            try:
                text = provider.complete(MODEL, [{"role": "user", "content": prompt}], system=SYSTEM).text
                tr = parse(text, src)
            except Exception as e:  # noqa: BLE001 - 件ごとに理由を残して続ける
                err = f"{type(e).__name__}: {e}"
                continue
            with lock:
                done[item["judged_fp"]] = tr
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
            return None
        return err

    with ThreadPoolExecutor(args.workers) as ex:
        errs = [(i["judged_fp"], r) for i, r in zip(todo, ex.map(one, todo)) if r]
    print(f"訳 {len(done)} / {len(items)} 件 · claude -p {calls} 回 · 失敗 {len(errs)} 件 -> {args.out}")
    for fp, e in errs:
        print("  失敗", fp[:19], e)


if __name__ == "__main__":
    main()
