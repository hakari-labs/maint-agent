"""取り込み用の抽出: 1 冊を頁ごとに data/extract_final/<slug>.jsonl へ。1 行 = 1 頁。
{slug, page, text, ts_kind (table|flow|null), steps (段付き表の頁なら [故障, 試験, 処置] の行), tables_ruled (PyMuPDF の罫線の表)}
段付きの故障探求の表は 06 の anchored (字下げの階層) で行にし、流れ図の頁は文字だけ残す (枝の結びは取れない)。
使い方: .venv/bin/python -I scripts/08_extract_final.py <slug>
"""
import sys, json, pathlib, importlib.util, pymupdf
ROOT = pathlib.Path(__file__).resolve().parent.parent
def mod(name, fn):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / fn); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
chk, cmp_ = mod("chk", "04_check_cover.py"), mod("cmp_", "06_compare_tables.py")
slug = sys.argv[1]
doc = pymupdf.open(ROOT / "data" / "pdf" / f"{slug}.pdf")
out = ROOT / "data" / "extract_final"; out.mkdir(parents=True, exist_ok=True)
with (out / f"{slug}.jsonl").open("w", encoding="utf-8") as f:
    for p in range(1, doc.page_count + 1):
        page = doc[p - 1]; text = page.get_text("text"); kind = chk.ts_kind(text)
        rec = dict(slug=slug, page=p, text=text, ts_kind=kind, steps=[], tables_ruled=[])
        if kind == "table":
            ws = page.get_text("words"); rows = {}
            for w in ws: rows.setdefault((w[5], w[6]), []).append(w)
            lines = []
            for v in rows.values():
                v.sort(key=lambda w: w[0]); lines.append(dict(y=round(v[0][1], 1), x0=round(v[0][0], 1), t=" ".join(w[4] for w in v)))
            lines.sort(key=lambda r: (r["y"], r["x0"]))
            t = cmp_.anchored(dict(lines=lines))
            rec["steps"] = t[0] if t else []
        try:
            rec["tables_ruled"] = [t.extract() for t in page.find_tables(strategy="lines").tables]
        except Exception:
            pass
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
print(slug, doc.page_count, "頁 ->", out / f"{slug}.jsonl")
