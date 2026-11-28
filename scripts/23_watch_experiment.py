"""劣化の見張り (gateledger watch) の実験。設計書 §0 の週 5 を、利用枠に合わせて縮めた形 (v1.5)。

開発用の問いから決まった 10 問 (種類で層別・種を固定) を、hozen ask の構成 (agent・採点役つき) で流し、
最初の回 (base) を基準に、ほかの回を gateledger.watch で比べる。テスト用の問いは使わない。

    .venv/bin/python -I scripts/23_watch_experiment.py plan     # 問いを選んで記録し、claude -p の回数を見積もる (LLM なし)
    .venv/bin/python -I scripts/23_watch_experiment.py run      # 回す。止まったら同じ命令で続きから
    .venv/bin/python -I scripts/23_watch_experiment.py report   # 比べた結果を eval/watch_experiment.json に (LLM なし)

回す順は base → 壊した 4 通り → 何も変えない回 (same_1 から)。claude -p は実験全体で 500 回まで (data/watch_exp/
state.json に数を残し、上限で止める)。新しい回は、残りの回数が 1 回分の見込み (終えた回の最大) に足りなければ始めない。
だから上限に近づくと、何も変えない回の数から減る。週の利用の上限 (429) に当たったら、その場で止めて記録を残す。

検索は手元の bge-small の索引 (CPU・0 円) で引く。hozen ask の既定は Titan v2 (Bedrock) だが、2026-11-28 に回した時は
AWS のログインが切れていて (LoginRefreshRequired) 問い文を埋め込めなかった。bge-small の索引は Titan と同じ 4,013 塊から
作った物で、全部の回が同じ索引を使うので、回どうしの比べには効かない。G1 の類似度のしきい値 (0.353) は Titan で
決めた値のままなので、答えの無い問いを G1 で止める働きは本来の構成より弱い。
"""

import argparse
import json
import math
import os
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from gateledger import Judge, Ledger, watch
from gateledger.watch import WatchReport, render_watch

from hozen import DATA, ROOT
from hozen.ask import ANSWER_SYSTEM, RUBRIC, make_pipeline
from hozen.evalset import load_questions
from hozen.llm import CallBudget, ClaudeCLIProvider, RateLimited
from hozen.search import POOL, Index, index_dir, make_embedder
from hozen.testeval import question_row

SEED = 20261128
N_QUESTIONS = 10
CALL_LIMIT = 500
EMBEDDER = "BAAI/bge-small-en-v1.5"  # 手元の埋め込み (上の説明)
SMALL = "claude-haiku-5-5"
OUT = DATA / "watch_exp"
LEDGER = OUT / "runs"
STATE = OUT / "state.json"
QUESTIONS = ROOT / "eval" / "watch_questions.json"
RESULT = ROOT / "eval" / "watch_experiment.json"
# 1 問あたりの claude -p の回数の見込み (種類ごと)。テスト用の本番の main の構成の回数の平均 (問いの中身は使わない)
EST_CALLS = {"A": 10.1, "B": 10.4, "C": 4.0, "D": 4.9}

ARMS: dict[str, dict[str, Any]] = {
    "base": {"what": "何も変えない (基準)"},
    "research_haiku": {"what": "Q3 調査のモデルを Opus 5.5 → Haiku 5.5", "research_model": SMALL},
    "prompt_cut": {"what": "Q4 回答の依頼文を頭から半分の字数で切る", "cut": 0.5},
    "drop_book": {"what": "索引から 1 冊抜く (選んだ問いの正解の頁が一番多い冊)", "drop_book": True},
    "judge_haiku": {"what": "G3 の採点役を Sonnet 5.5 → Haiku 5.5", "judge_model": SMALL},
    **{f"same_{i}": {"what": "何も変えない"} for i in range(1, 6)},
}
NOT_RUN = {
    "chunk_size": "分割の大きさを変えると、塊の切れ目が変わり 4,013 塊を全部埋め込み直す要がある "
    "(今の索引を作った時の実績で Titan v2 約 142 万トークン・$0.037)。問い文の分と合わせると埋め込みの上限 $0.05 に"
    "近く、指示どおりこの壊し方は外した"
}


