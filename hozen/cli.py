"""コマンドの入口: hozen ingest / flow / index / search / ask。

PDF は信頼しない物として扱う: `.venv/bin/python -I -m hozen ...` か `.venv/bin/hozen ...` で、data/pdf の外から動かす。
埋め込みは CPU で動かす (GPU は動画の描画が使っている): CUDA_VISIBLE_DEVICES="" を付けて呼ぶ。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import DATA


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hozen", description="設備保全の文書の取り込みと検索")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ingest", help="I1〜I4 (表の字下げ解析・本文の分割)。LLM は使わない")
    a.add_argument("slugs", nargs="*", help="冊の slug (省くと 18 冊ぜんぶ)")
    a = sub.add_parser("flow", help="I3b 流れ図の頁を LLM で分岐にする (claude -p・結果のある頁は飛ばす)")
    a.add_argument("--limit", type=int, help="流す頁の数の上限 (試し用)")
    a.add_argument("--workers", type=int, default=4)
    a.add_argument("--max-calls", type=int, default=200)
    a = sub.add_parser("index", help="LanceDB の索引を作る (読み取り専用で開けるビルドの成果物)")
    a.add_argument("--embedder", default="BAAI/bge-small-en-v1.5")
    a = sub.add_parser("search", help="索引を引く")
    a.add_argument("query")
    a.add_argument("--mode", choices=("hybrid", "dense", "bm25"), default="hybrid")
    a.add_argument("-k", type=int, default=8)
    a.add_argument("--equipment", nargs="*", default=(), help="優先する冊 (slug か TM 番号)。絞り込まず加点する")
    a.add_argument("--embedder", default="BAAI/bge-small-en-v1.5")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("ask", help="問いに答える (Q1〜Q4 とゲート G1〜G4・claude -p と Titan v2 の索引)")
    a.add_argument("question")
    a.add_argument("--form", choices=("agent", "rag"), default="agent", help="agent = 調査つき / rag = 1 回きりの RAG")
    a.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")

    if args.cmd == "ingest":
        from gateledger import Ledger

        from .corpus import books
        from .ingest import OUT, ingest_book, make_pipeline

        todo = books(args.slugs or None)
        missing = [b.slug for b in todo if not b.pdf.exists()]
        if missing:
            raise SystemExit(
                f"data/pdf/ に PDF が {len(missing)} 冊ありません ({', '.join(missing[:3])}{' ほか' if len(missing) > 3 else ''})。"
                "先に `python -I scripts/03_download.py manuals/catalog.csv` で落としてください"
            )
        pipe = make_pipeline(Ledger(DATA / "runs"))
        summary = []
        for book in todo:
            s = ingest_book(pipe, book)
            print(json.dumps(s, ensure_ascii=False), flush=True)
            summary.append(s)
        if not args.slugs:
            (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    elif args.cmd == "flow":
        from .corpus import books
        from .flow import run_all
        from .ingest import OUT, read_jsonl
        from .llm import ClaudeCLIProvider

        pages = [
            dict(p, slug=b.slug)
            for b in books()
            if (OUT / b.slug / "pages.jsonl").exists()
            for p in read_jsonl(OUT / b.slug / "pages.jsonl")
            if p["layout"] == "flow"
        ]
        pages = pages[: args.limit] if args.limit else pages
        provider = ClaudeCLIProvider(raw_dir=DATA / "flow_raw")
        run_all(pages, provider, workers=args.workers, max_calls=args.max_calls)
    elif args.cmd == "index":
        from .search import build_index, make_embedder

        info = build_index(make_embedder(args.embedder))
        print(json.dumps(info, ensure_ascii=False, indent=1))
    elif args.cmd == "search":
        from .search import Index

        hits = Index.open(args.embedder).search(args.query, k=args.k, mode=args.mode, equipment=args.equipment)
        if args.json:
            print(json.dumps(hits, ensure_ascii=False, indent=1))
        for h in hits if not args.json else ():
            print(
                f"{h['rank']:>2} {h['score']:.4f} {h['tm']:<22} p{h['page_start']}-{h['page_end']} [{h['kind']}] {h['section'][:60]}"
            )
            print("     " + h["text"][:160].replace("\n", " / "))
    elif args.cmd == "ask":
        from .ask import ask

        out = ask(args.question, args.form)
        print(json.dumps(out, ensure_ascii=False, indent=1) if args.json else format_answer(out))
    return 0


def format_answer(out: dict[str, Any]) -> str:
    """端末向けの短い表示。原因ごとに出典の頁と引用、警告文。"""
    lines = [f"{out['status']} ({out['form']})  ${out['cost_usd']:.4f}  run {out['run_id']}"]
    for c in out["causes"]:
        lines.append(f"{c['rank']}. {c['cause']}\n   確認: {c['next_check']}")
        lines += [f'   出典: {e["tm"]} p{e["page"]} "{e["quote"]}"' for e in c["evidence"]]
        lines += [f"   ! {w}" for w in c["warnings"]]
    lines += [f"足りない情報: {m}" for m in out["missing_info"]]
    lines += [f"落とした候補 (引用が合わない): {d['cause']}" for d in out["dropped"]]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
