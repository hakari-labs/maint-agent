"""1 冊を頁ごとに抽出して data/extract/<slug>.jsonl に書く (頁番号つき)。
1 行 = 1 頁: {slug, page, text, words(行ごと: y・x0・文), ts_kind, tables: {pymupdf_lines, pymupdf_text, plumber_lines, plumber_text}}
方法の比較 (§4.1 の注: 表の列が崩れる) の下ごしらえ。PDF は信頼しない物として、文字と線だけを読む。
使い方: .venv/bin/python -I scripts/05_extract.py <slug> [頁の範囲 例 40-60]
"""

import sys, json, pathlib, importlib.util, pymupdf, pdfplumber

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chk", ROOT / "scripts" / "04_check_cover.py")
chk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chk)
slug = sys.argv[1]
pdf = ROOT / "data" / "pdf" / f"{slug}.pdf"
doc = pymupdf.open(pdf)
lo, hi = 1, doc.page_count
if len(sys.argv) > 2:
    a, b = sys.argv[2].split("-")
    lo, hi = int(a), int(b)


def lines_of(page):
    ws = page.get_text("words")  # x0,y0,x1,y1,word,block,line,wordno
    rows = {}
    for w in ws:
        rows.setdefault((w[5], w[6]), []).append(w)
    out = []
    for k, v in rows.items():
        v.sort(key=lambda w: w[0])
        out.append(dict(y=round(v[0][1], 1), x0=round(v[0][0], 1), x1=round(v[-1][2], 1), t=" ".join(w[4] for w in v)))
    out.sort(key=lambda r: (r["y"], r["x0"]))
    return out


def mu_tables(page, strategy):
    try:
        tf = page.find_tables(strategy=strategy)
        return [t.extract() for t in tf.tables]
    except Exception as e:
        return [["ERR", str(e)[:60]]]


out = ROOT / "data" / "extract" / f"{slug}.jsonl"
out.parent.mkdir(parents=True, exist_ok=True)
with pdfplumber.open(pdf) as pl, out.open("w", encoding="utf-8") as f:
    for p in range(lo, hi + 1):
        page = doc[p - 1]
        text = page.get_text("text")
        rec = dict(slug=slug, page=p, text=text, lines=lines_of(page), ts_kind=chk.ts_kind(text), tables={})
        rec["tables"]["pymupdf_lines"] = mu_tables(page, "lines")
        rec["tables"]["pymupdf_text"] = mu_tables(page, "text")
        pp = pl.pages[p - 1]
        try:
            rec["tables"]["plumber_lines"] = pp.extract_tables()
            rec["tables"]["plumber_text"] = pp.extract_tables(
                {"vertical_strategy": "text", "horizontal_strategy": "text"}
            )
        except Exception as e:
            rec["tables"]["plumber_lines"] = rec["tables"]["plumber_text"] = [["ERR", str(e)[:60]]]
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
print(slug, "pages", lo, hi, "->", out)
