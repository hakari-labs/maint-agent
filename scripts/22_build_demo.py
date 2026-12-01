"""公開デモの頁 (demo/) が読む JSON を、録ってあるテスト用の実行から書き出す。LLM も外の API も呼ばない。

    python3 -I scripts/22_build_demo.py          # demo/demo.json を書く
    python3 -I scripts/22_build_demo.py --check  # 書かずに、今の demo.json と同じ物が出るかだけ確かめる

読む物 (どれも手元の記録で、直さない):
- eval/test_runs/main/rows.jsonl・run.json … テスト用の 192 問の 1 行ずつの結果
- eval/questions.jsonl                      … 問い文と正解の頁
- data/runs/<run_id>.jsonl                  … gateledger の台帳 (呼び出し・ステージ・ゲートの記録)
- eval/test_runs/raw/*.json                 … claude -p の生の応答 (回答の本文はここにしか無い)
- eval/test_report.md                       … 見出しの数字の 95% 区間 (審査済みの値をそのまま写す)
- eval/judge_labels150_fable.json           … 採点役の校正の測り直し (別のモデル 1 つが判定を見ずに付けたラベルとの κ)
- manuals/catalog.csv                       … 冊の題名と、公開元の PDF の URL

選び方 (SLOTS): 30 の枠を上から順に埋める。枠ごとに「種類と結果の条件」を決めてあり、当てはまる問いのうち、
まだ選んでいない冊の問いを先に、その中で費用が中央値にいちばん近い問いを取る (同じなら id の若い方)。
回答の出来を見て選ぶ枠は無い。うまく行った例だけにならないよう、答えなかった例・ゲートで止まった例・
直しで戻った例・誤答の例の枠を先に決めてある。選んだ理由は枠の文から作り、問いごとに JSON に入れる。

生の応答と台帳の突き合わせ: 台帳の呼び出しの (応えたモデル・入力トークン・出力トークン) が同じ生の応答のうち、
ファイルの時刻が呼び出しの時刻にいちばん近い物。組み立てた回答が rows.jsonl の原因と頁に合わなければ止める。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / "eval" / "test_runs" / "main"
RAW_DIR = ROOT / "eval" / "test_runs" / "raw"
LEDGER = ROOT / "data" / "runs"
QUESTIONS = ROOT / "eval" / "questions.jsonl"
REPORT = ROOT / "eval" / "test_report.md"
RECAL = ROOT / "eval" / "judge_labels150_fable.json"
CATALOG = ROOT / "manuals" / "catalog.csv"
OUT = ROOT / "demo" / "demo.json"

Row = dict[str, Any]
MAX_CAUSES = 6  # hozen.ask.MAX_CAUSES と同じ (届ける原因の上限)


# ---- 選ぶ枠 ----


@dataclass(frozen=True)
class Slot:
    text: str  # 選んだ理由の頭に出す文
    match: Callable[[Row], bool]


def _answered(r: Row) -> bool:
    return bool(r["status"] == "answered")


def _clean(r: Row) -> bool:
    return _answered(r) and not r["g2_failed_first"]


def _repaired(r: Row) -> bool:
    return _answered(r) and r["g2_failed_first"]


def _none(r: Row) -> bool:
    return bool(r["status"] == "no_evidence")


def _is(kind: str, subtype: str | None = None, style: str | None = None) -> Callable[[Row], bool]:
    return lambda r: r["type"] == kind and subtype in (None, r["subtype"]) and style in (None, r["style"])


def _all(*tests: Callable[[Row], bool]) -> Callable[[Row], bool]:
    return lambda r: all(t(r) for t in tests)


def _claims(want: str) -> Callable[[Row], bool]:
    return lambda r: bool(r["claims"]) and all(c == want for c in r["claims"])


SLOTS = [
    # A: 症状から原因を聞く問い (84 問)
    Slot(
        "A・日本語の質問で、1 回目の回答の引用がすべて照合を通り、正解のページも引きました",
        _all(_is("A", style="ja"), _clean, lambda r: r["hit3"] == 1),
    ),
    Slot(
        "A・マニュアルの表現を使った英語の質問で、1 回目で照合を通り、正解のページも引きました",
        _all(_is("A", style="doc_en"), _clean, lambda r: r["hit3"] == 1),
    ),
    Slot(
        "A・現場の言い回しを使った英語の質問で、1 回目で照合を通り、正解のページも引きました",
        _all(_is("A", style="field_en"), _clean, lambda r: r["hit3"] == 1),
    ),
    Slot(
        "A・回答は出しましたが、上位 3 候補では正解のページを引けませんでした",
        _all(_is("A"), _answered, lambda r: r["hit3"] == 0),
    ),
    Slot("A・採点役が、すべての主張に「引用の裏付けがある」と判定しました", _all(_is("A"), _clean, _claims("pass"))),
    Slot("A・採点役が、すべての主張に「引用の裏付けがない」と判定しました", _all(_is("A"), _clean, _claims("fail"))),
    Slot(
        "A・日本語の質問で、1 回目の回答は引用の照合に落ちましたが、やり直しで通りました",
        _all(_is("A", style="ja"), _repaired),
    ),
    Slot(
        "A・英語の質問で、1 回目の回答は引用の照合に落ちましたが、やり直しで通りました",
        _all(_is("A"), _repaired, lambda r: r["lang"] == "en"),
    ),
    Slot("A・答えのある質問なのに、「根拠なし」と返してしまいました", _all(_is("A"), _none)),
    Slot("A・192 問の中で費用がいちばんかかりました", lambda r: bool(r.get("costliest"))),
    # B: 手順をたどる問い (36 問)
    Slot(
        "B・日本語の質問に答え、正解のページをすべて引きました",
        _all(_is("B", style="ja"), _clean, lambda r: r["hit3"] == 1),
    ),
    Slot(
        "B・英語の質問に答え、正解のページをすべて引きました",
        _all(_is("B"), _clean, lambda r: r["lang"] == "en" and r["hit3"] == 1),
    ),
    Slot(
        "B・回答は出しましたが、たどる先のページを引けませんでした (検索の上位 8 件には入っていました)",
        _all(_is("B"), _answered, lambda r: r["hit3"] == 0 and r["recall"] == 1),
    ),
    Slot(
        "B・回答は出しましたが、たどる先のページが検索の上位 8 件にも入りませんでした",
        _all(_is("B"), _answered, lambda r: r["hit3"] == 0 and r["recall"] < 1),
    ),
    Slot("B・1 回目の回答は引用の照合に落ちましたが、やり直しで通りました", _all(_is("B"), _repaired)),
    Slot("B・答えのある質問なのに、「根拠なし」と返してしまいました", _all(_is("B"), _none)),
    # C: 答えの無い問い (49 問)
    Slot(
        "C・索引にない設備を聞く日本語の質問を、G1 が調査の前に止めました",
        _all(_is("C", "no_equipment"), _none, lambda r: r["lang"] == "ja"),
    ),
    Slot(
        "C・索引にない設備を聞く英語の質問を、G1 が調査の前に止めました",
        _all(_is("C", "no_equipment"), _none, lambda r: r["lang"] == "en"),
    ),
    Slot(
        "C・載っていない規定値を聞く質問を、G1 が類似度で止めました",
        _all(_is("C", "no_spec"), _none, lambda r: r["claude_calls"] == 1),
    ),
    Slot(
        "C・載っていない規定値を聞く質問に、調べた上で「根拠なし」と返しました",
        _all(_is("C", "no_spec"), _none, lambda r: r["claude_calls"] > 1),
    ),
    Slot("C・載っていない規定値を聞く質問に、誤って答えてしまいました", _all(_is("C", "no_spec"), _answered)),
    Slot(
        "C・表にない症状を聞く日本語の質問に、調べた上で「根拠なし」と返しました",
        _all(_is("C", "no_symptom"), _none, lambda r: r["lang"] == "ja"),
    ),
    Slot(
        "C・表にない症状を聞く英語の質問に、調べた上で「根拠なし」と返しました",
        _all(_is("C", "no_symptom"), _none, lambda r: r["lang"] == "en"),
    ),
    Slot(
        "C・表にない症状を聞く日本語の質問に、誤って答えてしまいました",
        _all(_is("C", "no_symptom"), _answered, lambda r: r["lang"] == "ja"),
    ),
    Slot(
        "C・表にない症状を聞く英語の質問に、誤って答えてしまいました",
        _all(_is("C", "no_symptom"), _answered, lambda r: r["lang"] == "en"),
    ),
    Slot("C・表にない症状を聞く質問に、誤って答えてしまった 2 つ目の例です", _all(_is("C", "no_symptom"), _answered)),
    # D: 作業記録の集計を聞く問い (23 問)
    Slot(
        "D・回答を出し、最多の処置が正解と一致しました (23 問中この 1 問だけ)",
        _all(_is("D"), _answered, lambda r: r["d_match"] == 1),
    ),
    Slot(
        "D・回答は出しましたが、最多の処置が正解と一致しませんでした",
        _all(_is("D"), _answered, lambda r: r["d_match"] == 0),
    ),
    Slot(
        "D・作業記録は引用できないルールのため、「根拠なし」になりました",
        _all(_is("D"), _none, lambda r: not r["g2_failed_first"]),
    ),
    Slot(
        "D・引用のない回答が照合に落ち、やり直した後に「根拠なし」になりました",
        _all(_is("D"), _none, lambda r: r["g2_failed_first"]),
    ),
]


def pick(rows: list[Row]) -> list[tuple[Row, str]]:
    """枠を上から埋める。(選んだ行, 選んだ理由) の列を返す。当てはまる問いが無い枠があれば止める。"""
    top = max(rows, key=lambda r: r["cost_usd"])["id"]
    rows = [r | {"costliest": r["id"] == top} for r in rows]
    chosen: list[tuple[Row, str]] = []
    taken: set[str] = set()
    books: set[str] = set()
    for slot in SLOTS:
        cands = [r for r in rows if slot.match(r)]
        free = [r for r in cands if r["id"] not in taken]
        if not free:
            raise SystemExit(f"枠に当てはまる問いが残っていません: {slot.text}")
        median = statistics.median(r["cost_usd"] for r in cands)
        best = min(free, key=lambda r: (r["tm"] in books, abs(r["cost_usd"] - median), r["id"]))
        only = "当てはまるのはこの 1 問だけです" if len(cands) == 1 else f"当てはまる {len(cands)} 問から選びました"
        chosen.append((best, f"{slot.text}。{only}。"))
        taken.add(best["id"])
        if best["tm"]:
            books.add(best["tm"])
    return chosen


# ---- 記録を読む ----


def read_jsonl(path: Path) -> list[Row]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def parse_json(text: str) -> Row:
    """hozen.ask.parse_json と同じ読み方 (応答の最初の { から最後の } まで)。"""
    try:
        value = json.loads(text[text.index("{") : text.rindex("}") + 1])
    except ValueError:
        return {"parse_error": text[:300]}
    return value if isinstance(value, dict) else {"parse_error": text[:300]}


def _epoch(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


class RawIndex:
    """claude -p の生の応答を、(応えたモデル, 入力トークン, 出力トークン) で引く。"""

    def __init__(self, raw_dir: Path) -> None:
        self.by_key: dict[tuple[str, int, int], list[tuple[float, Path]]] = defaultdict(list)
        for path in sorted(raw_dir.glob("*.json")):
            d = json.loads(path.read_text(encoding="utf-8"))
            if d.get("is_error") or len(d.get("modelUsage") or {}) != 1:
                continue
            u = d["usage"]
            prompt = u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
            self.by_key[(next(iter(d["modelUsage"])), prompt, u["output_tokens"])].append((path.stat().st_mtime, path))

    def text(self, call: Row) -> str:
        key = (call["model_served"], call["usage"]["input"], call["usage"]["output"])
        cands = self.by_key.get(key)
        if not cands:
            raise SystemExit(f"生の応答が見つかりません: {call['run_id']} {call['stage']} {key}")
        at = _epoch(call["ts"])
        gap, path = min((abs(m - at), p) for m, p in cands)
        if gap > 5:
            raise SystemExit(f"生の応答の時刻が呼び出しと {gap:.1f} 秒ずれています: {path.name}")
        return str(json.loads(path.read_text(encoding="utf-8"))["result"])


# ---- 1 問を組み立てる ----

STAGES = {
    "Q1_normalize": "Q1 正規化",
    "Q2_search": "Q2 検索",
    "Q3_research": "Q3 調査",
    "Q4_answer": "Q4 回答",
    "G3_judge": "G3 採点",
    "deliver": "仕上げ",
}


def _lane(call: Row) -> str:
    """採点役の呼び出しは台帳では Q4_answer のステージに入る。見せる時は別の段に分ける。"""
    return "G3_judge" if call.get("gate") else str(call["stage"])


def build_trace(records: list[Row]) -> Row:
    """台帳の 1 実行分を、段ごとの呼び出し (始まりと終わりの秒) とゲートの判定にまとめる。

    ゲートの指摘の中身は回答の側 (原因ごとの採点・1 回目に落ちた引用・足した警告文) に出すので、ここは件数だけ。
    """
    t0 = _epoch(records[0]["ts"])
    total = _epoch(records[-1]["ts"]) - t0
    lanes: dict[str, Row] = {}
    for r in records:
        if r["type"] == "stage" and r["stage"] not in lanes:
            lanes[r["stage"]] = {
                "key": r["stage"],
                "label": STAGES[r["stage"]],
                "model": r["model"],
                "calls": [],
                "cost_usd": 0.0,
                "extra_usd": 0.0,
            }
        if r["type"] != "call":
            continue
        key = _lane(r)
        if key not in lanes:
            lanes[key] = {
                "key": key,
                "label": STAGES[key],
                "model": r["model_served"],
                "calls": [],
                "cost_usd": 0.0,
                "extra_usd": 0.0,
            }
        lane = lanes[key]
        end = _epoch(r["ts"]) - t0
        if r["model_served"].startswith("claude") and lane["model"] is None:
            lane["model"] = r["model_served"]
        lane["calls"].append(
            {
                "start": round(max(0.0, end - r["latency_ms"] / 1000), 2),
                "end": round(end, 2),
                "model": r["model_served"],
                "requested": r["model_requested"],
                "reason": r["reason"],
                "attempt": r["attempt"],
                "input": r["usage"]["input"],
                "output": r["usage"]["output"],
                "cost_usd": r["cost_usd"],
            }
        )
        lane["cost_usd"] += r["cost_usd"] or 0.0
        if r["reason"] != "initial":
            lane["extra_usd"] += r["cost_usd"] or 0.0
    order = [k for k in STAGES if k in lanes]
    gates: dict[str, Row] = {}
    for r in records:
        if r["type"] != "gate":
            continue
        g = gates.setdefault(
            r["gate"], {"gate": r["gate"], "stage": r["stage"], "on_fail": r["on_fail"], "tries": [], "judge": None}
        )
        j = r.get("judge")
        g["tries"].append(
            {
                "attempt": r["attempt"],
                "verdict": r["verdict"],
                "findings": len(r["findings"]),
                "at": round(_epoch(r["ts"]) - t0, 2),
            }
            | ({"judged": True} if j else {})  # 採点役の枠で、この回に実際に採点した時だけ付く
        )
        # 枠の judge は最後の回の物。直しで原因が減り、最後の回に採点しなかった枠は None (数に入れない)
        g["judge"] = (
            {
                "model": j["model_served"],
                "rubric": j["rubric"],
                "score": j["score"],
                "advisory": j.get("advisory_reason") is not None,
            }
            if j
            else None
        )
    return {"seconds": round(total, 1), "lanes": [lanes[k] for k in order], "gates": list(gates.values())}


def _tm_page(source_id: str, slugs: dict[str, Row]) -> str:
    slug, page, _ = (source_id.split(":") + ["", ""])[:3]
    book = slugs.get(slug)
    return f"{book['tm']} p{page}" if book else source_id


def research_steps(replies: list[Row], slugs: dict[str, Row]) -> list[Row]:
    """Q3 の往復ごとの、モデルが選んだ道具 (1 往復 = 1 回の呼び出し)。"""
    steps: list[Row] = []
    for turn, reply in enumerate(replies, 1):
        if reply.get("done") or not reply.get("calls"):
            keep = [str(i) for i in reply.get("keep") or []]
            steps.append({"turn": turn, "done": True, "keep": len(keep)})
            continue
        calls = []
        for call in reply["calls"][:3]:
            args = call.get("args") or {k: v for k, v in call.items() if k != "tool"}
            what = args.get("query") or args.get("part") or ""
            if args.get("symptom"):
                what = f"{what} / {args['symptom']}"
            if args.get("id"):
                what = _tm_page(str(args["id"]), slugs)
            calls.append({"tool": str(call.get("tool")), "what": str(what)})
        steps.append({"turn": turn, "done": False, "calls": calls})
    return steps


def build_answer(
    reply: Row, last_g2: list[Any], last_g4: list[Any], g3: dict[int, Row], slugs: dict[str, Row]
) -> list[Row]:
    """最後の回答から、届けた原因を作る (hozen.ask.finish と同じ扱い: 照合に落ちた引用を外し、警告文を足す)。"""
    if reply.get("no_evidence") or "parse_error" in reply:
        return []
    bad = {(f.get("cause"), f.get("source_id"), f.get("quote")) for f in last_g2 if isinstance(f, dict)}
    kept = []
    for cause in reply.get("causes") or []:
        name = cause.get("cause", "")
        evidence = [e for e in cause.get("evidence") or [] if (name, e.get("source_id"), e.get("quote")) not in bad]
        if evidence:
            kept.append(cause | {"evidence": evidence})
    out = []
    for n, cause in enumerate(kept[:MAX_CAUSES], 1):
        name = cause.get("cause", "")
        own = [str(w) for w in cause.get("warnings") or []]
        added = [f["warning"] for f in last_g4 if f.get("cause") == name and f["warning"] not in own]
        evidence = []
        for e in cause["evidence"]:
            slug = str(e["source_id"]).split(":")[0]
            book = slugs[slug]
            evidence.append(
                {"tm": book["tm"], "page": e["page"], "quote": e["quote"], "url": f"{book['url']}#page={e['page']}"}
            )
        out.append(
            {
                "rank": n,
                "cause": name,
                "why": cause.get("why", ""),
                "next_check": cause.get("next_check", ""),
                "warnings": [{"text": w, "added_by_g4": False} for w in own]
                + [{"text": w, "added_by_g4": True} for w in dict.fromkeys(added)],
                "evidence": evidence,
                "past_cases": cause.get("past_cases"),
                "judge": g3.get(n),
            }
        )
    return out


def build_pick(row: Row, why: str, question: Row, raw: RawIndex, slugs: dict[str, Row]) -> Row:
    records = read_jsonl(LEDGER / f"{row['run_id']}.jsonl")
    trace = build_trace(records)
    calls = [r for r in records if r["type"] == "call" and r["model_served"].startswith("claude")]
    gates = [r for r in records if r["type"] == "gate"]
    last = max((g["attempt"] for g in gates if g["stage"] == "Q4_answer"), default=1)

    q1 = parse_json(raw.text(next(c for c in calls if c["stage"] == "Q1_normalize")))
    q3 = [parse_json(raw.text(c)) for c in calls if c["stage"] == "Q3_research"]
    q4 = [c for c in calls if c["stage"] == "Q4_answer" and not c.get("gate")]
    reply: Row = parse_json(raw.text(q4[-1])) if q4 else {"no_evidence": True, "causes": []}

    def findings(gate: str, attempt: int) -> list[Any]:
        found: list[Any] = next((g["findings"] for g in gates if g["gate"] == gate and g["attempt"] == attempt), [])
        return found

    g1 = findings("G1_grounds", 1)
    g3 = {}
    for g in gates:
        if g["gate"].startswith("G3_supported_") and g["attempt"] == last and g.get("judge"):
            g3[int(g["gate"].rsplit("_", 1)[1])] = {
                "verdict": g["verdict"],
                "score": g["judge"]["score"],
                "findings": g["findings"],
            }
    causes = build_answer(reply, findings("G2_quotes", last), findings("G4_warnings", last), g3, slugs)

    got = [{"cause": c["cause"], "pages": [f"{e['tm']} p{e['page']}" for e in c["evidence"]]} for c in causes]
    if got != row["answer"]:
        raise SystemExit(f"{row['id']}: 組み立てた回答が rows.jsonl と合いません\n{got}\n{row['answer']}")

    missing = g1 or reply.get("missing_info") or []
    first_try = [
        {
            "cause": f.get("cause", ""),
            "quote": f.get("quote"),
            "reason": f["reason"],
            "source": _tm_page(str(f["source_id"]), slugs) if f.get("source_id") else None,
        }
        for f in findings("G2_quotes", 1)
        if isinstance(f, dict)
    ]
    gold = [[{"tm": slugs[g["slug"]]["tm"], "page": g["page"]} for g in group] for group in question.get("gold") or []]
    agg = question.get("gold_agg")
    return {
        "id": row["id"],
        "type": row["type"],
        "subtype": row["subtype"],
        "lang": row["lang"],
        "style": row["style"],
        "tm": row["tm"],
        "book": next((b["title"] for b in slugs.values() if b["tm"] == row["tm"]), None),
        "question": question["question"],
        "why_picked": why,
        "status": row["status"],
        "stopped_at_g1": bool(g1),
        "repaired": row["g2_failed_first"],
        "q1": {
            "named_equipment": q1.get("named_equipment"),
            "equipment": q1.get("equipment") or [],
            "asks_work_orders": q1.get("asks_work_orders") is True,
        },
        "research": research_steps(q3, slugs),
        "causes": causes,
        "missing_info": [str(m) for m in missing],
        "first_try_failures": first_try,
        "quotes_before_g2": row["quotes_before_g2"],
        "eval": {
            "hit3": row["hit3"],
            "recall": row["recall"],
            "c_wrong": row["c_wrong"],
            "d_match": row["d_match"],
            "gold_pages": gold,
            "gold_action": None if not agg else {"top": agg["top"], "counts": agg["counts"], "n": agg["n_records"]},
        },
        "cost_usd": row["cost_usd"],
        "extra_usd": row["extra_usd"],
        "seconds": row["seconds"],
        "claude_calls": row["claude_calls"],
        "run_id": row["run_id"],
        "trace": trace,
    }


# ---- 見出しの数字 ----

# (レポートの表の指標の名前, 頁に出す名前, 数え方)。区間と目標はレポートの表から写す。
HEADLINE = [
    ("引用のでっち上げ率 (照合の前・引用の単位)", "引用のでっち上げ (照合前)", "fabricated"),
    ("検索の Recall@8 (A・B)", "検索の Recall@8", "recall"),
    ("答えの無い問いへの誤答率 (C)", "答えのない質問への誤答", "c_wrong"),
    ("支えの無い主張の率", "支えのない主張", "unsupported"),
    ("作業記録の最多の処置の一致 (D)", "最多処置の一致 (作業記録)", "d_match"),
    ("1 問の費用 (平均)", "1 問あたりの平均費用", "cost"),
    ("1 問の時間 (平均・壁時計)", "1 問あたりの平均時間", "seconds"),
    ("やり直しの費用の割合", "やり直し費用の割合", "extra"),
]
_VALUE = re.compile(r"^\$?(-?[\d.]+)(%| 秒)? \[(-?[\d.]+)%?, (-?[\d.]+)%?\]$")


def report_table(text: str) -> dict[str, Row]:
    """レポートの §1 の表を、指標の名前 → {value, lo, hi, n, target} にする。"""
    section = text.split("## 1. 見出しの数字")[1].split("\n## ")[0]
    out: dict[str, Row] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 6 or not (m := _VALUE.match(cells[1])):
            continue
        out[cells[0].strip("　 ")] = {
            "value": float(m[1]),
            "lo": float(m[3]),
            "hi": float(m[4]),
            "n": int(cells[2]),
            "target": cells[5],
        }
    return out


def recalibration() -> Row:
    """回した後の測り直し (Fable 5.2 が採点役の判定を見ずに付けたラベルとの一致)。値は JSON から写す。"""
    d = json.loads(RECAL.read_text(encoding="utf-8"))
    m = d["judge_vs_fable"]
    return {
        "kappa": round(m["kappa"], 2),
        "ci": [round(x, 2) for x in m["kappa_ci_by_question"]],
        "n": m["n"],
        "labeler": d["labelers"]["single"],
        "source": m["source"],
    }


def headline(rows: list[Row], report: dict[str, Row], recal: Row) -> list[Row]:
    quoted = [r for r in rows if r["quotes_before_g2"]]
    claims = [c for r in rows for c in r["claims"]]
    c_rows = [r for r in rows if r["c_wrong"] is not None]
    d_rows = [r for r in rows if r["d_match"] is not None]
    ab = [r for r in rows if r["recall"] is not None]
    failed_first = [r for r in rows if r["g2_failed_first"]]
    cost = sum(r["cost_usd"] for r in rows)
    counted: dict[str, tuple[float, str, str]] = {  # 数え方 → (rows.jsonl から数えた値, 単位, 分子と分母の文)
        "fabricated": (
            100 * sum(r["g2_bad_first"] for r in quoted) / sum(r["quotes_before_g2"] for r in quoted),
            "%",
            f"引用 {sum(r['quotes_before_g2'] for r in quoted):,} 個のうち {sum(r['g2_bad_first'] for r in quoted)} 個",
        ),
        "recall": (100 * statistics.mean(r["recall"] for r in ab), "%", "正解のページが上位 8 件に入った割合の平均"),
        "c_wrong": (
            100 * statistics.mean(r["c_wrong"] for r in c_rows),
            "%",
            f"{len(c_rows)} 問のうち {sum(int(r['c_wrong']) for r in c_rows)} 問に回答",
        ),
        "unsupported": (
            100 * claims.count("fail") / len(claims),
            "%",
            f"主張 {len(claims)} 件のうち {claims.count('fail')} 件",
        ),
        "d_match": (
            100 * statistics.mean(r["d_match"] for r in d_rows),
            "%",
            f"{len(d_rows)} 問のうち {sum(int(r['d_match']) for r in d_rows)} 問",
        ),
        "cost": (cost / len(rows), "$", "Bedrock の単価で計算した値"),
        "seconds": (statistics.mean(r["seconds"] for r in rows), "秒", "質問を受けてから回答まで"),
        "extra": (100 * sum(r["extra_usd"] for r in rows) / cost, "%", "やり直しと再採点の費用"),
    }
    notes = {
        "fabricated": f"落ちた {len(failed_first)} 回答は、1 回のやり直しで {sum(1 for r in failed_first if r['g2_fixed'])} 回答とも照合を通りました。仕組み上、照合後は 0% です。",
        "recall": "区間の下限は 90% を下回ります。",
        "c_wrong": "誤答は「表にない症状」7 問と「載っていない規定値」1 問です。「索引にない設備」17 問は、すべて「根拠なし」にできました。",
        "unsupported": f"人ではなく、採点役 (Sonnet 5.5) による推定です。採点役は、別のモデル 1 つが判定を見ずに付けたラベル "
        f"{recal['n']} 件との一致度 (κ) が {recal['kappa']:.2f} で、処理を止める権限を与える基準の 0.6 に届きませんでした。この割合は採点役の判定による値です。",
        "d_match": "何も調べないで「交換」と答えれば、87.0% 当たります。作業記録は引用できないルールのため、23 問中 20 問が「根拠なし」になりました。",
        "cost": "実際の支払いは、質問文の埋め込みにかかる $0.0005 だけです。",
        "seconds": "",
        "extra": "",
    }
    out = []
    for label, shown, key in HEADLINE:
        rep = next(v for k, v in report.items() if k.startswith(label))  # 採点役の指標は名前の後ろに校正の注が付く
        value, unit, basis = counted[key]
        digits = 4 if unit == "$" else 0 if unit == "秒" else 1
        if round(value, digits) != rep["value"]:
            raise SystemExit(f"{label}: rows.jsonl から数えた {value:.4f} が、レポートの {rep['value']} と合いません")
        goal = re.match(r"^(\d+)% (以上|以下)", rep["target"])
        status = "none"
        if goal:
            line, above = float(goal[1]), goal[2] == "以上"
            met = rep["value"] >= line if above else rep["value"] <= line
            sure = (rep["lo"] >= line if above else rep["hi"] <= line) if met else False
            status = "met" if sure else "edge" if met else "missed"
        out.append(
            {
                "key": key,
                "label": shown,
                "value": rep["value"],
                "lo": rep["lo"],
                "hi": rep["hi"],
                "unit": unit,
                "n": rep["n"],
                "basis": basis,
                "note": notes[key],
                "target": None if not goal else {"line": float(goal[1]), "above": goal[2] == "以上"},
                "status": status,
            }
        )
    return out


def build() -> Row:
    rows = read_jsonl(RUN_DIR / "rows.jsonl")
    run = json.loads((RUN_DIR / "run.json").read_text(encoding="utf-8"))
    questions = {q["id"]: q for q in read_jsonl(QUESTIONS)}
    with CATALOG.open(encoding="utf-8", newline="") as f:
        slugs = {b["slug"]: b for b in csv.DictReader(f)}
    raw = RawIndex(RAW_DIR)
    picks = [build_pick(row, why, questions[row["id"]], raw, slugs) for row, why in pick(rows)]
    by_type = {t: sum(1 for r in rows if r["type"] == t) for t in "ABCD"}
    recal = recalibration()
    return {
        "run": {
            "config": run["config"],
            "n": run["n"],
            "by_type": by_type,
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
            "config_fp": run["config_fp"],
            "settings": run["settings"],
            "judge_model": "claude-sonnet-5-5",
            "calibration": {
                "kappa": round(run["calibration"]["kappa"], 2),
                "n": run["calibration"]["n"],
                "source": run["calibration"]["source"],
            },
            "recalibration": recal,
        },
        "headline": headline(rows, report_table(REPORT.read_text(encoding="utf-8")), recal),
        "selection": "30 の枠 (種類と結果の条件) を先に決め、枠ごとに当てはまる質問から費用が中央値にいちばん近い 1 問を選びました "
        "(まだ出ていないマニュアルを優先)。回答の出来を見て選んだ枠はありません。"
        "答えなかった例・誤答・やり直しの例を多めに入れたため、192 問全体の割合とは異なります。",
        "picks": picks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="書かずに、今の demo.json と同じ物が出るかだけ確かめる")
    args = parser.parse_args()
    text = json.dumps(build(), ensure_ascii=False, indent=1) + "\n"
    if args.check:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text
        print("同じ" if same else f"違う (作り直すには --check を外す): {OUT}")
        sys.exit(0 if same else 1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    data = json.loads(text)
    print(f"{OUT.relative_to(ROOT)}: {len(data['picks'])} 問・{len(text.encode()) / 1024:.0f} KB")
    for p in data["picks"]:
        print(f"  {p['id']} {p['status']:<11} ${p['cost_usd']:.4f}  {p['why_picked']}")


if __name__ == "__main__":
    main()
