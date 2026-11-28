"""data/pdf/<slug>.pdf の表紙・冒頭と全頁の文字の層を確かめ、結果を data/check/<slug>.json へ書く (PyMuPDF)。
見る物: Distribution Statement A の有無 / 第三者の著作権表示の有無と該当の文 / 文字の層の頁の割合 / 故障探求の表の頁数。
使い方: .venv/bin/python -I scripts/04_check_cover.py [slug ...]   (引数なしなら data/pdf の全部)
PDF は信頼しない物: 取り出すのは文字だけで、PDF の中身を実行しない。
"""

import sys, re, json, pathlib, hashlib, pymupdf as fitz

ROOT = pathlib.Path(__file__).resolve().parent.parent
PDF, OUT = ROOT / "data" / "pdf", ROOT / "data" / "check"
OUT.mkdir(parents=True, exist_ok=True)
from hozen.detect import DIST_A, DIST_ANY, NOT_SUBJECT, THIRD, TS_TITLE, ts_kind  # 正規表現は hozen と共有する

TM_NO = re.compile(r"TM\s?(\d{1,2}-\d{2,4}(?:-\d{1,4}){0,3}(?:-?[A-Z0-9&]{1,6})?)")


def tm_number(texts):
    for t in texts[:3]:
        flat = re.sub(r"\s+", "", t)
        m = re.search(r"TM(\d{1,2}-\d{2,4}(?:[-–]\d{1,4}){0,3}(?:&P)?)", flat.replace("–", "-"))
        if m:
            return "TM " + m.group(1)
    return None


def check(slug):
    p = PDF / f"{slug}.pdf"
    doc = fitz.open(p)
    n = doc.page_count
    texts = [doc[i].get_text("text") for i in range(n)]
    nonempty = sum(1 for t in texts if len(t.strip()) > 40)
    front = "\n".join(texts[:8])
    dist_a = bool(DIST_A.search(front))
    dist_label = bool(re.search(r"DISTRIBUTION\s+STATEMENT\s+A\b", front, re.I))
    dist_any = sorted({m.upper() for m in DIST_ANY.findall(front)})
    third = []
    for i in range(n):
        tx = NOT_SUBJECT.sub("          ", texts[i])
        for m in THIRD.finditer(tx):
            s = max(0, m.start() - 70)
            third.append(dict(page=i + 1, hit=m.group(0), ctx=re.sub(r"\s+", " ", tx[s : m.end() + 90])))
    kinds = {i + 1: ts_kind(t) for i, t in enumerate(texts)}
    ts_table = [p for p, k in kinds.items() if k == "table"]
    ts_flow = [p for p, k in kinds.items() if k == "flow"]
    ts_other = [
        p
        for p, t in enumerate(texts, 1)
        if p > 3 and kinds[p] is None and TS_TITLE.search(t) and not re.search(r"\.{5,}|\. \. \. \.", t[:900])
    ]
    ts_pages = sorted(ts_table + ts_flow + ts_other)
    res = dict(
        slug=slug,
        tm_guess=tm_number(texts),
        pages=n,
        bytes=p.stat().st_size,
        sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
        text_pages=nonempty,
        text_ratio=round(nonempty / n, 3) if n else 0,
        dist_a=dist_a,
        dist_label=dist_label,
        dist_statements=dist_any,
        third_party_front_n=sum(1 for h in third if h["page"] <= 10),
        third_party_n=len(third),
        third_party_hits=third[:6],
        ts_pages_n=len(ts_pages),
        ts_table_n=len(ts_table),
        ts_flow_n=len(ts_flow),
        ts_other_n=len(ts_other),
        ts_pages_head=ts_pages[:12],
        cover=re.sub(r"\s+", " ", texts[0])[:300] if n else "",
    )
    (OUT / f"{slug}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


if __name__ == "__main__":
    slugs = sys.argv[1:] or sorted(p.stem for p in PDF.glob("*.pdf"))
    for s in slugs:
        try:
            r = check(s)
            print(
                s,
                r["pages"],
                "text",
                r["text_ratio"],
                "A" if r["dist_a"] else "-",
                r["dist_statements"],
                "3rd(前付/全)",
                r["third_party_front_n"],
                r["third_party_n"],
                "ts表/流れ図",
                r["ts_table_n"],
                r["ts_flow_n"],
            )
        except Exception as e:
            print(s, "失敗", str(e)[:100])
