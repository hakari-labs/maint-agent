"""armypubs.army.mil の TM 一覧頁 (TM_1_8 / TM_9 / TM_10 ほか) を取り、行を data/index/*.jsonl に書く。
使い方: .venv/bin/python -I scripts/00_fetch_index.py
"""

import json, re, time, pathlib, html, urllib.request

OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "index"
OUT.mkdir(parents=True, exist_ok=True)
PAGES = ["TM_1_8", "TM_9", "TM_10", "TM_11_4", "TM_11_5", "TM_11_6_7", "TM_14_750"]
ROW = re.compile(
    r'href="Details\.aspx\?PUB_ID=(\d+)"[^>]*>\s*(TM [^<]+?)\s*</a>\s*</td><td>([^<]*)</td><td>([^<]*)</td><td>([^<]*)</td><td>([^<]*)</td>',
    re.S,
)
for p in PAGES:
    req = urllib.request.Request(
        f"https://armypubs.army.mil/ProductMaps/PubForm/{p}.aspx",
        headers={"User-Agent": "maint-agent-catalog/0.1 (portfolio research)"},
    )
    h = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
    rows = [
        dict(pub_id=m[0], tm=m[1], status=m[2], date=m[3], title=html.unescape(m[4]).strip(), proponent=m[5])
        for m in ROW.findall(h)
    ]
    (OUT / f"{p}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    print(p, len(rows))
    time.sleep(3)
