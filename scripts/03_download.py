"""候補の PDF を data/pdf/<slug>.pdf へ取る。1 冊ごとに間を空け (既定 6 秒)、合計 1GB まで。SHA-256 を行ごとに data/pdf/_sha256.jsonl へ書く。
使い方 (取り込む 18 冊だけ・約 91 MB): .venv/bin/python -I scripts/03_download.py manuals/catalog.csv
使い方 (候補を探す段):               .venv/bin/python -I scripts/03_download.py manuals/seeds_govinfo.jsonl
catalog.csv を渡すと、usable が yes・fallback・wide の冊だけを取り、SHA-256 が一覧と違う冊を知らせる。
seeds の jsonl の 1 行 = {"slug","tm","title","url","source"} 。取れた冊は飛ばす (再開可)。
"""

import csv, json, sys, time, hashlib, pathlib, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
PDF = ROOT / "data" / "pdf"
PDF.mkdir(parents=True, exist_ok=True)
LOG = PDF / "_sha256.jsonl"
CAP = 1_000_000_000
ALLOWED = ("https://www.govinfo.gov/", "https://api.govinfo.gov/", "https://armypubs.army.mil/")
have = {}
if LOG.exists():
    for l in LOG.read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            have[d["slug"]] = d
total = sum(p.stat().st_size for p in PDF.glob("*.pdf"))
src = pathlib.Path(sys.argv[1])
if src.suffix == ".csv":
    with src.open(encoding="utf-8") as f:
        seeds = [r for r in csv.DictReader(f) if r["usable"] in ("yes", "fallback", "wide")]
else:
    seeds = [json.loads(l) for l in src.read_text().splitlines() if l.strip()]
for s in seeds:
    if s["slug"] in have and (PDF / f"{s['slug']}.pdf").exists():
        continue
    if not s["url"].startswith(ALLOWED):
        print("許可外の URL を飛ばす", s["url"])
        continue
    if total > CAP:
        print("1GB に達した。止める")
        break
    dest = PDF / f"{s['slug']}.pdf"
    try:
        req = urllib.request.Request(s["url"], headers={"User-Agent": "maint-agent-catalog/0.1 (portfolio research)"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read(150_000_000)
        if not data.startswith(b"%PDF"):
            print("PDF でない", s["slug"], data[:30])
            status = "not_pdf"
        else:
            dest.write_bytes(data)
            total += len(data)
            status = "ok"
            rec = dict(slug=s["slug"], sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), url=s["url"])
            with LOG.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            if s.get("sha256") and s["sha256"] != rec["sha256"]:
                status = "ok (SHA-256 が一覧と違う。公開元で差し替わった可能性がある)"
        print(s["slug"], status, len(data))
    except Exception as e:
        print("失敗", s["slug"], str(e)[:100])
    time.sleep(6)
print("合計 MB", total // 1_000_000)
