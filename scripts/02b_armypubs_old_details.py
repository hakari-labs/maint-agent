"""armypubs の古い体裁の番号 (TM 5-1185 のような枝なし) と、教本風の題 (PRINCIPLES・FUNDAMENTALS ほか) の冊の Details 頁を見て、PDF の URL があるかを
data/index/armypubs_details_old.jsonl に書く (3 秒おき)。
使い方: .venv/bin/python -I scripts/02b_armypubs_old_details.py
"""

import json, re, time, pathlib, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent / "data" / "index"
rows = [json.loads(l) for f in sorted(ROOT.glob("TM_*.jsonl")) for l in f.read_text().splitlines() if l.strip()]
KW = re.compile(
    r"EXCAVATOR|SHOVEL|LOADER|TRACTOR|GRADER|CRANE|SCRAPER|COMPRESSOR|GENERATOR|TRUCK|DOZER|FORKLIFT|ROLLER|BACKHOE|DITCHER|CONCRETE|MIXER|DRILL|ENGINE|PUMP|WELD|AUTOMOTIVE|DIESEL|HYDRAULIC|PNEUMATIC|MAINTENANCE OF|PREVENTIVE|PRINCIPLES|FUNDAMENTALS|LUBRICAT",
    re.I,
)
sel = [r for r in rows if re.match(r"^TM (5|9|10)-\d{3,4}[A-Z]?$", r["tm"]) and KW.search(r["title"])]
out = ROOT / "armypubs_details_old.jsonl"
done = {json.loads(l)["pub_id"] for l in out.read_text().splitlines() if l.strip()} if out.exists() else set()
LINK = re.compile(r"href='([^']*\.pdf)'[^>]*>\s*PDF")
print("対象", len(sel))
with out.open("a", encoding="utf-8") as f:
    for r in sel:
        if r["pub_id"] in done:
            continue
        try:
            req = urllib.request.Request(
                f"https://armypubs.army.mil/ProductMaps/PubForm/Details.aspx?PUB_ID={r['pub_id']}",
                headers={"User-Agent": "maint-agent-catalog/0.1 (portfolio research)"},
            )
            h = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
            m = LINK.search(h)
            r.update(pdf_rel=m.group(1) if m else None, gated="login.aesip.army.mil" in h)
        except Exception as e:
            r.update(pdf_rel=None, gated=False, error=str(e)[:80])
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        time.sleep(3)
