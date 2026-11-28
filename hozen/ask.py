"""質問の処理 (設計書 §4.4): Q1 正規化 → Q2 検索 → [G1] → Q3 調査 → Q4 回答 → [G2・G3・G4] → 仕上げ。

形は 2 つ (§4.8 の比べのため): `agent` は Q3 の調査つき、`rag` は Q3 を通らない 1 回きりの RAG。ほかは同じ。
呼び出しは全部 gateledger の Pipeline を通り、記録は data/runs/。金額は Bedrock の単価で計算した値 (実際は claude -p で 0 円)。

- G1 根拠は足りるか (機械的・record): 足りなければ Q3・Q4 は LLM を呼ばずに「根拠なし」を返す。失敗ではなく流れの分岐。
- G2 引用の照合 (機械的・repair): 1 回だけ直させ、残った不一致は仕上げで落とす。
- G3 主張は引用に支えられているか (採点役・record): 原因の候補 1 つ (cause・why・next_check と、その引用) を 1 主張とし、
  主張ごとに採点役 (gateledger の Judge・基準は rubrics/supported.md) が判定する。枠は回答の原因の上限と同じ 6 つで、
  空きの枠は採点しない。採点役は人のラベルで校正するまで止める権限が無いので、今は記録だけ
  (repair にすると未校正の判定で回答が変わるため。校正が済んだら設計書 §4.4 の「1 回直させ、残れば落とす」へ)。
- G4 警告文の引き継ぎ (機械的・record): 落ちた警告文は仕上げで元の文のまま足す。
"""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Callable
from typing import Any, Literal

from gateledger import Gate, Judge, Ledger, Pipeline, Provider, StageContext
from gateledger.records import OnFail

from . import DATA, ROOT
from .corpus import books
from .gates import (
    Chunk,
    add_warnings,
    drop_unquoted,
    grounds_findings,
    missing_warnings,
    norm,
    quote_findings,
)
from .llm import ClaudeCLIProvider, recorded_embedding
from .research import Tools, investigate
from .search import POOL, Index

Form = Literal["agent", "rag"]

Q1_MODEL = "claude-haiku-5-5"  # 設計書 §5.1: 正規化は Haiku、調査と回答は Opus
ANSWER_MODEL = "claude-opus-5-5"
EMBEDDER = "amazon.titan-embed-text-v2:0"  # 週 2 の開発用 43 問で一番良かった検索 (Titan v2・dense・問いを直さない)
TOP_K = 8
PRICES = ROOT / "prices" / "bedrock-global-2026-11.toml"
JUDGE_MODEL = "claude-sonnet-5-5"  # 設計書 §5.1: 採点役は Sonnet
RUBRIC = ROOT / "rubrics" / "supported.md"
MAX_CAUSES = 6  # ANSWER_PROMPT の「6 つまで」と同じ。G3 の枠の数
JUDGE_WAIVER = "採点役を渡していない (make_pipeline(judge=...) で繋ぐ。hozen ask は既定で繋ぐ)"

Q1_SYSTEM = "You identify which equipment manual a maintenance question is about."
Q1_PROMPT = """Manuals in the index (TM number: title):
{catalog}

Question: {question}

Return JSON only:
{{"named_equipment": "<the equipment the question names, as written, or null if it names none>",
  "equipment": ["<TM numbers above that cover that equipment; [] if none of them do>"],
  "asks_work_orders": <true if the question asks what past work orders or maintenance records show, else false>}}
Equipment means a machine or end item (a generator set, a truck, a crane). A part or component alone
(a pin, a brake, a sensor, a switch, an engine) is not equipment: if the question names only parts, named_equipment is null."""

ANSWER_SYSTEM = (
    "You answer equipment maintenance questions using only the given manual excerpts. "
    "If the excerpts do not contain the answer, say so instead of guessing. "
    "You never give work orders; you list likely causes and where to check."
)
ANSWER_PROMPT = """Question: {question}

Manual excerpts:
{excerpts}
{work_orders}
Return JSON only. Write cause, why, next_check and missing_info in the question's language.
Copy every quote and warning word for word from the excerpt (in its original English).
{{"no_evidence": true|false,
  "causes": [{{"cause": "...", "why": "...", "next_check": "<the check or procedure, with its page>",
               "warnings": ["<WARNING/CAUTION text from the cited excerpts, word for word>"],
               "evidence": [{{"source_id": "<excerpt id>", "page": <page within that excerpt's pages>,
                              "quote": "<at least 3 consecutive words from that excerpt>"}}],
               "past_cases": {{"similar_work_orders": <count>, "most_common_action": "..."}} or null}}],
  "missing_info": ["<what is missing, when no_evidence>"]}}
List at most 6 causes, most likely first."""
WORK_ORDERS = """
Similar work orders from other sites (mining equipment; use only for past_cases, never as evidence):
{results}
"""
REPAIR = """
Your previous answer failed these checks. Answer again and fix them (drop a cause if no excerpt supports it):
{findings}
"""