# ---------------------------------------------------------------- 壊し方の部品


class CutPrompt:
    """Q4 回答の依頼文 (system が ANSWER_SYSTEM の呼び出し) を、頭から share の字数で切って送る。"""

    def __init__(self, inner: Any, share: float) -> None:
        self.inner, self.share = inner, share

    def complete(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        if kwargs.get("system") == ANSWER_SYSTEM:
            text = messages[-1]["content"]
            messages = [*messages[:-1], {**messages[-1], "content": text[: int(len(text) * self.share)]}]
        return self.inner.complete(model, messages, **kwargs)


class WithoutBook(Index):
    """1 冊を抜いた索引 (密ベクトルの検索から、その冊の塊を外す)。調査の道具の検索も同じ口を通る。"""

    def __init__(self, path: Path, embedder: Any, slug: str) -> None:
        super().__init__(path, embedder)
        self.slug = slug
        self.hidden = self.tbl.count_rows(f"slug = '{slug}'")

    def dense(self, query: str, n: int = POOL) -> list[dict]:
        return [r for r in super().dense(query, n + self.hidden) if r["slug"] != self.slug][:n]


# ---------------------------------------------------------------- 問いと記録


def choose(dev: list[dict], n: int, seed: int) -> dict[str, Any]:
    """種類ごとに開発用の数に比べて割り振り (端数は大きい順)、種類の中は種を固定して無作為に選ぶ。"""
    by_type: dict[str, list[str]] = {}
    for q in sorted(dev, key=lambda q: q["id"]):
        by_type.setdefault(q["type"], []).append(q["id"])
    exact = {t: n * len(ids) / len(dev) for t, ids in by_type.items()}
    quota = {t: math.floor(x) for t, x in exact.items()}
    for t in sorted(exact, key=lambda t: quota[t] - exact[t])[: n - sum(quota.values())]:
        quota[t] += 1
    rng = random.Random(seed)
    ids = [i for t in sorted(by_type) for i in sorted(rng.sample(by_type[t], quota[t]))]
    gold = Counter(g["slug"] for q in dev if q["id"] in ids for group in q["gold"] for g in group[:1])
    return {
        "seed": seed,
        "n": n,
        "of_dev": {t: len(v) for t, v in sorted(by_type.items())},
        "quota": quota,
        "ids": ids,
        "drop_book": gold.most_common(1)[0][0],
        "gold_books": dict(gold.most_common()),
    }


def load_state() -> dict[str, Any]:
    return json.loads(STATE.read_text()) if STATE.exists() else {"calls": 0, "stopped": None}


def save_state(state: dict[str, Any]) -> None:
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n")


def arm_rows(arm: str) -> list[dict[str, Any]]:
    path = OUT / "arms" / f"{arm}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def selected() -> tuple[dict[str, Any], list[dict]]:
    if not QUESTIONS.exists():
        raise SystemExit(f"問いを選んでいません ({QUESTIONS})。先に plan")
    pick = json.loads(QUESTIONS.read_text())
    dev = {q["id"]: q for q in load_questions("dev")}
    return pick, [dev[i] for i in pick["ids"]]


def estimate(questions: list[dict]) -> float:
    return sum(EST_CALLS[q["type"]] for q in questions)


# ---------------------------------------------------------------- 回す


def run_arm(
    arm: str, questions: list[dict], pick: dict[str, Any], budget: CallBudget, embedder: Any, ledger: Ledger
) -> None:
    cfg = ARMS[arm]
    index = (
        WithoutBook(index_dir(EMBEDDER), embedder, pick["drop_book"])
        if cfg.get("drop_book")
        else Index(index_dir(EMBEDDER), embedder)
    )
    provider = CutPrompt(budget, cfg["cut"]) if "cut" in cfg else budget
    pipe = make_pipeline(
        "agent",
        index=index,
        provider=provider,
        ledger=ledger,
        judge=Judge(RUBRIC, model=cfg.get("judge_model", "claude-sonnet-5-5")),
        research_model=cfg.get("research_model"),
    )
    path = OUT / "arms" / f"{arm}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    done = {r["id"] for r in arm_rows(arm)}
    for q in questions:
        if q["id"] in done:
            continue
        before = budget.used
        res = pipe.run(q["question"])
        records = [json.loads(line) for line in ledger.path(res.run_id).read_text().splitlines()]
        row = question_row(q, res.output, records, False) | {"run_id": res.run_id, "cli_calls": budget.used - before}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(arm, q["id"], row["status"], f"calls {row['cli_calls']}", f"total {budget.used}", flush=True)


def cmd_run() -> int:
    pick, questions = selected()
    state = load_state()
    state["stopped"] = None
    budget = CallBudget(ClaudeCLIProvider(raw_dir=OUT / "raw"), CALL_LIMIT)
    budget.used = state["calls"]
    embedder = make_embedder(EMBEDDER)
    ledger = Ledger(LEDGER)
    try:
        for arm in ARMS:
            rows = arm_rows(arm)
            if len(rows) == len(questions):
                continue
            if not rows:
                finished = [
                    sum(r["cli_calls"] for r in arm_rows(a)) for a in ARMS if len(arm_rows(a)) == len(questions)
                ]
                need = max(finished) if finished else round(estimate(questions))
                if CALL_LIMIT - budget.used < need:
                    state["stopped"] = {
                        "reason": "cap",
                        "detail": f"残り {CALL_LIMIT - budget.used} 回が 1 回分の見込み "
                        f"{need} 回に足りないので、{arm} から先は回さない",
                    }
                    break
            run_arm(arm, questions, pick, budget, embedder, ledger)
    except RateLimited as e:
        state["stopped"] = {"reason": "429", "detail": str(e)}
    except RuntimeError as e:
        if budget.used < CALL_LIMIT:
            raise
        state["stopped"] = {"reason": "cap", "detail": str(e)}
    finally:
        state["calls"] = budget.used
        save_state(state)
    print(json.dumps(state, ensure_ascii=False))
    return 3 if state["stopped"] and state["stopped"]["reason"] == "429" else 0


# ---------------------------------------------------------------- 比べる


def clopper_pearson(k: int, n: int) -> tuple[float, float]:
    """二項の割合の正確な 95% 区間 (二分法で二項分布の裾を合わせる)。"""

    def tail(p: float, upper: bool) -> float:
        terms = range(k, n + 1) if upper else range(k + 1)
        return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in terms)

    def solve(f: Any) -> float:
        lo, hi = 0.0, 1.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) else (lo, mid)
        return (lo + hi) / 2

    low = 0.0 if k == 0 else solve(lambda p: tail(p, True) < 0.025)
    high = 1.0 if k == n else solve(lambda p: tail(p, False) > 0.025)
    return low, high


