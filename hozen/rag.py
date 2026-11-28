"""素の RAG (設計書 §4.8 の「1 回きりの RAG」): 英訳 (Q1) → 検索 (Q2) → 回答 1 回。

調査 (Q3) とゲート (G1〜G4) はまだ無い (週 3)。週 2 はこれで 1 問の費用を測り、§4.8 の比べの相手にもする。
LLM の呼び出しは gateledger の Pipeline を通り、金額は Bedrock global の単価 (prices/)。
"""

from __future__ import annotations

import json

from gateledger import Ledger, Pipeline, Provider

from .evalset import PRICES

Q1_MODEL = "claude-haiku-5-5"  # 設計書 §5.1 の正規化のモデル
ANSWER_MODEL = "claude-sonnet-5-5"
TOP_K = 8  # 設計書 §4.3: 上位 8 塊を次の段へ
Q1_SYSTEM = "You turn a maintenance question into an English search query for U.S. Army equipment technical manuals."
Q1_PROMPT = """Question: {q}

Rewrite it as one English search query: keep the equipment name and the symptom or the thing asked, translate Japanese into English,
expand abbreviations, drop filler words. Return only the query."""
ANSWER_SYSTEM = (
    "You answer equipment maintenance questions using only the given manual excerpts. "
    "If the excerpts do not contain the answer, say so instead of guessing. You never give work orders; you list likely causes and where to check."
)
ANSWER_PROMPT = """Question: {q}

Manual excerpts:
{chunks}

Return only JSON, in the question's language:
{{"no_evidence": true|false,
  "causes": [{{"cause": "...", "check": "...", "chunk_id": "...", "quote": "<exact words from that excerpt>"}}],
  "warnings": ["<WARNING/CAUTION from the excerpts that apply>"],
  "missing": "<what information is missing, if no_evidence>"}}"""


def make_rag_pipeline(provider: Provider, ledger: Ledger, index, mode: str = "hybrid") -> Pipeline:
    pipe = Pipeline("rag_baseline", ledger=ledger, prices=PRICES, llm=provider)

    @pipe.stage("Q1_translate", model=Q1_MODEL)
    def translate(ctx, question: str) -> dict:
        query = ctx.llm.complete([{"role": "user", "content": Q1_PROMPT.format(q=question)}], system=Q1_SYSTEM).text
        return {"question": question, "query": query.strip().strip('"')}

    @pipe.stage("Q2_search")
    def search(ctx, prev: dict) -> dict:
        hits = index.search(prev["query"], k=TOP_K, mode=mode)
        return prev | {
            "hits": [{k: h[k] for k in ("id", "slug", "tm", "page_start", "page_end", "section", "text")} for h in hits]
        }

    @pipe.stage("answer", model=ANSWER_MODEL)
    def answer(ctx, prev: dict) -> dict:
        chunks = "\n\n".join(
            f"[{h['id']}] {h['tm']} p{h['page_start']}-{h['page_end']} {h['section']}\n{h['text']}"
            for h in prev["hits"]
        )
        text = ctx.llm.complete(
            [{"role": "user", "content": ANSWER_PROMPT.format(q=prev["question"], chunks=chunks)}], system=ANSWER_SYSTEM
        ).text
        try:
            parsed = json.loads(text[text.index("{") : text.rindex("}") + 1])
        except ValueError:
            parsed = {"parse_error": text[:300]}
        return {"query": prev["query"], "hit_ids": [h["id"] for h in prev["hits"]], "answer": parsed}

    return pipe