def parse_json(text: str) -> dict[str, Any]:
    """応答の中の最初の { から最後の } までを JSON として読む。読めなければ parse_error に応答の頭を入れて返す。"""
    try:
        value = json.loads(text[text.index("{") : text.rindex("}") + 1])
    except ValueError:
        return {"parse_error": text[:300]}
    return value if isinstance(value, dict) else {"parse_error": text[:300]}


def make_pipeline(
    form: Form,
    *,
    index: Index,
    provider: Provider,
    ledger: Ledger,
    judge: Judge | None = None,
    q1_model: str = Q1_MODEL,
    answer_model: str = ANSWER_MODEL,
    top_k: int = TOP_K,
    g3_on_fail: OnFail = "record",
    research_model: str | None = None,
) -> Pipeline:
    """1 問を処理する Pipeline。judge (G3 の採点役) を渡さなければ、G3 を理由つきで waive する。

    judge は基準とモデルだけを使い、見せる物 (view) は主張の枠ごとにここで決める (claim_item)。
    answer_model は Q3 の調査と Q4 の回答の両方のモデル (設計書 §4.8 の比べで替える)。research_model を渡すと、
    Q3 の調査だけをそのモデルにする (劣化の見張りの実験で、調査のモデルだけを小さくする時)。
    既定の値は `hozen ask` の構成で、テスト用の評価は eval/test_config.toml の値を渡す。
    """
    pipe = Pipeline(f"ask_{form}", ledger=ledger, prices=PRICES, llm=provider)
    catalog = {b.tm: b.title[:160] for b in books()}
    tools = Tools(index) if form == "agent" else None
    quotes_first: dict[str, int] = {}  # run_id → 1 回目の回答の引用の数 (照合の前のでっち上げ率の分母)

    @pipe.stage("Q1_normalize", model=q1_model)
    def normalize(ctx: StageContext, question: str) -> dict[str, Any]:
        prompt = Q1_PROMPT.format(catalog="\n".join(f"{tm}: {t}" for tm, t in catalog.items()), question=question)
        reply = parse_json(ctx.llm.complete([{"role": "user", "content": prompt}], system=Q1_SYSTEM).text)
        equipment = [str(e) for e in reply.get("equipment") or [] if e in catalog]
        return {
            "question": question,
            "named_equipment": reply.get("named_equipment") or None,
            "equipment": equipment,
            "asks_work_orders": reply.get("asks_work_orders") is True,
        } | ({"q1_error": reply["parse_error"]} if "parse_error" in reply else {})

    pipe.gate("Q1_normalize", Gate("Q1_json", check=lambda out, _: "q1_error" not in out, on_fail="repair"))

    @pipe.stage("Q2_search")
    def search(ctx: StageContext, q1: dict[str, Any]) -> dict[str, Any]:
        with recorded_embedding(ctx, index.embedder):
            pool = index.search(q1["question"], k=POOL, mode="dense", equipment=q1["equipment"])
        top_sim = max((h["dense_sim"] for h in pool), default=0.0)  # 加点で並びが変わっても、似ている度合いは元の値
        return q1 | {
            "chunks": [_slim(h) for h in pool[:top_k]],
            "top_sim": top_sim,
            "retrieved": [{k: h[k] for k in ("slug", "page_start", "page_end")} for h in pool[:top_k]],
            "no_grounds": grounds_findings(
                top_sim, q1["named_equipment"], q1["equipment"], q1.get("asks_work_orders", False)
            ),
        }

    pipe.gate("Q2_search", Gate("G1_grounds", check=lambda out, _: out["no_grounds"], on_fail="record"))

    if tools is not None:

        @pipe.stage("Q3_research", model=research_model or answer_model)
        def research(ctx: StageContext, prev: dict[str, Any]) -> dict[str, Any]:
            if prev["no_grounds"]:
                return prev
            state = investigate(ctx, tools, prev["question"], prev["equipment"], prev["chunks"], parse_json)
            return prev | {"chunks": list(state.pool.values()), "work_orders": state.work_orders, "trace": state.trace}

    @pipe.stage("Q4_answer", model=answer_model)
    def answer(ctx: StageContext, prev: dict[str, Any]) -> dict[str, Any]:
        if prev["no_grounds"]:
            return prev | {
                "answer": {"no_evidence": True, "causes": [], "missing_info": prev["no_grounds"]},
                "quotes_before_g2": 0,
            }
        prompt = ANSWER_PROMPT.format(
            question=prev["question"],
            excerpts=_excerpts(prev["chunks"]),
            work_orders=WORK_ORDERS.format(results=json.dumps(prev["work_orders"], ensure_ascii=False))
            if prev.get("work_orders")
            else "",
        )
        if ctx.findings:
            prompt += REPAIR.format(findings=json.dumps(ctx.findings, ensure_ascii=False))
        reply = parse_json(ctx.llm.complete([{"role": "user", "content": prompt}], system=ANSWER_SYSTEM).text)
        if ctx.attempt == 1:
            quotes_first[ctx.run_id] = sum(len(c.get("evidence") or []) for c in reply.get("causes") or [])
        return prev | {"answer": reply, "quotes_before_g2": quotes_first[ctx.run_id]}

    pipe.gate(
        "Q4_answer",
        Gate("G2_quotes", check=lambda out, _: quote_findings(out["answer"], out["chunks"]), on_fail="repair"),
    )
    if judge is None:
        pipe.gate("Q4_answer", Gate("G3_supported", check=_judge_not_connected, on_fail="record"))
        pipe.waive("Q4_answer", "G3_supported", JUDGE_WAIVER)
    else:
        for i in range(MAX_CAUSES):
            claim_judge = Judge(judge.rubric, model=judge.model, view=_claim_view(i))
            pipe.gate("Q4_answer", Gate(f"G3_supported_{i + 1}", check=claim_judge, on_fail=g3_on_fail))
    pipe.gate(
        "Q4_answer",
        Gate("G4_warnings", check=lambda out, _: missing_warnings(out["answer"], out["chunks"]), on_fail="record"),
    )

    @pipe.stage("deliver")
    def deliver(ctx: StageContext, prev: dict[str, Any]) -> dict[str, Any]:
        return finish(prev, form)

    return pipe


