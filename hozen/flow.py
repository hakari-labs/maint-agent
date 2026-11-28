"""流れ図の取り込み (I3b)。頁の画像と文字を LLM に渡して分岐 {from, answer, to} にし、ノードの文字の実在で照合する。

1 頁 = gateledger の 1 回の実行。ゲート nodes_exist は repair で、落ちた頁だけ指摘を渡して 1 回だけやり直す。
やり直しの後も文字の層に無いノードを含む枝は捨て、捨てた事は記録 (ゲートの指摘) と結果のファイルに残る。
この照合は「LLM が文字を作る」誤りは塞ぐが、「実在する文字どうしの結びの取り違え」は通す (設計書 §4.2)。
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
import pymupdf
from gateledger import Gate, Ledger, Pipeline, Provider

from . import DATA, ROOT
from .llm import image_block
from .tables import PageText

MODEL = "claude-sonnet-5-5"
PRICES = ROOT / "prices" / "bedrock-global-2026-11.toml"  # Bedrock の global の単価
NODE_GAP = 2  # ノードの文字は文字の層でほぼ連続する。間に挟まってよい語は 2 つまで (矢印の札 OK / No など)
ANSWERS = {"Yes", "No", "OK", "Not OK", ""}
OUT = DATA / "flow"

SYSTEM = (
    "You convert one page of a troubleshooting flowchart from a U.S. Army technical manual into JSON. "
    "Use the page image to see the boxes and arrows, and the page's text layer for the exact wording of each box."
)
PROMPT = """Text layer of this page:
<text>
{text}
</text>

Return only one JSON object:
{{"title": "<symptom heading of the chart, verbatim; separate several headings with ; >",
  "branches": [{{"from": "<box text>", "answer": "Yes|No|OK|Not OK|", "to": "<box text>"}}]}}

Rules:
- One branch per arrow, following the arrowheads. "answer" is the label on the arrow, or "" if the arrow has no label.
- Copy each box's full text verbatim from the text layer, joining its lines with single spaces. Do not paraphrase, shorten, or fix typos.
- Include arrows to or from off-page connectors such as "Continued on next page" or "Continued from previous page".
- If the page has no flowchart, return {{"title": "", "branches": []}}."""
REPAIR = """

