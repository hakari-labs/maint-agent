"""Q3 調査 (設計書 §4.4): モデルが道具を選んで調べる。道具は 4 つ・合わせて最大 6 回。

claude -p は道具を切って呼ぶ (hozen.llm) ので、道具の呼び出しは JSON の約束事で受ける。1 往復 = LLM の 1 回の呼び出しで、
毎回、問い・これまでに集めた塊・道具の結果を 1 通の依頼にまとめて送る (CLI の入力は user の発話だけなので、
会話の履歴を積まずに毎回組み直す)。道具を選ぶ往復は最大 4 回。終わる時にモデルは回答に渡す塊を選ぶ。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from gateledger import StageContext

from . import workorders
from .gates import Chunk
from .llm import recorded_embedding
from .search import Index

MAX_TOOL_CALLS = 6
MAX_ROUNDS = 4
MAX_CALLS_PER_ROUND = 3
MAX_KEEP = 12  # 回答 (Q4) に渡す塊の上限
SEARCH_K = 5
SNIPPET = 600  # 往復の依頼に載せる塊の文字数 (回答には全文を渡す)

SYSTEM = """You investigate an equipment maintenance question using U.S. Army technical manuals and a log of work orders.
Each turn, reply with JSON only, either
{"calls": [{"tool": "<name>", "args": {...}}]}   (at most 3 calls per turn)
or
{"done": true, "keep": ["<excerpt id>", ...]}   (the excerpts the final answer should cite, most useful first, at most 12)
Tools:
- search_manuals {"query": "<English or Japanese>", "equipment": ["<TM number>", ...]}: top 5 manual excerpts. equipment is optional and only boosts those manuals.
- open_section {"id": "<excerpt id>"}: the excerpt with its neighbours in the same section (to follow a step, a referenced paragraph, or a procedure).
- search_work_orders {"query": "<English words>"}: short work-order texts from other sites (mining equipment).
- count_similar_work_orders {"part": "<part, English>", "symptom": "<state, English, optional>"}: how many work orders mention that part (and state), and the most common actions.
Look for: the causes listed for the symptom (troubleshooting tables and flowcharts), the check or procedure each cause points to (often in another chapter), and WARNING/CAUTION text on those procedures.
Stop as soon as the excerpts are enough. Never invent excerpt ids."""

ROUND_PROMPT = """Question: {question}
Equipment named: {equipment}
Tool calls left: {left}

Excerpts collected so far:
{excerpts}

Work-order results so far:
{work_orders}