def summary_of(rows: list[dict]) -> dict[str, Any]:
    """問いの側の数字 (見張りは見ない・壊し方が中身を変えたかの参考)。"""
    ab = [r["hit3"] for r in rows if r["hit3"] is not None]
    c = [r["c_wrong"] for r in rows if r["c_wrong"] is not None]
    claims = [v for r in rows for v in r["claims"]]
    return {
        "questions": len(rows),
        "cli_calls": sum(r["cli_calls"] for r in rows),
        "status": dict(Counter(r["status"] for r in rows)),
        "hit3_ab": f"{sum(ab):g}/{len(ab)}",
        "c_wrong": f"{sum(c):g}/{len(c)}",
        "claims_fail": f"{sum(v == 'fail' for v in claims)}/{len(claims)}",
        "cost_per_question": round(sum(r["cost_usd"] for r in rows) / len(rows), 4),
    }


def as_json(rep: WatchReport) -> dict[str, Any]:
    def side(s: Any) -> dict[str, Any]:
        return {"value": s.value, "num": s.num, "den": s.den, "runs": s.runs}

    return {
        "suspect": rep.suspect,
        "changes": [{"kind": c.kind, "subject": c.subject, "detail": c.detail} for c in rep.changes],
        "shifts": [
            {
                "metric": s.metric,
                "subject": s.subject,
                "baseline": side(s.baseline),
                "current": side(s.current),
                "diff": s.diff,
                "ci": s.ci,
                "p": s.p,
                "p_holm": s.p_holm,
                "flagged": s.flagged,
            }
            for s in rep.shifts
        ],
        "untested": [f"{s.metric} {s.subject}".strip() for s in rep.untested],
    }


