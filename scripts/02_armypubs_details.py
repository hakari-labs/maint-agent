"""armypubs の一覧 (data/index/TM_*.jsonl) から建機・トラック・発電機・コンプレッサー・エンジン・フォークリフトの整備の冊を選び、
Details 頁を 1 件ずつ (3 秒おき) 見て、公式 PDF の URL があるかを data/index/armypubs_details.jsonl に書く。途中から再開できる。
使い方: .venv/bin/python -I scripts/02_armypubs_details.py
"""

import json, re, time, pathlib, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "index"
rows = [json.loads(l) for f in sorted(ROOT.glob("TM_*.jsonl")) for l in f.read_text().splitlines() if l.strip()]
SERIES = re.compile(r"^TM (5-(38\d\d|4310|6115|24[12]0|2815|4320|3895)|9-(6115|2320|2330|2815)|10-3930)-")
sel = [
    r
    for r in rows
    if SERIES.match(r["tm"])
    and not re.search(r"P$|-P\b|PARTS LIST|REPAIR PARTS", r["tm"] + " " + r["title"][:120].upper())
]
done = {}
out = ROOT / "armypubs_details.jsonl"
if out.exists():
    for l in out.read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            done[d["pub_id"]] = d
print("対象", len(sel), "済", len(done))
LINK = re.compile(r"href='([^']*\.pdf)'[^>]*>\s*PDF")
with out.open("a", encoding="utf-8") as f:
    for r in sel:
        if r["pub_id"] in done:
            continue
        url = f"https://armypubs.army.mil/ProductMaps/PubForm/Details.aspx?PUB_ID={r['pub_id']}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "maint-agent-catalog/0.1 (portfolio research)"})
            h = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
            m = LINK.search(h)
            pdf = (
                ("https://armypubs.army.mil/ProductMaps/PubForm/" + m.group(1)).replace("PubForm/../../", "")
                if m
                else None
            )
            if pdf and "PubForm/" in pdf:
                pass
            gated = "login.aesip.army.mil" in h
        except Exception as e:
            pdf, gated = None, False
            r["error"] = str(e)[:100]
        r.update(pdf_rel=m.group(1) if m else None, gated=gated)
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        time.sleep(3)
