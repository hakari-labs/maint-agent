"""取り込み I1〜I4 (流れ図の I3b は flow.py)。1 冊 = gateledger の 1 回の実行 (LLM は使わないので料金は 0)。

結果は data/ingest/<slug>/ へ:
- pages.jsonl   1 行 1 頁 {page, text, ts, layout, lines_text}。ts = 故障探求の頁の判定、layout = 表の型か flow
- rows.jsonl    表の行のうち照合を通った物 {page, layout, group, symptom, test, cause, action, warning}
- dropped.jsonl 照合で捨てた行と、頁の文字の層に無かったセル
- chunks.jsonl  本文の塊 (表・流れ図として取り込む頁は除く)
"""

from __future__ import annotations

import hashlib
import json

import pymupdf
from gateledger import Gate, GateBlocked, Ledger, Pipeline, PriceTable

from . import DATA
from .chunk import chunks, page_blocks
from .corpus import Book
from .detect import third_party_hits, ts_kind
from .tables import PageText, extract, layout, missing_cells, page_lines

TEXT_RATIO_MIN = 0.5  # 文字の層のある頁がこれより少ない冊は外す (OCR はしない)
OUT = DATA / "ingest"


def make_pipeline(ledger: Ledger) -> Pipeline:
    pipe = Pipeline("ingest", ledger=ledger, prices=PriceTable.bundled("2026-11"))

    @pipe.stage("I1_fetch")
    def fetch(ctx, book: Book) -> dict:
        # 取得そのものは scripts/03_download.py (許した 2 つの場所だけから取り、SHA-256 を残す)。ここでは手元の物を確かめる
        data = book.pdf.read_bytes()
        doc = pymupdf.open(stream=data, filetype="pdf")
        hits = [f"p{i + 1}: {h}" for i, page in enumerate(doc) for h in third_party_hits(page.get_text("text"))]
        return {"book": book, "sha256": hashlib.sha256(data).hexdigest(), "third_party": hits[:5]}

    pipe.gate(
        "I1_fetch",
        Gate("sha256_matches_catalog", check=lambda out, book: out["sha256"] == book.sha256, on_fail="block"),
    )
    pipe.gate("I1_fetch", Gate("no_third_party_notice", check=lambda out, _: out["third_party"], on_fail="block"))

    @pipe.stage("I2_parse")
    def parse(ctx, prev: dict) -> dict:
        pages = []
        for i, page in enumerate(pymupdf.open(prev["book"].pdf), 1):
            text = page.get_text("text")
            rec = {
                "page": i,
                "text": text,
                "blocks": page_blocks(page),
                "ts": ts_kind(text),
                "layout": None,
                "lines_text": "",
            }
            if rec["ts"]:
                lines = page_lines(page)
                rec["lines_text"] = "\n".join(l["t"] for l in lines)
                # 列の見出しが無い "table" の頁は小さな流れ図 (TM 9-2815-260-24・TM 9-6115-671-14)
                rec["layout"] = (layout(lines) if rec["ts"] == "table" else None) or "flow"
            pages.append(rec)
        ratio = sum(len(p["text"].strip()) > 40 for p in pages) / len(pages)
        return {"book": prev["book"], "pages": pages, "text_ratio": round(ratio, 3)}

    pipe.gate("I2_parse", Gate("text_layer", check=lambda out, _: out["text_ratio"] >= TEXT_RATIO_MIN, on_fail="block"))

    @pipe.stage("I3a_tables")
    def tables(ctx, prev: dict) -> dict:
        doc = pymupdf.open(prev["book"].pdf)
        rows = []
        for p in prev["pages"]:
            if p["layout"] not in (None, "flow"):
                kind, page_rows = extract(doc[p["page"] - 1])
                rows += [dict(r, page=p["page"], layout=kind) for r in page_rows]
        return dict(prev, rows=rows)

    pipe.gate("I3a_tables", Gate("cells_exist", check=_cells_exist, on_fail="record"))

    @pipe.stage("I4_chunk")
    def chunk(ctx, prev: dict) -> dict:
        with_rows = {r["page"] for r in prev["rows"]}
        skip = {p["page"] for p in prev["pages"] if p["layout"] == "flow" or p["page"] in with_rows}
        return dict(prev, chunks=chunks(prev["book"].slug, prev["pages"], skip))

    return pipe


def _cells_exist(out: dict, _prev: dict) -> list[dict]:
    """抜いた各セルの文字が、その頁の文字の層に実在するか。無いセルを含む行の指摘 {row, page, field, text}。"""
    pages = {p["page"]: p for p in out["pages"]}
    findings = []
    for page in sorted({r["page"] for r in out["rows"]}):
        idx = [i for i, r in enumerate(out["rows"]) if r["page"] == page]
        layer = PageText(pages[page]["text"], pages[page]["lines_text"])
        for f in missing_cells([out["rows"][i] for i in idx], layer):
            findings.append(dict(f, row=idx[f["row"]], page=page))
    return findings


def ingest_book(pipe: Pipeline, book: Book) -> dict:
    """1 冊を流して data/ingest/<slug>/ に書く。止まった冊は書かずに理由を返す。"""
    try:
        result = pipe.run(book)
    except GateBlocked as e:
        return {"slug": book.slug, "status": "blocked", "gate": e.gate, "findings": e.findings[:5]}
    out = result.output
    cells = next(v for v in result.verdicts if v.gate == "cells_exist")
    bad = {f["row"] for f in cells.findings}
    d = OUT / book.slug
    d.mkdir(parents=True, exist_ok=True)
    _write(d / "pages.jsonl", [{k: p[k] for k in ("page", "text", "ts", "layout", "lines_text")} for p in out["pages"]])
    _write(d / "rows.jsonl", [r for i, r in enumerate(out["rows"]) if i not in bad])
    _write(
        d / "dropped.jsonl",
        [dict(r, findings=[f for f in cells.findings if f["row"] == i]) for i, r in enumerate(out["rows"]) if i in bad],
    )
    _write(d / "chunks.jsonl", out["chunks"])
    layouts: dict[str, int] = {}
    for p in out["pages"]:
        if p["layout"]:
            layouts[p["layout"]] = layouts.get(p["layout"], 0) + 1
    return {
        "slug": book.slug,
        "status": "ok",
        "run_id": result.run_id,
        "pages": len(out["pages"]),
        "ts_pages": layouts,
        "rows": len(out["rows"]) - len(bad),
        "dropped_rows": len(bad),
        "chunks": len(out["chunks"]),
    }


def _write(path, records) -> None:
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