def cmd_report() -> int:
    pick, questions = selected()
    ledger = Ledger(LEDGER)
    full = {a: rows for a in ARMS if len(rows := arm_rows(a)) == len(questions)}
    if "base" not in full:
        raise SystemExit("基準の回 (base) がまだ終わっていません")
    base = [ledger.read(r["run_id"]) for r in full["base"]]
    arms: dict[str, Any] = {}
    for arm, rows in full.items():
        entry: dict[str, Any] = {
            "what": ARMS[arm]["what"],
            "runs": [r["run_id"] for r in rows],
            "questions": summary_of(rows),
        }
        if arm != "base":
            rep = watch(base, [ledger.read(r["run_id"]) for r in rows])
            entry["watch"] = as_json(rep)
            print(f"== {arm}: {ARMS[arm]['what']}\n{render_watch(rep)}")
        arms[arm] = entry
    same = [a for a in arms if a.startswith("same_")]
    broken = [a for a in arms if a not in same and a != "base"]
    alarms = sum(arms[a]["watch"]["suspect"] for a in same)
    caught = sum(arms[a]["watch"]["suspect"] for a in broken)
    state = load_state()
    result = {
        "what": "劣化の見張りの実験 (scripts/23_watch_experiment.py)",
        "selection": pick,
        "budget": {
            "call_limit": CALL_LIMIT,
            "calls_used": state["calls"],
            "stopped": state.get("stopped"),
            "embedder": EMBEDDER,
            "bedrock_usd": 0.0,
        },
        "test": "並べ替え検定 (実行の単位・10,000 回・種 0)・Holm の補正・family-wise α 0.05",
        "false_alarms": {"k": alarms, "n": len(same), "ci95": clopper_pearson(alarms, len(same)) if same else None},
        "detected": {"k": caught, "n": len(broken), "ci95": clopper_pearson(caught, len(broken)) if broken else None},
        "not_run": NOT_RUN,
        "arms": arms,
    }
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"結果: {RESULT}")
    return 0


def cmd_plan() -> int:
    dev = load_questions("dev")
    if QUESTIONS.exists():
        pick = json.loads(QUESTIONS.read_text())
        print(f"問いはもう選んであります ({QUESTIONS})。選び直さない")
    else:
        pick = choose(dev, N_QUESTIONS, SEED)
        QUESTIONS.write_text(json.dumps(pick, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _, questions = selected()
    per_run = estimate(questions)
    broken = [a for a in ARMS if a != "base" and not a.startswith("same_")]
    same = (CALL_LIMIT - per_run * (1 + len(broken))) // per_run
    print(json.dumps({k: pick[k] for k in ("quota", "ids", "drop_book")}, ensure_ascii=False))
    print(
        f"見積り: 1 回 (10 問) で約 {per_run:.0f} 回。base + 壊した {len(broken)} 通りで約 "
        f"{per_run * (1 + len(broken)):.0f} 回、上限 {CALL_LIMIT} 回の残りで何も変えない回は約 {max(0, int(same))} 回"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="劣化の見張りの実験")
    ap.add_argument("cmd", choices=["plan", "run", "report"])
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    return {"plan": cmd_plan, "run": cmd_run, "report": cmd_report}[args.cmd]()


if __name__ == "__main__":
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    sys.exit(main())
