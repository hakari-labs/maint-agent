"""data/pdf/<slug>.pdf の表紙・冒頭と全頁の文字の層を確かめ、結果を data/check/<slug>.json へ書く (PyMuPDF)。
見る物: Distribution Statement A の有無 / 第三者の著作権表示の有無と該当の文 / 文字の層の頁の割合 / 故障探求の表の頁数。
使い方: .venv/bin/python -I scripts/04_check_cover.py [slug ...]   (引数なしなら data/pdf の全部)
PDF は信頼しない物: 取り出すのは文字だけで、PDF の中身を実行しない。
"""
import sys, re, json, pathlib, hashlib, pymupdf as fitz
ROOT = pathlib.Path(__file__).resolve().parent.parent
PDF, OUT = ROOT / "data" / "pdf", ROOT / "data" / "check"
OUT.mkdir(parents=True, exist_ok=True)
DIST_A = re.compile(r"DISTRIBUTION\s+STATEMENT\s+A\b|public\s+release\W{0,4}\s*distribution\s+is\s+unlimi", re.I)
NOT_SUBJECT = re.compile(r"not\W{0,4}sub-?\s*ject\W{0,3}to\s+copyright", re.I)  # 政府の「著作権の対象外」の宣言は第三者の表示ではない
DIST_ANY = re.compile(r"DISTRIBUTION\s+STATEMENT\s+([A-F])", re.I)
THIRD = re.compile(r"©|\(c\)\s*(?:19|20)\d{2}|copyright|all\s+rights\s+reserved|reproduced\s+by\s+permission|used\s+with\s+permission|courtesy\s+of", re.I)
# 故障探求の頁: (a) 表の見出し行 (b) 「TABLE x-y ... TROUBLESHOOTING」の表題行。目次の点線の行は除く。
TS_CAP = re.compile(r"^\s*TABLE\s+[\w\-\.]+\s*[\.:\-]?\s*[^\n.]{0,70}?TROUBLE\s*SHOOTING[^\n.]{0,30}$", re.I | re.M)
TS_COLS = re.compile(r"(malfunction|symptom)\W{0,12}(test\s+or\s+inspection|probable\s+cause|corrective)|test\s+or\s+inspection\W{0,12}corrective\s+action|problem\W{0,12}solution|symptom\W{0,20}problem", re.I | re.S)
TS_TITLE = re.compile(r"^\s*(?:Section\s+[IVX]+\.\s*)?(?:[A-Z0-9/\-\s\.\(\)&,]{0,40}T\s?R\s?O\s?U\s?B\s?L\s?E\s?S\s?H\s?O\s?O\s?T\s?I\s?N\s?G[A-Z0-9/\-\s\.\(\)&,]{0,40}|TROUBLESHOOTING[A-Za-z0-9/\-\s\.\(\)&,]{0,40})\s*$", re.M)  # 見出し行だけの頁 (手順形式の故障探求)
YESNO = re.compile(r"^\s*(?:Yes|No|OK|Not OK)\s*$", re.I | re.M)
def ts_kind(t):
    if "......" in t[:600] and "TABLE" not in t[:600].upper(): return None
    cap, cols = bool(TS_CAP.search(t)), bool(TS_COLS.search(t))
    if not (cap or cols): return None
    return "flow" if len(YESNO.findall(t)) >= 4 and not cols else "table"
TM_NO = re.compile(r"TM\s?(\d{1,2}-\d{2,4}(?:-\d{1,4}){0,3}(?:-?[A-Z0-9&]{1,6})?)")
def tm_number(texts):
    for t in texts[:3]:
        flat = re.sub(r"\s+", "", t)
        m = re.search(r"TM(\d{1,2}-\d{2,4}(?:[-–]\d{1,4}){0,3}(?:&P)?)", flat.replace("–", "-"))
        if m: return "TM " + m.group(1)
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
            s = max(0, m.start() - 70); third.append(dict(page=i + 1, hit=m.group(0), ctx=re.sub(r"\s+", " ", tx[s:m.end() + 90])))
    kinds = {i + 1: ts_kind(t) for i, t in enumerate(texts)}
    ts_table = [p for p, k in kinds.items() if k == "table"]; ts_flow = [p for p, k in kinds.items() if k == "flow"]
    ts_other = [p for p, t in enumerate(texts, 1) if p > 3 and kinds[p] is None and TS_TITLE.search(t) and not re.search(r"\.{5,}|\. \. \. \.", t[:900])]
    ts_pages = sorted(ts_table + ts_flow + ts_other)
    res = dict(slug=slug, tm_guess=tm_number(texts), pages=n, bytes=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
               text_pages=nonempty, text_ratio=round(nonempty / n, 3) if n else 0, dist_a=dist_a, dist_label=dist_label, dist_statements=dist_any,
               third_party_front_n=sum(1 for h in third if h["page"] <= 10), third_party_n=len(third), third_party_hits=third[:6],
               ts_pages_n=len(ts_pages), ts_table_n=len(ts_table), ts_flow_n=len(ts_flow), ts_other_n=len(ts_other), ts_pages_head=ts_pages[:12],
               cover=re.sub(r"\s+", " ", texts[0])[:300] if n else "")
    (OUT / f"{slug}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res
if __name__ == "__main__":
    slugs = sys.argv[1:] or sorted(p.stem for p in PDF.glob("*.pdf"))
    for s in slugs:
        try:
            r = check(s); print(s, r["pages"], "text", r["text_ratio"], "A" if r["dist_a"] else "-", r["dist_statements"], "3rd(前付/全)", r["third_party_front_n"], r["third_party_n"], "ts表/流れ図", r["ts_table_n"], r["ts_flow_n"])
        except Exception as e:
            print(s, "失敗", str(e)[:100])
