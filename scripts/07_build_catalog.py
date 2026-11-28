"""manuals/catalog.csv を作る。入力: manuals/seeds_*.jsonl (取れた冊の元) / data/pdf/_sha256.jsonl / data/check/*.json (04 の結果) /
data/index/armypubs_details*.jsonl (armypubs の取得可否・取れなかった冊も行にする)。
判定 (迷う冊は使わない側): 文字の層 <50% → 外す / 第三者の表示が 1 つでもあれば外す (全頁を走査) / A 以外の配布制限の表示が混じれば外す /
Distribution Statement A の表示が無ければ外す / 対象の機械 (建機・トラック・発電機・コンプレッサー・エンジンなど) でなければ「題材外」。
題材外でも他の条件を満たす冊は usable=wide (武器の冊を除く)。取り込みに使うのは yes・fallback・wide の 18 冊。
使い方: .venv/bin/python -I scripts/07_build_catalog.py
"""

import csv, json, re, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
IDX = ROOT / "data" / "index"
sha = {}
p = ROOT / "data" / "pdf" / "_sha256.jsonl"
if p.exists():
    for l in p.read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            sha[d["slug"]] = d
seeds = []
for f in sorted((ROOT / "manuals").glob("seeds_*.jsonl")):
    seeds += [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
IN_SCOPE = re.compile(
    r"\b(excavator|loader|tractor|grader|crane|scraper|compressor|generators?|truck|dozer|forklift|roller|backhoe|engines?|welding|pump|trailer|carrier|vehicles?)\b",
    re.I,
)
# 対象の機械か (建機・トラック・発電機・コンプレッサー・エンジン = in / 題材外 = out) の判断。表題だけでは決まらない冊を人が見て決めた物。
SCOPE = {
    "gov_lps36903": "in",
    "gov_lps36952": "in",
    "gov_lps37163": "in",
    "gov_lps37164": "in",
    "gov_lps45318": "in",
    "gov_lps36948": "in",
    "gov_lps37140": "in",
    "gov_lps45188": "in",
    "army_tm5_685": "in",
    "gov_lps37165": "out",
    "gov_lps37173": "out",
    "gov_lps37181": "out",
    "gov_lps37193": "out",
    "gov_lps36916": "out",
    "gov_lps36937": "out",
    "gov_lps45213": "out",
}
SCOPE_NOTE = {
    "gov_lps37165": "軽量整備用の覆い (テント状の施設)",
    "gov_lps37173": "消火器の回収・再充填機",
    "gov_lps37181": "油の分析用の移動実験室",
    "gov_lps37193": "上陸用舟艇",
    "gov_lps36916": "自走榴弾砲の車体",
    "gov_lps36937": "通信の有線装置",
    "gov_lps45213": "トレーラーの覆い",
}
# 題材外でも条件を満たす冊は usable=wide で使う (12 冊に広げた・設計書 v1.2 §4.1)。武器・戦闘に関わる冊は入れない (§5.1 の補足・2026-11-27 裁定)。
WEAPON = {"gov_lps36916"}
COLS = [
    "slug",
    "tm",
    "title",
    "source",
    "kind",
    "url",
    "sha256",
    "bytes",
    "pages",
    "distribution_statement_a",
    "third_party_notice",
    "text_layer_ratio",
    "troubleshooting_pages",
    "ts_table_pages",
    "ts_flow_pages",
    "usable",
    "reason",
]
rows, have_slugs = [], set()
for s in seeds:
    c = ROOT / "data" / "check" / f"{s['slug']}.json"
    r = dict.fromkeys(COLS, "")
    r.update(
        slug=s["slug"],
        tm=s.get("tm") or "",
        title=s["title"],
        source=s["source"],
        url=s["url"],
        kind=s.get("kind") or "整備マニュアル (TM)",
    )
    if re.match(r"army_tm5_6\d\d$", s["slug"]) and s["slug"] != "army_tm5_685":
        r["kind"] = "施設・設備の整備 (TM)"
    have_slugs.add(s["slug"])
    if s["slug"] not in sha or not c.exists():
        r.update(usable="no", reason="取得できなかった")
        rows.append(r)
        continue
    d = json.loads(c.read_text())
    r.update(
        tm=r["tm"] or d.get("tm_guess") or "",
        sha256=sha[s["slug"]]["sha256"],
        bytes=d["bytes"],
        pages=d["pages"],
        text_layer_ratio=d["text_ratio"],
        troubleshooting_pages=d["ts_pages_n"],
        ts_table_pages=d["ts_table_n"],
        ts_flow_pages=d["ts_flow_n"],
    )
    dist = "label" if d["dist_label"] else ("sentence" if d["dist_a"] else "none")
    r["distribution_statement_a"] = {"label": "あり (名札つき)", "sentence": "あり (文のみ)", "none": "なし"}[dist]
    third = d["third_party_n"]
    r["third_party_notice"] = (
        "なし"
        if not third
        else f"あり ({third} 件・頁{d['third_party_hits'][0]['page']}「{d['third_party_hits'][0]['hit']}」)"
    )
    other = [x for x in d["dist_statements"] if x != "A"]
    why = []
    if d["text_ratio"] < 0.5:
        why.append("文字の層が足りない (OCR はしない)")
    if third:
        why.append("第三者の著作権表示あり: " + d["third_party_hits"][0]["ctx"][:90])
    if other:
        why.append("A 以外の配布制限の表示が混在: " + ",".join(other))
    if dist == "none":
        why.append("Distribution Statement A の表示なし")
    scope = SCOPE.get(s["slug"])
    if scope is None and r["kind"].startswith("教本"):
        scope = (
            "in"
            if re.search(r"vehicle|power generation|equipment|maintenance operations|motor transport", s["title"], re.I)
            else "out"
        )
    if scope is None:
        scope = "out" if r["kind"].startswith("施設") else ("in" if IN_SCOPE.search(s["title"]) else "out")
    out_only = scope == "out" and not why
    if scope == "out":
        why.append(
            "題材外 (建機・トラック・発電機・コンプレッサー・エンジンの冊でない"
            + ("・" + SCOPE_NOTE[s["slug"]] if s["slug"] in SCOPE_NOTE else "")
            + ")"
        )
    if out_only and s["slug"] not in WEAPON and r["kind"].startswith(("整備", "施設")):
        r.update(usable="wide", reason=" / ".join(why) + "。範囲を広げて使う (設計書 v1.2 §4.1)")
    elif why:
        r.update(usable="no", reason=" / ".join(why))
    else:
        note = "" if d["ts_pages_n"] else "故障探求の表なし (手順・警告文の用)"
        if dist == "sentence":
            note = ("Dist. A は文のみ (名札なし)。" + note).strip()
        r.update(usable="fallback" if r["kind"].startswith("教本") else "yes", reason=note)
    rows.append(r)
gi = {}
for f in IDX.glob("govinfo_*.jsonl"):
    for l in f.read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            gi[d["packageId"]] = d
for pkg, d in sorted(gi.items()):
    slug = "gov_" + pkg.split("-")[-1].lower()
    if slug in have_slugs or not re.search(r"LPS(36|37|45)\d{3}$", pkg):
        continue
    if not re.search(r"manual|parts|maintenance|nsn", d["title"], re.I):
        continue
    r = dict.fromkeys(COLS, "")
    r.update(
        slug=slug,
        title=d["title"],
        source="govinfo",
        kind="整備マニュアル (TM)",
        url=f"https://www.govinfo.gov/content/pkg/{pkg}/pdf/{pkg}.pdf",
        usable="no",
    )
    r["reason"] = (
        "未取得: 部品表 (故障探求の表なし)"
        if re.search(r"repair parts and special tools list", d["title"], re.I)
        and not re.search(r"manual", d["title"][:60], re.I)
        else "未取得: 題材外 (航空機・通信機・車体・小物の冊)"
    )
    rows.append(r)
# armypubs で取れなかった冊 (一覧から選んだ分の Details の結果)
for f in ("armypubs_details.jsonl", "armypubs_details_old.jsonl"):
    fp = IDX / f
    if not fp.exists():
        continue
    for l in fp.read_text().splitlines():
        if not l.strip():
            continue
        d = json.loads(l)
        slug = "army_" + d["tm"].lower().replace("tm ", "tm").replace("-", "_")
        if slug in have_slugs:
            continue
        r = dict.fromkeys(COLS, "")
        r.update(
            slug=slug,
            tm=d["tm"],
            title=d["title"],
            source="armypubs",
            url=f"https://armypubs.army.mil/ProductMaps/PubForm/Details.aspx?PUB_ID={d['pub_id']}",
            usable="no",
        )
        r["reason"] = (
            "取得不可: 公式の頁は AESIP のログイン先を指す (CAC 等が必要)"
            if d.get("gated")
            else ("取得不可: PDF の配布なし (頁に PDF の URL がない)" if not d.get("pdf_rel") else "未取得")
        )
        rows.append(r)
with (ROOT / "manuals" / "catalog.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, COLS)
    w.writeheader()
    w.writerows(rows)
print(
    "行",
    len(rows),
    "取得済",
    sum(1 for r in rows if r["sha256"]),
    "使える",
    sum(1 for r in rows if r["usable"] == "yes"),
    "広げた",
    sum(1 for r in rows if r["usable"] == "wide"),
)
