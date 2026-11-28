"""govinfo 公式 API (api.govinfo.gov /search) で GOVPUB の陸軍 (GOVPUB-D101-*) の冊を探し、
data/index/govinfo_<名前>.jsonl に書く。DEMO_KEY は 1 時間 10 回までなので、1 回で多く取る (pageSize を大きく)。
使い方: .venv/bin/python -I scripts/01_govinfo_search.py <名前> '<検索語>' [pageSize]
"""

import json, sys, pathlib, urllib.request

name, q = sys.argv[1], sys.argv[2]
size = sys.argv[3] if len(sys.argv) > 3 else "1000"
out = pathlib.Path(__file__).resolve().parent.parent / "data" / "index" / f"govinfo_{name}.jsonl"
body = json.dumps(
    {
        "query": f"collection:(GOVPUB) AND {q}",
        "pageSize": size,
        "offsetMark": "*",
        "sorts": [{"field": "relevancy", "sortOrder": "DESC"}],
    }
).encode()
req = urllib.request.Request(
    "https://api.govinfo.gov/search?api_key=DEMO_KEY",
    data=body,
    headers={"Content-Type": "application/json", "User-Agent": "maint-agent-catalog/0.1"},
)
r = urllib.request.urlopen(req, timeout=120)
print("remaining", r.headers.get("x-ratelimit-remaining"), "of", r.headers.get("x-ratelimit-limit"))
d = json.load(r)
rows = [x for x in d["results"] if x["packageId"].startswith("GOVPUB-D101")]
print("count", d["count"], "got", len(d["results"]), "army", len(rows))
out.write_text(
    "\n".join(json.dumps({k: x[k] for k in ("title", "packageId", "dateIssued")}, ensure_ascii=False) for x in rows),
    encoding="utf-8",
)