Your previous answer contained box texts that are not in the text layer:
{items}
Copy those boxes verbatim from the text layer and return the whole JSON object again."""


def parse_reply(text: str) -> dict:
    """応答の中の最初の { から最後の } までを JSON として読む。読めなければ parse_error を返す (ゲートが落とす)。"""
    try:
        data = json.loads(text[text.index("{") : text.rindex("}") + 1])
        branches = [{k: str(b.get(k, "")).strip() for k in ("from", "answer", "to")} for b in data["branches"]]
        return {"title": str(data.get("title", "")).strip(), "branches": branches}
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return {"parse_error": f"{type(e).__name__}: {e}", "raw": text[:500]}


def check_nodes(output: dict, page: dict) -> list[dict]:
    """文字の層に無いノード・決まりの外の答えの指摘。{branch, field, text}。"""
    if "parse_error" in output:
        return [{"branch": None, "field": "json", "text": output["parse_error"]}]
    layer = PageText(page["text"], page["lines_text"])
    out = []
    for i, b in enumerate(output["branches"]):
        for field in ("from", "to"):
            if not layer.has(b[field], NODE_GAP):
                out.append({"branch": i, "field": field, "text": b[field]})
        if b["answer"] not in ANSWERS:
            out.append({"branch": i, "field": "answer", "text": b["answer"]})
    return out


def render_png(slug: str, page: int, dpi: int = 100) -> bytes:
    """頁の画像 (灰色・100 dpi で US レターが 850×1100)。"""
    doc = pymupdf.open(DATA / "pdf" / f"{slug}.pdf")
    return doc[page - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png")


def make_pipeline(provider: Provider, ledger: Ledger) -> Pipeline:
    pipe = Pipeline("ingest_flow", ledger=ledger, prices=PRICES, llm=provider)

    @pipe.stage("I3b_flow", model=MODEL)
    def flow(ctx, page: dict) -> dict:
        prompt = PROMPT.format(text=page["text"])
        if ctx.findings:
            items = [f"- {f['text']}" for g in ctx.findings for f in g["findings"] if f["field"] in ("from", "to")]
            prompt += REPAIR.format(items="\n".join(items) or "- (the JSON could not be parsed)")
        content = [image_block(render_png(page["slug"], page["page"])), {"type": "text", "text": prompt}]
        return parse_reply(ctx.llm.complete([{"role": "user", "content": content}], system=SYSTEM).text)

    pipe.gate("I3b_flow", Gate("nodes_exist", check=check_nodes, on_fail="repair"))
    return pipe


def run_page(pipe: Pipeline, page: dict) -> dict:
    """1 頁を流し、残す枝と捨てた枝を分けた結果を返す。"""
    result = pipe.run(page)
    last = max(result.verdicts, key=lambda v: v.attempt)  # やり直した時は 2 回目の判定が残る
    bad = {f["branch"] for f in last.findings if f["branch"] is not None}
    out = result.output
    branches = out.get("branches", [])
    # 題 (症状の見出し) はやり直しの対象にしない。頁の文字の層にある部分だけを残す (見出しが 2 つの頁は ; でつながる)
    layer = PageText(page["text"], page["lines_text"])
    title = "; ".join(t for t in re.split(r"\s*;\s*|\s+/\s+", out.get("title", "")) if t and layer.has(t, NODE_GAP))
    return {
        "slug": page["slug"],
        "page": page["page"],
        "run_id": result.run_id,
        "title": title,
        "attempts": last.attempt,
        "cost_usd": result.cost,
        "parse_error": out.get("parse_error"),
        "kept": [b for i, b in enumerate(branches) if i not in bad],
        "dropped": [
            dict(b, findings=[f for f in last.findings if f["branch"] == i]) for i, b in enumerate(branches) if i in bad
        ],
        "first_findings": [f for v in result.verdicts if v.attempt == 1 for f in v.findings],
    }


def run_all(pages: list[dict], provider: Provider, *, workers: int = 4, max_calls: int = 200) -> list[dict]:
    """まだ結果の無い頁を流す (やり直しを含めて呼び出しは max_calls まで)。結果は data/flow/<slug>_p<page>.json。"""
    OUT.mkdir(parents=True, exist_ok=True)
    pipe = make_pipeline(provider, Ledger(DATA / "runs"))
    done = {p.stem for p in OUT.glob("*.json")}
    todo = [p for p in pages if f"{p['slug']}_p{p['page']}" not in done]
    used = sum(json.loads(p.read_text())["attempts"] for p in OUT.glob("*.json"))
    if used + 2 * len(todo) > max_calls:  # 1 頁は多くて 2 回
        todo = todo[: max(0, (max_calls - used) // 2)]

    def one(page: dict) -> dict | None:
        try:
            res = run_page(pipe, page)
        except Exception as e:  # 呼び出しの失敗は結果を書かずに残す (次に流した時にやり直す)。記録は ledger にある
            print(f"{page['slug']} p{page['page']}: 失敗 {type(e).__name__}: {str(e)[:200]}", flush=True)
            return None
        (OUT / f"{page['slug']}_p{page['page']}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(
            f"{page['slug']} p{page['page']}: 枝 {len(res['kept'])} 捨て {len(res['dropped'])} 回 {res['attempts']} ${res['cost_usd']:.4f}",
            flush=True,
        )
        return res

    with ThreadPoolExecutor(workers) as ex:
        return [r for r in ex.map(one, todo) if r is not None]


def load_results() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(OUT.glob("*.json"))]


def branch_text(res: dict) -> str:
    """索引に入れる 1 頁の流れ図の文 (1 枝 1 行)。"""
    head = f"Troubleshooting flowchart: {res['title']}" if res["title"] else "Troubleshooting flowchart"
    lines = [
        f"{b['from']} -> [{b['answer']}] -> {b['to']}" if b["answer"] else f"{b['from']} -> {b['to']}"
        for b in res["kept"]
    ]
    return "\n".join([head, *lines])
