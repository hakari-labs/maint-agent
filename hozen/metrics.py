"""検索の評価の物差し (設計書 §4.6)。

正解 gold は頁の組の列: 組の中はどれか 1 つ当たればよく、組どうしは全部要る (B は症状の頁と手順の頁の 2 組)。
- Recall@k: 上位 k 件で当たった組の割合 (A は 0 か 1、B は 0・0.5・1)
- MRR: どれかの組に初めて当たった順位の逆数
区間は問いの単位で引き直すブートストラップ、比べは同じ問いの対の差 (区間と、符号を入れ替える並べ替え検定)。
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence

Gold = Sequence[Sequence[dict]]


def gold_ranks(hits: Sequence[dict], gold: Gold) -> list[int | None]:
    """組ごとに、初めて当たった順位 (1 始まり)。塊の頁の範囲が正解の頁を含めば当たり。"""
    out: list[int | None] = []
    for group in gold:
        rank = next(
            (
                i
                for i, h in enumerate(hits, 1)
                if any(h["slug"] == g["slug"] and h["page_start"] <= g["page"] <= h["page_end"] for g in group)
            ),
            None,
        )
        out.append(rank)
    return out


def recall_at(ranks: Sequence[int | None], k: int) -> float:
    return sum(r is not None and r <= k for r in ranks) / len(ranks)


def reciprocal_rank(ranks: Sequence[int | None]) -> float:
    found = [r for r in ranks if r is not None]
    return 1 / min(found) if found else 0.0


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def bootstrap_ci(
    values: Sequence[float], n: int = 5000, seed: int = 0, alpha: float = 0.05
) -> tuple[float, float, float]:
    """平均と、問いを引き直すブートストラップの百分位の区間 (既定 95%)。"""
    rng = random.Random(seed)
    m = len(values)
    stats = sorted(mean([values[rng.randrange(m)] for _ in range(m)]) for _ in range(n))
    return mean(values), stats[int(n * alpha / 2)], stats[int(n * (1 - alpha / 2)) - 1]


def cluster_bootstrap_ci[T](
    groups: Sequence[Sequence[T]],
    stat: Callable[[list[T]], float | None],
    n: int = 5000,
    seed: int = 0,
    alpha: float = 0.05,
) -> tuple[float, float] | None:
    """束 (問い) の単位で引き直すブートストラップの百分位の区間 (既定 95%)。κ のように平均でない物差し用。

    stat は、引き直した束をつないだ列から 1 つの数を出す。出せない回 (None) は捨て、半分以上で出せなければ区間を出さない。
    同じ問いの主張どうしは似るので、主張の単位で引き直した区間より広く出るのが普通。"""
    rng = random.Random(seed)
    m = len(groups)
    stats = []
    for _ in range(n):
        value = stat([x for _ in range(m) for x in groups[rng.randrange(m)]])
        if value is not None:
            stats.append(value)
    if len(stats) < n // 2:
        return None
    stats.sort()
    return stats[int(len(stats) * alpha / 2)], stats[int(len(stats) * (1 - alpha / 2)) - 1]


def paired_test(a: Sequence[float], b: Sequence[float], n: int = 5000, seed: int = 0) -> dict:
    """同じ問いの対の差 a - b。平均の差・ブートストラップの 95% 区間・符号を入れ替える並べ替え検定の両側 p 値。"""
    d = [x - y for x, y in zip(a, b, strict=True)]
    diff, lo, hi = bootstrap_ci(d, n, seed)
    rng = random.Random(seed + 1)
    obs = abs(sum(d))
    extreme = sum(abs(sum(x if rng.random() < 0.5 else -x for x in d)) >= obs - 1e-12 for _ in range(n))
    return {"diff": diff, "lo": lo, "hi": hi, "p": (extreme + 1) / (n + 1), "n": len(d)}


def holm(pvalues: Sequence[float], alpha: float = 0.05) -> list[dict]:
    """Holm の補正 (同じ入力の順で返す)。小さい p から (m − 順位 + 1) 倍して、前より小さくならないようにする。
    p_holm が alpha 以下なら、比べた全部の中で誤って「言える」と言う確率を alpha に抑えたうえで言える。"""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    out: list[dict] = [{} for _ in range(m)]
    run = 0.0
    for rank, i in enumerate(order):
        run = max(run, min(1.0, (m - rank) * pvalues[i]))
        out[i] = {"p": pvalues[i], "p_holm": run, "significant": run <= alpha}
    return out