def finish(prev: dict[str, Any], form: Form) -> dict[str, Any]:
    """ゲートの指摘に従って回答を直し (G2 の残りを落とす・G4 の警告文を足す)、設計書 §2 の形にそろえる。"""
    ans, chunks = prev["answer"], prev["chunks"]
    kept, dropped = _deliverable(ans, chunks)
    kept = add_warnings(kept, missing_warnings({"causes": kept}, chunks))
    tm = {c["id"]: c["tm"] for c in chunks}
    causes = [
        {
            "rank": n,
            "cause": c.get("cause", ""),
            "why": c.get("why", ""),
            "next_check": c.get("next_check", ""),
            "warnings": c["warnings"],
            "evidence": [
                {"source_id": e["source_id"], "tm": tm[e["source_id"]], "page": e["page"], "quote": e["quote"]}
                for e in c["evidence"]
            ],
            "past_cases": c.get("past_cases"),
        }
        for n, c in enumerate(kept, 1)
    ]
    missing = ans.get("missing_info") or ([ans["parse_error"]] if "parse_error" in ans else [])
    return {
        "status": "answered" if causes else "no_evidence",
        "form": form,
        "question": prev["question"],
        "equipment": prev["equipment"],
        "causes": causes,
        "missing_info": missing,
        "dropped": [{"cause": c.get("cause", ""), "evidence": c.get("evidence")} for c in dropped],
        "trace": prev.get("trace", []),
        "retrieved": prev["retrieved"],
        "quotes_before_g2": prev["quotes_before_g2"],
    }


