"""週 2 の取り込みの数字を、取り込みの結果と gateledger の記録から数えて eval/week2_ingest_numbers.json へ書く。
数える物: 冊・頁・塊・表の行と捨てた割合・流れ図の分岐と捨てた割合・流れ図 1 頁あたりのトークンと金額 (Bedrock global の単価)。
使い方: .venv/bin/python -I scripts/09_ingest_numbers.py
"""

import json, re, statistics
from gateledger import Ledger
from gateledger.records import CallRecord
from hozen import DATA, ROOT
from hozen.corpus import books
from hozen.flow import load_results
from hozen.ingest import OUT, read_jsonl

bs = books()
pages = {b.slug: read_jsonl(OUT / b.slug / "pages.jsonl") for b in bs}
rows = {b.slug: read_jsonl(OUT / b.slug / "rows.jsonl") for b in bs}
dropped = sum(len(read_jsonl(OUT / b.slug / "dropped.jsonl")) for b in bs)
chunks = sum(len(read_jsonl(OUT / b.slug / "chunks.jsonl")) for b in bs)
layouts = {}
for ps in pages.values():
    for p in ps:
        if p["layout"]:
            layouts[p["layout"]] = layouts.get(p["layout"], 0) + 1
# 段付きの表: Step の印の数と、Step で始まる試験と処置のそろった行の数 (週 1 の 94/94 と同じ突き合わせ)
steps = got = 0
for b in bs:
    for p in pages[b.slug]:
        if p["layout"] == "stepped":
            steps += len(re.findall(r"(?m)^\s*Step\s*[,.'’]?\s*\d+", p["text"]))
            got += sum(
                1
                for r in rows[b.slug]
                if r["page"] == p["page"] and r["test"].lower().startswith("step") and r["action"]
            )

flows = load_results()
ledger = Ledger(DATA / "runs")
calls = [r for f in flows for r in ledger.read(f["run_id"]) if isinstance(r, CallRecord)]
per_page = {}
for c in calls:
    per_page.setdefault(c.run_id, []).append(c)
cost = [sum(c.cost_usd for c in cs) for cs in per_page.values()]
inp = [sum(c.usage.input for c in cs) for cs in per_page.values()]
out = [sum(c.usage.output for c in cs) for cs in per_page.values()]
all_flow_calls = [
    r for rid in ledger.runs() for r in ledger.read(rid) if isinstance(r, CallRecord) and r.stage == "I3b_flow"
]
kept = sum(len(f["kept"]) for f in flows)
drop_b = sum(len(f["dropped"]) for f in flows)
res = {
    "books": len(bs),
    "pages": sum(len(v) for v in pages.values()),
    "text_chunks": chunks,
    "ts_pages_by_layout": layouts,
    "table_rows_kept": sum(len(v) for v in rows.values()),
    "table_rows_dropped": dropped,
    "stepped_step_markers": steps,
    "stepped_rows_with_step_and_action": got,
    "flow_pages": len(flows),
    "flow_pages_repaired": sum(f["attempts"] == 2 for f in flows),
    "flow_pages_without_branches": sum(not f["kept"] for f in flows),
    "flow_branches_kept": kept,
    "flow_branches_dropped": drop_b,
    "flow_calls_final": len(calls),
    "flow_calls_all_incl_trials": len(all_flow_calls),
    "flow_models_served": sorted({c.model_served for c in calls}),
    "flow_per_page": {
        "input_tokens_median": statistics.median(inp),
        "output_tokens_median": statistics.median(out),
        "usd_median": round(statistics.median(cost), 5),
        "usd_mean": round(statistics.mean(cost), 5),
        "usd_max": round(max(cost), 5),
        "usd_total": round(sum(cost), 4),
    },
    "flow_usd_all_incl_trials": round(sum(c.cost_usd for c in all_flow_calls), 4),
    "flow_latency_s_median": round(statistics.median(c.latency_ms for c in calls) / 1000, 1),
}
(ROOT / "eval" / "week2_ingest_numbers.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
print(json.dumps(res, ensure_ascii=False, indent=1))
