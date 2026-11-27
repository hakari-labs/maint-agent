"""3 冊の故障探求の表 (段付きの手順形式) で、表の抽出の方法を比べる。
方法: plain (PyMuPDF の文字をそのまま) / mu_lines / mu_text (PyMuPDF find_tables) / pl_lines / pl_text (pdfplumber extract_tables) /
      anchored (PyMuPDF の語の座標 + 頁の見出し行 MALFUNCTION・TEST OR INSPECTION・CORRECTIVE ACTION の字下げで列を決める自作)
正解: eval/gold_stepped.json (目で数えた 4 頁・41 件)。件 = (試験の文, 処置の文) の組。
採点: 試験の文が列 c_t・処置の文が別の列 c_a (c_a > c_t) の同じ表の中に、順序どおり (処置の行 >= 試験の行) で入っていれば「取れた」。
      試験や処置の文が、次の手順の印 (Step N / 番号) を含む塊に混ざっていれば「混ざった」。
使い方: .venv/bin/python -I scripts/06_compare_tables.py
"""
import json, re, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parent.parent
norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
HDR = {"m": re.compile(r"^MALFUNCTION\b", re.I), "t": re.compile(r"^TEST\s+OR\s+INSPECTION", re.I), "a": re.compile(r"^CORRECTIVE\s+ACTION", re.I)}
def load(slug):
    return {json.loads(l)["page"]: json.loads(l) for l in (ROOT / "data" / "extract" / f"{slug}.jsonl").read_text().splitlines() if l.strip()}
def anchored(rec):
    """字下げの階層で 故障 / 試験 (Step N.) / 処置 に割る。同じ高さの行は左から結合 (番号 "3." と見出しが別の行になる冊がある)。
    処置 = 直前の Step の字下げより 20pt 以上深い行。同じ塊の折り返しは縦の間隔 (15pt 未満) で判断する。"""
    L = rec["lines"]
    hdr = next((l for l in L if HDR["a"].match(l["t"])), None)
    if not hdr: return []
    body = [l for l in L if l["y"] > hdr["y"] + 4 and l["y"] < 740 and not re.match(r"^(\d+-\d+(\s|$)|Change\b|TM\b|TO\b|NAVFAC)", l["t"])]
    merged = []
    for l in sorted(body, key=lambda l: (l["y"], l["x0"])):
        if merged and abs(l["y"] - merged[-1]["y"]) < 3.5:
            m = merged[-1]; m["t"] += " " + l["t"] if l["x0"] > m["x0"] else ""; 
            if l["x0"] < m["x0"]: m["t"] = l["t"] + " " + m["t"]; m["x0"] = l["x0"]
        else: merged.append(dict(l))
    units, sx, last_y = [], None, None
    for l in merged:
        t, x = l["t"].strip(), l["x0"]
        gap = (l["y"] - last_y) if last_y is not None else 99
        if re.match(r"^Step\s+\d+", t): kind, sx = "test", x
        elif sx is not None and x >= sx + 20: kind = "act"
        elif sx is not None and x >= sx - 10 and units and units[-1]["k"] == "test" and gap < 15: kind = "testcont"
        else: kind = "mal"
        if kind == "testcont": units[-1]["t"] += " " + t
        elif kind == "act" and units and units[-1]["k"] == "act" and gap < 15: units[-1]["t"] += " " + t
        elif kind == "mal" and units and units[-1]["k"] == "mal" and gap < 15: units[-1]["t"] += " " + t
        else: units.append(dict(k=kind, t=t))
        last_y = l["y"]
    out, m, tt, pending = [], "", "", False
    for u in units:
        if u["k"] == "mal": m, tt, pending = u["t"], "", False
        elif u["k"] == "test": tt, pending = u["t"], True; out.append([m, tt, ""])
        else:
            if out and out[-1][2] == "": out[-1][2] = u["t"]
            else: out.append(["", "", u["t"]])
    return [out]
def tables_of(rec, method):
    if method == "anchored": return anchored(rec)
    return [[[("" if c is None else str(c)) for c in row] for row in t] for t in rec["tables"][method] if t and t[0] != "ERR"]
def score(rec, gold, method):
    tabs = tables_of(rec, method)
    got = mixed = 0
    for g_test, g_act in gold:
        kt, ka = norm(g_test), norm(g_act)
        ok = False
        for t in tabs:
            tpos = [(r, c) for r, row in enumerate(t) for c, cell in enumerate(row) if kt in norm(cell)]
            for (rt, ct) in tpos:
                apos = [(r, c) for r, row in enumerate(t) for c, cell in enumerate(row) if r >= rt and ka in norm(cell)]
                # 処置の行までの間に、同じ列で次の手順 (Step N) の試験が始まっていないこと (別の手順の処置を拾わない)
                def between_clean(ra):
                    return not any(len(t[r]) > ct and norm(t[r][ct]).startswith("step ") for r in range(rt + 1, ra + 1))
                if any(c > ct and between_clean(r) for r, c in apos): ok = True
                # 混ざり: 試験の文のセルに次の手順の印、または処置の文のセルに試験の文が入る
                cell_t = norm(t[rt][ct])
                if cell_t.count("step ") >= 2: mixed += 1
            if ok: break
        got += ok
    return got, mixed