def claim_item(question: str, cause: dict[str, Any], chunks: dict[str, Chunk]) -> dict[str, Any]:
    """G3 の採点役に見せる物 (主張 1 つ)。人のラベルの頁も、この物をそのまま出す (校正の単位を採点の単位とそろえる)。

    cause は Q4 の原因 1 つか、仕上げの後の原因 1 つ (どちらからも同じ物になる)。chunks は塊の id → 塊。
    引用は 3 語からの短い切れ端なので、引用だけでは主張がほぼ必ず言えない (開発用 100 件が全部不合格だった)。
    だから引用の前後の文 (passage) も見せ、「引いた箇所で言えるか」を判定する。
    """
    return {
        "question": question,
        "claim": {k: cause.get(k, "") for k in ("cause", "why", "next_check")},
        "evidence": [
            {
                "tm": chunks[str(e["source_id"])]["tm"],
                "page": e["page"],
                "quote": e["quote"],
                "passage": passage(chunks[str(e["source_id"])]["text"], str(e["quote"])),
            }
            for e in cause["evidence"]
        ],
    }


PASSAGE_CHARS = 600  # 引用の前と後ろに付ける字数の目安 (行の切れ目まで広げる)


def passage(text: str, quote: str) -> str:
    """塊の中の、引用を含む行と、その前後 PASSAGE_CHARS 字ほどの行。引用が見つからなければ塊の頭。"""
    lines = text.splitlines()
    joined, starts = "", []
    for line in lines:
        starts.append(len(joined))
        joined += norm(line) + " "
    at = joined.find(norm(quote))
    if at < 0:
        return text[: 2 * PASSAGE_CHARS]
    first = bisect_right(starts, at) - 1
    last = bisect_right(starts, at + len(norm(quote))) - 1
    lo, hi = first, last
    while lo > 0 and starts[first] - starts[lo - 1] <= PASSAGE_CHARS:
        lo -= 1
    end = starts[last + 1] if last + 1 < len(starts) else len(joined)
    while hi + 1 < len(lines) and (starts[hi + 2] if hi + 2 < len(starts) else len(joined)) - end <= PASSAGE_CHARS:
        hi += 1
    return "\n".join(lines[lo : hi + 1]).strip()


def default_judge() -> Judge:
    return Judge(RUBRIC, model=JUDGE_MODEL)


def ask(
    question: str,
    form: Form = "agent",
    *,
    index: Index | None = None,
    provider: Provider | None = None,
    ledger: Ledger | None = None,
    judge: Judge | None = None,
) -> dict[str, Any]:
    """1 問に答える (CLI の `hozen ask` の中身)。結果に run_id と金額 (Bedrock の単価で計算した値) を足して返す。

    G3 の採点役は既定で繋ぐ (rubrics/supported.md・Sonnet 5.5)。
    """
    pipe = make_pipeline(
        form,
        index=index or Index.open(EMBEDDER),
        provider=provider or ClaudeCLIProvider(raw_dir=DATA / "ask_raw"),
        ledger=ledger or Ledger(DATA / "runs"),
        judge=judge or default_judge(),
    )
    result = pipe.run(question)
    output: dict[str, Any] = result.output
    return output | {"run_id": result.run_id, "cost_usd": round(result.cost, 5)}


def _slim(hit: Chunk) -> Chunk:
    return {k: hit[k] for k in ("id", "slug", "tm", "section", "page_start", "page_end", "text")}


def _excerpts(chunks: list[Chunk]) -> str:
    return "\n\n".join(
        f"[{c['id']}] {c['tm']} p{c['page_start']}-{c['page_end']} {c['section']}\n{c['text']}" for c in chunks
    )


def _deliverable(ans: dict[str, Any], chunks: list[Chunk]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """届ける原因 (G2 の残りを落とし、上限 MAX_CAUSES まで) と、落とした原因。G3 はこの原因を 1 つずつ採点する。"""
    kept, dropped = ([], []) if ans.get("no_evidence") or "parse_error" in ans else drop_unquoted(ans, chunks)
    return kept[:MAX_CAUSES], dropped


def _claim_view(i: int) -> Callable[[Any, Any], Any]:
    """G3 の i 番目の枠に見せる物。i 番目の原因が無ければ None (gateledger は採点しない)。"""

    def view(out: dict[str, Any], stage_input: Any) -> dict[str, Any] | None:
        kept, _ = _deliverable(out["answer"], out["chunks"])
        if i >= len(kept):
            return None
        return claim_item(out["question"], kept[i], {c["id"]: c for c in out["chunks"]})

    return view


def _judge_not_connected(output: Any, stage_input: Any) -> bool:
    raise NotImplementedError(f"G3 の採点役が繋がっていません ({JUDGE_WAIVER})")
