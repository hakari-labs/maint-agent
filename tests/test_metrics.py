from hozen.metrics import (
    bootstrap_ci,
    gold_ranks,
    holm,
    paired_test,
    recall_at,
    reciprocal_rank,
)


def hit(slug, a, b=None):
    return {"slug": slug, "page_start": a, "page_end": b or a}


def test_組の中はどれか1つ_組どうしは全部要る():
    hits = [hit("x", 1), hit("y", 10, 12), hit("y", 40)]
    gold = [[{"slug": "y", "page": 11}, {"slug": "y", "page": 99}], [{"slug": "y", "page": 40}]]
    ranks = gold_ranks(hits, gold)
    assert ranks == [2, 3]
    assert recall_at(ranks, 2) == 0.5 and recall_at(ranks, 3) == 1.0
    assert reciprocal_rank(ranks) == 0.5
    assert gold_ranks(hits, [[{"slug": "x", "page": 2}]]) == [None]
    assert reciprocal_rank([None]) == 0.0


def test_区間は平均を挟み_差の無い対はpが大きい():
    m, lo, hi = bootstrap_ci([0, 1] * 20)
    assert lo < m == 0.5 < hi
    same = paired_test([1, 0, 1, 0] * 10, [1, 0, 1, 0] * 10)
    assert same["diff"] == 0 and same["p"] > 0.5
    better = paired_test([1] * 30, [0] * 30)
    assert better["lo"] == 1 and better["p"] < 0.01


def test_holmは小さいpから補正し_前より小さくならない():
    res = holm([0.01, 0.04, 0.03, 0.005])
    assert [round(r["p_holm"], 3) for r in res] == [0.03, 0.06, 0.06, 0.02]
    assert [r["significant"] for r in res] == [True, False, False, True]