def main():
    gold = json.load(open(ROOT / "eval" / "gold_stepped.json"))["pages"]
    methods = ["pymupdf_lines", "pymupdf_text", "plumber_lines", "plumber_text", "anchored"]
    cache, res = {}, {m: {} for m in methods}
    for key, g in gold.items():
        slug, p = key.split(":"); cache.setdefault(slug, load(slug)); rec = cache[slug][int(p)]
        for m in methods:
            res[m][key] = score(rec, g, m) + (len(g),)
    out = {}
    for m in methods:
        tot_g = sum(v[2] for v in res[m].values()); tot = sum(v[0] for v in res[m].values()); mx = sum(v[1] for v in res[m].values())
        out[m] = dict(recovered=tot, gold=tot_g, rate=round(tot / tot_g, 3), mixed_cells=mx, per_page={k: f"{v[0]}/{v[2]}" for k, v in res[m].items()})
    (ROOT / "eval" / "result_stepped.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for m, v in out.items(): print(m, f"{v['recovered']}/{v['gold']}", v["rate"], "混ざり", v["mixed_cells"], v["per_page"])

def generalization():
    """正解を作らなかった頁も含め、故障探求の表の全頁で、Step の印の数と anchored が取った (試験 + 処置あり) の行数を比べる。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("chk", ROOT / "scripts" / "04_check_cover.py"); chk = importlib.util.module_from_spec(spec); spec.loader.exec_module(chk)
    res = {}
    for slug in ("gov_lps36903", "gov_lps36952"):
        recs = load(slug); steps = got = pages = 0
        for p, rec in recs.items():
            if rec["ts_kind"] != "table": continue
            pages += 1
            n = len(re.findall(r"(?m)^Step\s+\d+", rec["text"])); tabs = anchored(rec)
            rows = [r for t in tabs for r in t if r[1].lower().startswith("step") and r[2].strip()]
            steps += n; got += len(rows)
        res[slug] = dict(ts_table_pages=pages, step_markers=steps, rows_with_test_and_action=got)
    (ROOT / "eval" / "result_generalization.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(res)


def header_cols(rec):
    """見出し行 (Symptom / Problem / Solution) の x で 3 列に割り、原因 (Problem) 列の行頭で行を切る自作の方法。
    処置 (Solution) の折り返しの行は、直前の原因の行に付ける。Symptom は空なら直前の値を引き継ぐ。"""
    L = rec["lines"]
    h = {k: next((l for l in L if l["t"].strip().lower() == k), None) for k in ("symptom", "problem", "solution")}
    if not all(h.values()): return []
    x1, x2 = h["problem"]["x0"] - 6, h["solution"]["x0"] - 6
    y0 = h["solution"]["y"] + 8
    rows, sym, last_p = [], "", None
    for l in sorted((l for l in L if l["y"] > y0 and l["y"] < 700 and not l["t"].startswith(("Continued", "TX,"))), key=lambda l: (l["y"], l["x0"])):
        col = 0 if l["x0"] < x1 else (1 if l["x0"] < x2 else 2)
        if col == 0: sym = l["t"]; continue
        if col == 1:
            if rows and last_p is not None and l["y"] - last_p < 18: rows[-1][1] += " " + l["t"]   # 原因の文の折り返し (行間 12pt 前後)
            else: rows.append([sym, l["t"], ""])
            last_p = l["y"]
        elif rows: rows[-1][2] = (rows[-1][2] + " " + l["t"]).strip()
    return [rows]

def score_rowwise(rec, gold, method):
    tabs = header_cols(rec) if method == "header_cols" else tables_of(rec, method)
    used, got = set(), 0
    for g_test, g_act in gold:
        kt, ka = norm(g_test), norm(g_act); hit = False
        for ti, t in enumerate(tabs):
            for ri, row in enumerate(t):
                if (ti, ri) in used: continue
                cells = [norm(c) for c in row]
                ct = [i for i, c in enumerate(cells) if c.startswith(kt) or c == kt]
                ca = [i for i, c in enumerate(cells) if ka in c]
                if any(a > b for b in ct for a in ca): used.add((ti, ri)); hit = True; break
            if hit: break
        got += hit
    return got

def symptom_table():
    gold = json.load(open(ROOT / "eval" / "gold_symptom_table.json"))["pages"]
    out = {}
    for key, g in gold.items():
        slug, p = key.split(":"); rec = load(slug)[int(p)]
        for m in ["pymupdf_lines", "pymupdf_text", "plumber_lines", "plumber_text", "header_cols"]:
            tabs = header_cols(rec) if m == "header_cols" else tables_of(rec, m)
            out[m] = dict(recovered=score_rowwise(rec, g, m), gold=len(g), tables=[(len(t), max((len(r) for r in t), default=0)) for t in tabs])
    (ROOT / "eval" / "result_symptom_table.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for m, v in out.items(): print("symptom_table", m, f"{v['recovered']}/{v['gold']}", v["tables"])

if __name__ == "__main__":
    main(); generalization(); symptom_table()
