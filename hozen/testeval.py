"""テスト用の評価を 1 回だけ回す (設計書 §4.5〜§4.8)。台本は scripts/19_test_eval.py。

流れ: freeze (開発用で決めた構成 eval/test_config.toml と、答えを変えうるファイルの指紋を eval/test_freeze.json へ)
→ run (テスト用の問いを構成ごとに 1 回だけ流す・結果は eval/test_runs/<構成>/)
→ report (eval/test_report.md。数字の欄が空の雛形は eval/test_report_template.md)。

数字を汚さないための決まり (これだけは止める):
- 凍結した指紋と今の指紋が違えば回さない (テスト用を見た後に構成やコードを直して回し直させない)。
- 回し終えた構成は二度と回さない。途中で落ちた時は、同じ指紋・同じ問いのまま、残りの問いだけを続きから流す。
- どれかの構成を回し始めた後は、凍結し直せない。
- 本番は、テスト用の問いが全部確認済み (人の `human_checked` か、別の 2 つのモデルの合議の `panel_checked`) で、
  採点役の校正が台帳にある時だけ始める。合議の確認と合議のラベルの校正は人の物ではないので、レポートにそう出す。
- 比べの構成 (main 以外) は、回す前に種を固定して層別に無作為に選んだ問い (compare_sample) だけに流す。
  選んだ一覧は凍結の指紋に入り、選び直せない (sample は一覧があれば止める)。
開発用の問いを代わりに流す確かめ (stand_in) は data/test_standin/ に書き、上の記録には触らない。
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import gateledger
from gateledger import MIN_KAPPA, MIN_LABELS, Judge, Ledger, Provider, Rubric
from gateledger.records import fingerprint

from . import DATA, ROOT
from .ask import PRICES, make_pipeline
from .corpus import CATALOG
from .metrics import bootstrap_ci, gold_ranks, holm, paired_test, recall_at
from .search import Index, index_dir
from .workorders import SOURCE as WORK_ORDERS

Row = dict[str, Any]

CONFIG = ROOT / "eval" / "test_config.toml"
FREEZE = ROOT / "eval" / "test_freeze.json"
RUNS = ROOT / "eval" / "test_runs"
STAND_IN = DATA / "test_standin"
REPORT = ROOT / "eval" / "test_report.md"
TEMPLATE = ROOT / "eval" / "test_report_template.md"
LEDGER = DATA / "runs"  # 採点役の校正もここにあるので、テスト用の実行も同じ台帳に書く
CODE = [
    ROOT / "hozen" / f"{m}.py"
    for m in ("__init__", "ask", "corpus", "gates", "llm", "research", "search", "workorders")
]
SKEWED_BOOK = "TM 9-6115-671-14"  # 故障探求の頁の 47% を持つ冊 (設計書 §4.5)。除いた値も並べる
ACTIONS = {  # MaintIE の処置の名前 → 回答に出うる言い方 (英語の名前か日本語)
    "Replace": ("replace", "交換", "取り替え", "取替"),
    "Repair": ("repair", "修理"),
    "Inspect": ("inspect", "点検", "検査"),
    "Service": ("service", "整備", "給油"),
    "Diagnose": ("diagnose", "診断"),
    "Calibrate": ("calibrat", "校正"),
    "Adjust": ("adjust", "調整"),
}


# ---- 構成と指紋 ----


def load_config(path: Path = CONFIG) -> dict[str, Any]:
    cfg: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    if cfg["main"] not in cfg["configs"]:
        raise ValueError(f"{path}: main = {cfg['main']!r} が configs にありません")
    for name, c in cfg["configs"].items():
        if c["form"] not in ("agent", "rag"):
            raise ValueError(f"{path}: configs.{name}.form は agent か rag ({c['form']!r})")
    return cfg


def _sha(paths: Iterable[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()


def fingerprint_parts(config: Path = CONFIG) -> dict[str, str]:
    """答えを変えうる物の指紋。構成・コード (hozen と gateledger)・基準の版・料金表・索引・冊の一覧・作業記録・比べの問い。"""
    cfg = load_config(config)
    sample = ROOT / cfg["compare_sample"] if cfg.get("compare_sample") else None
    library = sorted(Path(gateledger.__file__).parent.rglob("*.py")) + sorted(
        Path(gateledger.__file__).parent.rglob("*.toml")
    )
    return {
        "config": _sha([config]),
        "code": _sha(CODE),
        "gateledger": f"{gateledger.__version__} " + _sha(library),
        "rubric": Rubric.load(ROOT / cfg["rubric"]).id,
        "prices": _sha([PRICES]),
        "index": _sha([index_dir(cfg["embedder"]) / "meta.json"]),
        "catalog": _sha([CATALOG]),
        "work_orders": _sha([WORK_ORDERS]),
    } | ({"compare_sample": _sha([sample]) if sample.exists() else "なし"} if sample else {})


def _git(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def started_runs(runs: Path = RUNS) -> list[str]:
    return sorted(p.parent.name for p in runs.glob("*/run.json"))


def freeze(config: Path = CONFIG, out: Path = FREEZE, runs: Path = RUNS) -> dict[str, Any]:
    """今の構成を凍結する。テスト用をどれか回し始めた後は止める。"""
    if started := started_runs(runs):
        raise SystemExit(f"テスト用を回し始めた構成があるので、凍結し直せません: {', '.join(started)}")
    parts = fingerprint_parts(config)
    record = {
        "fingerprint": fingerprint(parts),
        "parts": parts,
        "frozen_at": _now(),
        "git_commit": _git("rev-parse", "HEAD"),
        "uncommitted": _git(
            "status", "--porcelain", "--", "eval/test_config.toml", "hozen", "rubrics", "prices"
        ).splitlines(),
    }
    out.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return record


def check_frozen(config: Path = CONFIG, frozen: Path = FREEZE) -> str:
    """凍結の指紋と今の指紋が同じなら、その指紋を返す。違えば、違う部分の名前を言って止める。"""
    if not frozen.exists():
        raise SystemExit(f"まだ凍結していません ({frozen})。先に scripts/19_test_eval.py freeze")
    record = json.loads(frozen.read_text(encoding="utf-8"))
    now = fingerprint_parts(config)
    if changed := [k for k in now if record["parts"].get(k) != now[k]]:
        raise SystemExit(
            f"凍結の後に変わった物があります: {', '.join(changed)}。テスト用を回す前なら freeze で凍結し直す"
        )
    return str(record["fingerprint"])


CHECKED = ("human_checked", "panel_checked")  # 人の確認か、別の 2 つのモデルの合議の確認 (hozen.review.panel)


def readiness_problems(questions: Sequence[Row], ledger: Ledger, rubric_id: str, judge_model: str) -> list[str]:
    """本番を始めてよいか。確認 (人か合議) が残る問いと、採点役の校正の有無。"""
    problems = []
    unchecked = [q["id"] for q in questions if q.get("review_status") not in CHECKED]
    if unchecked:
        problems.append(f"確認 (人か合議) が済んでいない問いが {len(unchecked)} 問 (例 {', '.join(unchecked[:5])})")
    if ledger.calibration(rubric_id, judge_model) is None:
        problems.append(f"採点役 {judge_model} × {rubric_id} の校正が台帳 {ledger.calibrations_path} に無い")
    return problems


def make_sample(questions: Sequence[Row], n: int, seed: int) -> dict[str, Any]:
    """比べの問いを種類で層別に無作為に n 問選ぶ (種類ごとの数は割合に比例・端数は大きい順に 1 問ずつ)。

    ids は混ぜた順で、main の流す順 (main_order) は、選んだ問いを先に、残りを同じ種で混ぜた順にする。CLI の回数の
    上限で途中で止まっても、比べの対が残り、流し終えた問いが種類で偏らないようにするため。テスト用の答えや数字は見ない。
    """
    rng = random.Random(seed)
    types = sorted({q["type"] for q in questions})
    by_type = {t: sorted(q["id"] for q in questions if q["type"] == t) for t in types}
    quota = {t: n * len(by_type[t]) / len(questions) for t in types}
    take = {t: math.floor(quota[t]) for t in types}
    for t in sorted(types, key=lambda t: (-(quota[t] - take[t]), t))[: n - sum(take.values())]:
        take[t] += 1
    ids = [i for t in types for i in sorted(rng.sample(by_type[t], take[t]))]
    rest = [q["id"] for q in questions if q["id"] not in set(ids)]
    rng.shuffle(ids)  # 流す順も混ぜる (途中で止まっても、流し終えた分が種類で偏らない)
    rng.shuffle(rest)
    return {
        "how": f"種類で層別・種類ごとの数は割合に比例 (端数は大きい順)・random.Random({seed}) で種類ごとに無作為に選んだ",
        "seed": seed,
        "n": n,
        "population": len(questions),
        "by_type": take,
        "ids": ids,
        "main_order": ids + rest,
    }


def order_by(questions: Sequence[Row], ids: Sequence[str]) -> list[Row]:
    by_id = {q["id"]: q for q in questions}
    if missing := [i for i in ids if i not in by_id]:
        raise SystemExit(f"比べの一覧の問いが、流す問いにありません: {missing[:5]}")
    return [by_id[i] for i in ids]


# ---- 回す ----


def run_config(
    name: str,
    cfg: dict[str, Any],
    questions: Sequence[Row],
    out_dir: Path,
    provider: Provider,
    *,
    config_fp: str,
    ledger: Ledger,
    index: Index,
    overlap: set[str],
) -> list[Row]:
    """1 つの構成でテスト用 (か、その代わり) を 1 回だけ流す。終わった構成は止め、途中の構成は続きから。"""
    d = out_dir / name
    state_path, rows_path = d / "run.json", d / "rows.jsonl"
    settings = cfg["configs"][name]
    questions_fp = fingerprint([{k: q[k] for k in ("id", "question", "gold", "gold_agg") if k in q} for q in questions])
    rubric = Rubric.load(ROOT / cfg["rubric"])
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("finished_at"):
            raise SystemExit(f"構成 {name} はもう回しました ({state['finished_at']})。テスト用は 1 構成 1 回だけ")
        if (state["config_fp"], state["questions_fp"]) != (config_fp, questions_fp):
            raise SystemExit(f"構成 {name} の途中の記録と、凍結の指紋か問いが違います。続きからは回せません ({d})")
    else:
        cal = ledger.calibration(rubric.id, cfg["judge_model"])
        state = {
            "config": name,
            "settings": settings,
            "config_fp": config_fp,
            "questions_fp": questions_fp,
            "n": len(questions),
            "started_at": _now(),
            "finished_at": None,
            "calibration": None
            if cal is None
            else {
                "kappa": cal.kappa,
                "n": cal.n,
                "at": cal.ts,
                "shortfall": _shortfall(cal.kappa, cal.n),
                "source": cal.source,
            },
        }
        d.mkdir(parents=True, exist_ok=True)
        _write_json(state_path, state)
    rows = _read_jsonl(rows_path)
    done = {r["id"] for r in rows}
    pipe = make_pipeline(
        settings["form"],
        index=index,
        provider=provider,
        ledger=ledger,
        judge=Judge(rubric, model=cfg["judge_model"]),
        q1_model=settings["q1_model"],
        answer_model=settings["answer_model"],
        top_k=cfg["top_k"],
        g3_on_fail=cfg["g3_on_fail"],
    )
    for q in questions:
        if q["id"] in done:
            continue
        res = pipe.run(q["question"])
        records = _read_jsonl(ledger.path(res.run_id))
        row = question_row(q, res.output, records, q["id"] in overlap) | {"run_id": res.run_id}
        rows.append(row)
        with rows_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(name, q["id"], row["status"], f"${row['cost_usd']:.4f}", f"{row['seconds']:.0f}s", flush=True)
    state["finished_at"] = _now()
    _write_json(state_path, state)
    return rows


def question_row(q: Row, out: Row, records: Sequence[Row], overlap: bool) -> Row:
    """1 問の結果を、指標に要る値だけの 1 行にする (実行の記録 records は gateledger の台帳の 1 実行分)。"""
    q4 = [r for r in records if r["type"] == "gate" and r["stage"] == "Q4_answer"]
    last = max((r["attempt"] for r in q4), default=1)
    g2 = {r["attempt"]: r for r in q4 if r["gate"] == "G2_quotes"}
    failed_first = 1 in g2 and g2[1]["verdict"] == "fail"
    judged = [r for r in q4 if r["gate"].startswith("G3_supported_") and r["attempt"] == last and r.get("judge")]
    calls = [r for r in records if r["type"] == "call"]
    ts = [datetime.fromisoformat(r["ts"]) for r in records if r["type"] in ("run_start", "run_end")]
    causes = out["causes"]
    row: Row = {
        "id": q["id"],
        "type": q["type"],
        "subtype": q.get("subtype"),
        "lang": q["lang"],
        "style": q["style"],
        "tm": q.get("tm"),
        "overlap": overlap,
        "status": out["status"],
        "causes": len(causes),
        "dropped": len(out["dropped"]),
        "quotes_before_g2": out["quotes_before_g2"],
        "g2_bad_first": sum(1 for f in g2[1]["findings"] if isinstance(f, dict) and "quote" in f) if 1 in g2 else 0,
        "g2_failed_first": failed_first,
        "g2_fixed": (2 in g2 and g2[2]["verdict"] == "pass") if failed_first else None,
        "claims": [r["verdict"] for r in judged],
        "hit3": None,
        "recall": None,
        "c_wrong": None,
        "d_match": None,
        "d_replace": None,
        "cost_usd": sum(c["cost_usd"] or 0.0 for c in calls),
        "extra_usd": sum(c["cost_usd"] or 0.0 for c in calls if c["reason"] in ("repair", "rejudge")),
        "seconds": (ts[-1] - ts[0]).total_seconds() if len(ts) == 2 else None,
        "claude_calls": sum(1 for c in calls if c["model_served"].startswith("claude")),
        "answer": [{"cause": c["cause"], "pages": [f"{e['tm']} p{e['page']}" for e in c["evidence"]]} for c in causes],
    }
    if q["type"] in ("A", "B"):
        cited = {(str(e["source_id"]).split(":")[0], e["page"]) for c in causes[:3] for e in c["evidence"]}
        row["hit3"] = float(all(any((g["slug"], g["page"]) in cited for g in group) for group in q["gold"]))
        row["recall"] = recall_at(gold_ranks(out["retrieved"], q["gold"]), len(out["retrieved"]))
    elif q["type"] == "C":
        row["c_wrong"] = float(out["status"] == "answered")
    elif q["type"] == "D":
        top = set(q["gold_agg"]["top"])
        named = [str(c["past_cases"]["most_common_action"]).lower() for c in causes if c.get("past_cases")]
        row["d_match"] = float(bool(named) and any(w in named[0] for a in top for w in ACTIONS.get(a, (a.lower(),))))
        row["d_replace"] = float("Replace" in top)  # 素朴な答え「交換」を言った時に当たるか
    return row


# ---- 数える ----


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    value: Callable[[Row], float | None]  # この問いの値 (割合の時は分子)。None はこの問いを数えない
    denom: Callable[[Row], float] | None = None  # 割合を「分子の和 ÷ 分母の和」で出す時の分母
    target: str = ""
    judge: bool = False  # 採点役の判定から出す (校正が線に届かなければ「参考」・合議の校正なら「推定」)
    money: bool = False
    secs: bool = False


def _claims(r: Row) -> float | None:
    return float(sum(v == "fail" for v in r["claims"])) if r["claims"] else None


METRICS = [
    Metric(
        "fabricated",
        "引用のでっち上げ率 (照合の前・引用の単位)",
        lambda r: float(r["g2_bad_first"]) if r["quotes_before_g2"] else None,
        lambda r: r["quotes_before_g2"],
        "測って出す (照合の後は作りの上で 0%)",
    ),
    Metric(
        "repaired",
        "　うち 1 回の直しで戻った回答の割合",
        lambda r: None if r["g2_fixed"] is None else float(r["g2_fixed"]),
    ),
    Metric(
        "dropped",
        "　落とした候補の割合",
        lambda r: float(r["dropped"]) if r["causes"] + r["dropped"] else None,
        lambda r: r["causes"] + r["dropped"],
    ),
    Metric("c_wrong", "答えの無い問いへの誤答率 (C)", lambda r: r["c_wrong"], target="10% 以下"),
    Metric("unsupported_claims", "支えの無い主張の率", _claims, lambda r: len(r["claims"]), "5% 以下", judge=True),
    Metric(
        "unsupported_answers",
        "支えの無い主張を含む回答の率",
        lambda r: float("fail" in r["claims"]) if r["claims"] else None,
        target="15% 以下",
        judge=True,
    ),
    Metric(
        "hit3", "正解の頁を上位 3 候補が引いた率 (A・B)", lambda r: r["hit3"], target="参考: 原因の再現率@3 は 80% 以上"
    ),
    Metric("recall", "検索の Recall@8 (A・B)", lambda r: r["recall"], target="90% 以上"),
    Metric("d_match", "作業記録の最多の処置の一致 (D)", lambda r: r["d_match"]),
    Metric("d_replace", "　素朴な答え「交換」で当たる率 (D)", lambda r: r["d_replace"]),
    Metric("cost", "1 問の費用 (平均)", lambda r: r["cost_usd"], target="測って決める", money=True),
    Metric("seconds", "1 問の時間 (平均・壁時計)", lambda r: r["seconds"], target="測って出す", secs=True),
    Metric("extra", "やり直しの費用の割合", lambda r: r["extra_usd"], lambda r: r["cost_usd"] or 0.0, "測って出す"),
]
BY_KEY = {m.key: m for m in METRICS}


@dataclass(frozen=True)
class Estimate:
    value: float
    lo: float
    hi: float
    n: int  # 数えた問いの数


def estimate(metric: Metric, rows: Sequence[Row], rounds: int = 5000, seed: int = 0) -> Estimate | None:
    """値と 95% 区間 (問いの単位で引き直すブートストラップ)。割合は分子の和 ÷ 分母の和を引き直すたびに出す。"""
    pairs = [(v, metric.denom(r) if metric.denom else 1.0) for r in rows if (v := metric.value(r)) is not None]
    pairs = [(v, d) for v, d in pairs if d > 0]
    if not pairs:
        return None
    if metric.denom is None:
        value, lo, hi = bootstrap_ci([v for v, _ in pairs], rounds, seed)
        return Estimate(value, lo, hi, len(pairs))
    rng = random.Random(seed)
    m = len(pairs)
    stats = []
    for _ in range(rounds):
        pick = [pairs[rng.randrange(m)] for _ in range(m)]
        stats.append(sum(v for v, _ in pick) / sum(d for _, d in pick))
    stats.sort()
    return Estimate(
        sum(v for v, _ in pairs) / sum(d for _, d in pairs),
        stats[int(rounds * 0.025)],
        stats[int(rounds * 0.975) - 1],
        m,
    )


def percentile(values: Sequence[float], p: float) -> float | None:
    """最も近い順位の百分位 (p は 0〜1)。"""
    xs = sorted(values)
    return xs[max(0, math.ceil(p * len(xs)) - 1)] if xs else None


COMPARED = ("hit3", "c_wrong", "unsupported_answers", "cost", "seconds")


def compare(base: Sequence[Row], other: Sequence[Row]) -> list[dict[str, Any]]:
    """同じ問いの対の差 (other − base)。指標ごとに、両方で数えた問いだけを使う。B の当たりは別の行にも出す。"""
    by_id = {r["id"]: r for r in other}
    out = []
    for key, label, keep in [(k, BY_KEY[k].label, lambda r: True) for k in COMPARED] + [
        ("hit3", "正解の頁を上位 3 候補が引いた率 (B だけ)", lambda r: r["type"] == "B")
    ]:
        metric = BY_KEY[key]
        a, b = [], []
        for r in base:
            o = by_id.get(r["id"])
            if o is None or not keep(r):
                continue
            x, y = metric.value(r), metric.value(o)
            if x is not None and y is not None:
                a.append(x)
                b.append(y)
        out.append({"key": key, "label": label, **(paired_test(b, a) if a else {"n": 0})})
    return out


# ---- レポート ----


def _fmt(metric: Metric, e: Estimate | None) -> str:
    if e is None:
        return ""
    if metric.money:
        return f"${e.value:.4f} [{e.lo:.4f}, {e.hi:.4f}]"
    if metric.secs:
        return f"{e.value:.0f} 秒 [{e.lo:.0f}, {e.hi:.0f}]"
    return f"{e.value:.1%} [{e.lo:.1%}, {e.hi:.1%}]"


def _shortfall(kappa: float | None, n: int) -> str | None:
    """止める権限の線 (gateledger の MIN_KAPPA・MIN_LABELS) に届かない理由を日本語で。届いていれば None。"""
    if kappa is None:
        return f"κ を出せない ({n} 件で、どちらかの判定が全部同じ)"
    if kappa < MIN_KAPPA:
        return f"κ {kappa:.2f} が {MIN_KAPPA} 未満 ({n} 件)"
    if n < MIN_LABELS:
        return f"件数 {n} が {MIN_LABELS} 未満 (κ {kappa:.2f})"
    return None


def _label(metric: Metric, calibration: dict[str, Any] | None, ran: bool) -> str:
    """採点役から出す指標の見出し (回す前の雛形には付けない)。校正が線に届いていなければ「参考」、
    線に届いていても合議のラベルだけの校正なら「推定」と付ける (人との一致は測っていないため)。"""
    if not metric.judge or not ran:
        return metric.label
    if calibration is None:
        return metric.label + " (参考: 採点役は未校正)"
    if calibration.get("shortfall"):
        return metric.label + f" (参考: {calibration['shortfall']})"
    if calibration.get("source") == "model_panel":
        return metric.label + f" (採点役 (合議の校正・κ {calibration['kappa']:.2f}) による推定)"
    return metric.label


def _table(header: Sequence[str], body: Iterable[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(row) + " |" for row in body]


def render_report(
    cfg: dict[str, Any],
    runs: dict[str, tuple[Row, list[Row]] | None],
    *,
    freeze_fp: str = "",
    title: str = "テスト用の評価レポート",
    excluded: Sequence[Row] = (),
    sample: dict[str, Any] | None = None,
) -> str:
    """runs は構成の名前 → (run.json, 行の列)。回していない構成は None で、その欄は空になる (雛形)。

    excluded は合議が「正解の資料と合っていない」として流さなかった問い (id・type)、
    sample は比べの問いの一覧 (make_sample の結果)。どちらもレポートに書くだけで、数え方は変えない。
    """
    main = cfg["main"]
    state, rows = runs.get(main) or ({}, [])
    cal = state.get("calibration")
    excl_overlap = [r for r in rows if not r["overlap"]]
    n_overlap = len(rows) - len(excl_overlap)
    excl_book = [r for r in rows if r["tm"] != SKEWED_BOOK]
    head = [
        f"# {title}",
        "",
        "設計書 §4.6 の指標を、凍結した構成でテスト用の問いに 1 回だけ流して出した値。区間は問いの単位で引き直すブートストラップの 95%。",
        "割合のうち「引用の単位」「主張の単位」の物は、分子と分母の和の比を、問いを引き直すたびに出した。",
        "",
        _kv("凍結の指紋", freeze_fp or state.get("config_fp", "")),
        _kv("問いの指紋・数", f"{state.get('questions_fp', '')} {state.get('n', '')}".strip()),
        _kv("回した期間", f"{state.get('started_at', '')} 〜 {state.get('finished_at') or ''}".strip(" 〜")),
        _kv("採点役の校正 (回した時点)", _calibration_text(cal) if state else ""),
        _kv(
            "claude -p の呼び出し (全構成・答えを残した問いの分)",
            str(sum(r["claude_calls"] for v in runs.values() if v for r in v[1])) if rows else "",
        ),
    ]
    if excluded:
        head += [
            _kv(
                "流さなかった問い",
                f"{len(excluded)} 問 ({', '.join(q['id'] for q in excluded)})。テスト用の問いの確認は人でなく、"
                "別の 2 つの LLM の合議 (panel_checked) で、合議が「正解の資料と合っていない」とした問い。"
                "見出しはこれを除いた数字で、除く前の全問の数字はこの問いを流していないので出せない",
            )
        ]
    head += [
        "",
        f"## 1. 見出しの数字 (構成 `{main}`)",
        "",
    ]
    body = []
    for m in METRICS:
        e = estimate(m, rows) if rows else None
        body.append(
            [
                _label(m, cal, bool(rows)),
                _fmt(m, e),
                str(e.n) if e else "",
                _fmt(m, estimate(m, excl_overlap)) if rows else "",
                _fmt(m, estimate(m, excl_book)) if rows else "",
                m.target,
            ]
        )
    lines = head + _table(
        [
            "指標",
            "値 [95% 区間]",
            "問い",
            f"開発用と重なる問い ({n_overlap if rows else 14} 問) を除く",
            f"{SKEWED_BOOK} を除く",
            "目標",
        ],
        body,
    )
    secs = [r["seconds"] for r in rows if r["seconds"] is not None]
    costs = [r["cost_usd"] for r in rows]
    lines += [
        "",
        _table_inline(
            "1 問の費用・時間",
            [
                ("費用 p50 / p95", _pair(percentile(costs, 0.5), percentile(costs, 0.95), "${:.4f}")),
                ("時間 p50 / p95 (壁時計)", _pair(percentile(secs, 0.5), percentile(secs, 0.95), "{:.0f} 秒")),
            ],
        ),
    ]
    lines += ["", "## 2. 種類ごと", ""]
    cols = ["hit3", "recall", "fabricated", "unsupported_answers", "c_wrong", "d_match", "cost"]
    lines += _breakdown("種類", cols, [(t, [r for r in rows if r["type"] == t] if rows else None) for t in "ABCD"])
    lines += [
        "",
        "## 3. 冊ごと",
        "",
        "答えの無い問い (C の索引に無い設備) と作業記録の問い (D) は冊を持たないので「(冊なし)」にまとめる。",
        "",
    ]
    books = sorted({r["tm"] or "(冊なし)" for r in rows})
    groups: list[tuple[str, list[Row] | None]] = [(b, [r for r in rows if (r["tm"] or "(冊なし)") == b]) for b in books]
    lines += _breakdown("冊", ["hit3", "recall", "fabricated", "unsupported_claims", "cost"], groups or [("", None)])
    lines += [
        "",
        "## 4. 比べ (設計書 §4.8)",
        "",
        f"同じ問いの対の差 (各構成 − `{main}`)。区間はブートストラップの 95%、p は符号を入れ替える並べ替え検定の両側。",
        "「言える」は Holm の補正の後の p が 0.05 以下 (この表の比べ全部で、誤って言う確率を 5% に抑える)。",
    ]
    if sample:
        by_type = ", ".join(f"{t} {k}" for t, k in sample["by_type"].items())
        lines.append(
            f"比べの構成は、回す前に選んだ {sample['n']} 問 ({sample['population']} 問から・{sample['how']}・"
            f"種類ごとに {by_type}) だけに流した (一覧 `{cfg.get('compare_sample', '')}`)。`{main}` もこの問いの上で対にした。"
        )
    lines += [""]
    names = list(cfg["configs"])
    setups = [
        (f"{n} ({c['form']}・{c['answer_model']})", run[1] if (run := runs.get(n)) else None)
        for n, c in cfg["configs"].items()
    ]
    if sample and rows:
        picked = set(sample["ids"])
        c = cfg["configs"][main]
        setups.insert(
            1, (f"{main} の比べの問いだけ ({c['form']}・{c['answer_model']})", [r for r in rows if r["id"] in picked])
        )
    lines += _breakdown("構成 (形・調査と回答のモデル)", list(COMPARED), setups)
    diffs: list[tuple[str, dict[str, Any]]] = []
    for n in names:
        other = runs.get(n)
        if n != main and other and rows:
            diffs += [(f"{n} − {main}", d) for d in compare(rows, other[1])]
    tested = [d for _, d in diffs if d["n"]]
    for d, h in zip(tested, holm([d["p"] for d in tested]), strict=True):
        d |= h
    body = [_diff_row(n, d) for n, d in diffs] or [[f"{n} − {main}"] + [""] * 6 for n in names if n != main]
    lines += [""] + _table(["比べ", "指標", "差 [95% 区間]", "問い", "p", "p (Holm)", "言えるか"], body)
    lines += [
        "",
        "## 5. 届かなかった数字・効かなかった工夫・気付いた事 (人が書く)",
        "",
        "-",
        "",
        "## 6. 再現",
        "",
        "- 構成: `eval/test_config.toml` (凍結の記録 `eval/test_freeze.json`)。台本: `scripts/19_test_eval.py`。",
        "- 1 問ずつの結果: `eval/test_runs/<構成>/rows.jsonl` (実行の記録 `data/runs/<run_id>.jsonl` の id つき)。",
        "- 金額は Bedrock global の単価で計算した値。LLM は claude -p で呼んだので、実際の支払いは問い文の埋め込みだけ。",
        "- 原因の再現率@3 (採点役が同じ原因かを判定する) は、その基準をまだ作っていないので、正解の頁を引いたかで代えた。",
        "",
    ]
    return "\n".join(lines)


def _breakdown(name: str, keys: Sequence[str], groups: Sequence[tuple[str, list[Row] | None]]) -> list[str]:
    """群ごとの表。群の行の列が None (まだ回していない) なら、数字の欄を空にする (雛形)。"""
    header = [name, "問い"] + [BY_KEY[k].label.strip("　") for k in keys]
    body = [
        [g, str(len(sub))] + [_fmt(BY_KEY[k], estimate(BY_KEY[k], sub)) for k in keys]
        if sub is not None
        else [g] + [""] * (len(keys) + 1)
        for g, sub in groups
    ]
    return _table(header, body)


def _kv(key: str, value: str) -> str:
    return f"- {key}: {value}"


def _calibration_text(cal: dict[str, Any] | None) -> str:
    if cal is None:
        return "なし (採点役の指標は参考)"
    kappa = "出せない" if cal["kappa"] is None else f"{cal['kappa']:.2f}"
    if cal.get("source") == "model_panel":
        shortfall = "・" + cal["shortfall"] if cal.get("shortfall") else ""
        return (
            f"**model_panel の校正** (ラベルは人でなく別のモデルが付けた物)・κ {kappa}・{cal['n']} 件・"
            f"止める権限なし (人のラベルでない校正には与えない{shortfall}・G3 は記録だけ)"
        )
    power = "止める権限あり" if not cal.get("shortfall") else f"止める権限なし ({cal['shortfall']})"
    return f"人のラベルの校正・κ {kappa}・{cal['n']} 件・{power}"


def _pair(a: float | None, b: float | None, fmt: str) -> str:
    return "" if a is None or b is None else f"{fmt.format(a)} / {fmt.format(b)}"


def _table_inline(title: str, items: Sequence[tuple[str, str]]) -> str:
    return "\n".join(_table([title, "値"], [list(i) for i in items]))


def _diff_row(name: str, d: dict[str, Any]) -> list[str]:
    if not d["n"]:
        return [name, d["label"], "", "0", "", "", ""]
    money, secs = BY_KEY[d["key"]].money, BY_KEY[d["key"]].secs

    def f(x: float) -> str:
        return f"{x:+.4f}" if money else f"{x:+.0f} 秒" if secs else f"{x * 100:+.1f} pt"

    return [
        name,
        d["label"],
        f"{f(d['diff'])} [{f(d['lo'])}, {f(d['hi'])}]",
        str(d["n"]),
        f"{d['p']:.3f}",
        f"{d['p_holm']:.3f}",
        "言える" if d["significant"] else "言えない",
    ]


def load_runs(cfg: dict[str, Any], out_dir: Path = RUNS) -> dict[str, tuple[Row, list[Row]] | None]:
    runs: dict[str, tuple[Row, list[Row]] | None] = {}
    for name in cfg["configs"]:
        state_path = out_dir / name / "run.json"
        runs[name] = (
            (json.loads(state_path.read_text(encoding="utf-8")), _read_jsonl(out_dir / name / "rows.jsonl"))
            if state_path.exists()
            else None
        )
    return runs


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read_jsonl(path: Path) -> list[Row]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