Tool results of the last turn:
{last}"""


@dataclass
class Research:
    """1 問の調査の途中経過。pool は見た順の塊、trace は道具の呼び出しの記録。"""

    pool: dict[str, Chunk] = field(default_factory=dict)
    work_orders: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)

    def add(self, chunks: list[Chunk]) -> list[str]:
        for c in chunks:
            self.pool.setdefault(c["id"], c)
        return [c["id"] for c in chunks]


class Tools:
    """道具の中身。索引と塊の一覧 (節ごとに開くため) を持つ。"""

    def __init__(self, index: Index) -> None:
        self.index = index
        rows: list[Chunk] = index.tbl.to_arrow().drop_columns(["vector", "fts_text"]).to_pylist()
        self.by_id = {r["id"]: r for r in rows}
        self.by_section: dict[tuple[str, str], list[Chunk]] = {}
        for r in sorted(rows, key=lambda r: (r["page_start"], r["id"])):
            self.by_section.setdefault((r["slug"], r["section"]), []).append(r)

    def run(self, tool: str, args: dict[str, Any], state: Research) -> dict[str, Any]:
        """道具を 1 回呼び、記録に残す形 (呼び出しと結果の要約) を返す。知らない道具・引数は結果に誤りとして返す。"""
        handlers: dict[str, Callable[[dict[str, Any], Research], dict[str, Any]]] = {
            "search_manuals": self._search_manuals,
            "open_section": self._open_section,
            "search_work_orders": self._search_work_orders,
            "count_similar_work_orders": self._count_similar,
        }
        handler = handlers.get(tool)
        if handler is None:
            return {"tool": tool, "args": args, "error": f"知らない道具です。使えるのは {sorted(handlers)}"}
        try:
            return {"tool": tool, "args": args} | handler(args, state)
        except (KeyError, TypeError, ValueError) as e:  # 引数の誤りはモデルへ返して次の往復で直させる
            return {"tool": tool, "args": args, "error": f"{type(e).__name__}: {e}"}

    def _search_manuals(self, args: dict[str, Any], state: Research) -> dict[str, Any]:
        hits = self.index.search(str(args["query"]), k=SEARCH_K, mode="dense", equipment=args.get("equipment") or ())
        return {"ids": state.add(hits)}

    def _open_section(self, args: dict[str, Any], state: Research) -> dict[str, Any]:
        chunk = self.by_id[str(args["id"])]
        section = self.by_section[(chunk["slug"], chunk["section"])]
        i = next(n for n, c in enumerate(section) if c["id"] == chunk["id"])
        return {"ids": state.add(section[max(0, i - 1) : i + 3])}

    def _search_work_orders(self, args: dict[str, Any], state: Research) -> dict[str, Any]:
        result = {"query": str(args["query"]), "texts": workorders.search(str(args["query"]))}
        state.work_orders.append(result)
        return {"found": len(result["texts"])}

    def _count_similar(self, args: dict[str, Any], state: Research) -> dict[str, Any]:
        result = workorders.count_similar(str(args["part"]), str(args.get("symptom") or ""))
        state.work_orders.append(result)
        return {"work_orders": result["work_orders"]}


def investigate(
    ctx: StageContext,
    tools: Tools,
    question: str,
    equipment: list[str],
    start: list[Chunk],
    parse: Callable[[str], dict[str, Any]],
) -> Research:
    """検索 (Q2) の結果から始めて、道具を選ぶ往復を回す。終わりにモデルが選んだ塊だけを pool に残す。"""
    state = Research()
    state.add(start)
    left, last = MAX_TOOL_CALLS, "(none yet: the excerpts above are the first search results)"
    keep: list[str] | None = None
    for turn in range(1, MAX_ROUNDS + 1):
        prompt = ROUND_PROMPT.format(
            question=question,
            equipment=", ".join(equipment) or "(none)",
            left=left,
            excerpts=_excerpts(state.pool.values()),
            work_orders=json.dumps(state.work_orders, ensure_ascii=False),
            last=last,
        )
        reply = parse(ctx.llm.complete([{"role": "user", "content": prompt}], system=SYSTEM).text)
        if reply.get("done") or "parse_error" in reply or not reply.get("calls") or left == 0:
            keep = [str(i) for i in reply.get("keep") or []]
            state.trace.append({"turn": turn, "done": True, "keep": keep} | _error_of(reply))
            break
        results = []
        for call in reply["calls"][: min(MAX_CALLS_PER_ROUND, left)]:
            with recorded_embedding(ctx, tools.index.embedder):  # search_manuals は問い文を埋め込む
                results.append(tools.run(str(call.get("tool")), call.get("args") or {}, state))
        left -= len(results)
        state.trace += [{"turn": turn} | r for r in results]
        last = json.dumps(results, ensure_ascii=False)
    chosen = [i for i in keep or [] if i in state.pool] or list(state.pool)  # 選ばずに終わった時は見た順
    state.pool = {i: state.pool[i] for i in chosen[:MAX_KEEP]}
    return state


def _excerpts(chunks: Any) -> str:
    return "\n\n".join(
        f"[{c['id']}] {c['tm']} p{c['page_start']}-{c['page_end']} {c['section']}\n{c['text'][:SNIPPET]}"
        for c in chunks
    )


def _error_of(reply: dict[str, Any]) -> dict[str, Any]:
    return {"error": "応答が JSON として読めない"} if "parse_error" in reply else {}
