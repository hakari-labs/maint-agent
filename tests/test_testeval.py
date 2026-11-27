import json

import pytest
from gateledger import FakeProvider, Ledger
from test_ask import HashEmbedder, answer, reply

from hozen import testeval
from hozen.search import Index, build_index
from hozen.testeval import BY_KEY, estimate, render_report, run_config

SLUG = "gov_lps37164"


def chunk(page, text):
    return {
        "id": f"{SLUG}:{page}:0",
        "slug": SLUG,
        "tm": "TM 9-6115-671-14",
        "title": "t",
        "kind": "text",
        "section": "s",
        "page_start": page,
        "page_end": page,
        "text": text,
        "warning": False,
    }


CHUNKS = [
    chunk(40, "Troubleshooting: engine cranks but fails to start\nCause: Fuel filter clogged."),
    chunk(41, "Inspect the fuel filter for water and drain the bowl."),
]
Q1 = reply({"named_equipment": "MEP-805B", "equipment": ["TM 9-6115-671-14"]})
GOOD = ("燃料フィルターの詰まり", f"{SLUG}:40:0", 40, "Fuel filter clogged")
BAD = ("噴射ポンプの摩耗", f"{SLUG}:40:0", 40, "injection pump worn out")
QUESTIONS = [
    {
        "id": "A001",
        "type": "A",
        "lang": "en",
        "style": "doc_en",
        "tm": "TM 9-6115-671-14",
        "question": "engine cranks but fails to start fuel filter",
        "gold": [[{"slug": SLUG, "page": 40}]],
    },
    {
        "id": "C001",
        "type": "C",
        "lang": "en",
        "style": "doc_en",
        "tm": None,
        "question": "forklift engine cranks but fails to start",
        "gold": [],
    },
]
# A001: 1 回目は引用 2 つのうち 1 つがでっち上げ → 照合で直させる。採点役が見るのは届ける主張 1 つで、
#       直した後も同じ主張なので、2 回目は判定を再利用して払わない
# C001: 索引に無い設備なので G1 で止まり、Q1 しか呼ばない
REPLIES = [
    Q1,
    answer(GOOD, BAD),
    reply({"verdict": "fail", "findings": [{"part": "why", "reason": "引用に無い"}]}),
    answer(GOOD),
    reply({"named_equipment": "forklift", "equipment": []}),
]


@pytest.fixture
def env(tmp_path):
    build_index(HashEmbedder(), CHUNKS, tmp_path / "idx")
    rubric = tmp_path / "supported.md"
    rubric.write_text("主張が引用だけで言えれば pass。", encoding="utf-8")
    cfg = {
        "rubric": str(rubric),
        "judge_model": "claude-sonnet-5-5",
        "top_k": 8,
        "g3_on_fail": "record",
        "main": "rag",
        "configs": {"rag": {"form": "rag", "q1_model": "claude-haiku-5-5", "answer_model": "claude-opus-5-5"}},
    }

    def run(replies, config_fp="sha256:frozen"):
        return run_config(
            "rag",
            cfg,
            QUESTIONS,
            tmp_path / "out",
            FakeProvider(replies),
            config_fp=config_fp,
            ledger=Ledger(tmp_path / "runs"),
            index=Index(tmp_path / "idx", HashEmbedder()),
            overlap={"C001"},
        )

    return cfg, run, tmp_path / "out" / "rag"


def test_1問ずつ指標に要る値を残し_二度目は止める(env):
    _, run, out = env
    rows = run(REPLIES)

    a, c = rows
    assert (a["quotes_before_g2"], a["g2_bad_first"], a["g2_failed_first"], a["g2_fixed"]) == (2, 1, True, True)
    assert a["claims"] == ["fail"]  # 直した後の回答への判定 (再利用) だけを数える
    assert (a["hit3"], a["recall"], a["dropped"]) == (1.0, 1.0, 0)
    assert a["extra_usd"] > 0 and a["claude_calls"] == 4
    assert (c["c_wrong"], c["overlap"], c["claude_calls"]) == (0.0, True, 1)
    assert json.loads((out / "run.json").read_text())["finished_at"]
    with pytest.raises(SystemExit, match="もう回しました"):
        run(REPLIES)


def test_途中で落ちたら残りだけを続きから回し_指紋が違えば続けない(env):
    _, run, out = env
    with pytest.raises(RuntimeError, match="使い切りました"):
        run(REPLIES[:4])  # A001 は終わり、C001 の Q1 で落ちる
    assert len((out / "rows.jsonl").read_text().splitlines()) == 1
    with pytest.raises(SystemExit, match="続きからは回せません"):
        run(REPLIES[4:], config_fp="sha256:changed")

    rows = run(REPLIES[4:])
    assert [r["id"] for r in rows] == ["A001", "C001"]


def test_凍結は回し始めた後は止め_凍結の後の変更を名前で言う(tmp_path, monkeypatch):
    config = tmp_path / "test_config.toml"
    config.write_text('main = "x"\n[configs.x]\nform = "rag"\n', encoding="utf-8")
    monkeypatch.setattr(testeval, "fingerprint_parts", lambda c: {"config": testeval._sha([c]), "code": "same"})
    frozen, runs = tmp_path / "freeze.json", tmp_path / "runs"

    record = testeval.freeze(config, frozen, runs)
    assert testeval.check_frozen(config, frozen) == record["fingerprint"]
    config.write_text('main = "x"\n[configs.x]\nform = "agent"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="変わった物があります: config"):
        testeval.check_frozen(config, frozen)
    (runs / "x").mkdir(parents=True)
    (runs / "x" / "run.json").write_text("{}")
    with pytest.raises(SystemExit, match="凍結し直せません: x"):
        testeval.freeze(config, frozen, runs)


def test_割合は分子と分母の和の比で_区間は値を挟む():
    rows = [{"g2_bad_first": b, "quotes_before_g2": n} for b, n in [(1, 10), (0, 10), (3, 5), (0, 0)]]
    e = estimate(BY_KEY["fabricated"], rows)

    assert e is not None and e.n == 3 and e.value == pytest.approx(4 / 25)
    assert e.lo <= e.value <= e.hi


def test_レポートは回していない欄を空にし_回した構成の数字と比べを出す(env):
    cfg, run, out = env
    cfg = cfg | {
        "configs": cfg["configs"]
        | {"agent": {"form": "agent", "q1_model": "claude-haiku-5-5", "answer_model": "claude-opus-5-5"}}
    }
    template = render_report(cfg, dict.fromkeys(cfg["configs"]))
    assert "| 答えの無い問いへの誤答率 (C) |  |  |  |  | 10% 以下 |" in template
    assert "| agent − rag |  |  |  |  |  |  |" in template

    rows = run(REPLIES)
    state = json.loads((out / "run.json").read_text())
    report = render_report(cfg, {"rag": (state, rows), "agent": (state, rows)})
    assert "| 答えの無い問いへの誤答率 (C) | 0.0% [0.0%, 0.0%] | 1 |" in report
    assert "支えの無い主張の率 (参考: 採点役は未校正)" in report
    assert "| agent − rag | 1 問の費用 (平均) | +0.0000 [+0.0000, +0.0000] | 2 |" in report


def test_合議の確認でも本番を始められ_合議の校正は推定と出す(env, tmp_path):
    cfg, run, out = env
    ledger = Ledger(tmp_path / "runs")
    qs = [{"id": "A1", "review_status": "panel_checked"}, {"id": "A2", "review_status": "llm_checked"}]
    problems = testeval.readiness_problems(qs, ledger, "supported@x", "claude-sonnet-5-5")
    assert "確認 (人か合議) が済んでいない問いが 1 問 (例 A2)" in problems[0]

    rows = run(REPLIES)
    state = json.loads((out / "run.json").read_text())
    state["calibration"] = {"kappa": 0.8501, "n": 150, "at": "t", "shortfall": None, "source": "model_panel"}
    report = render_report(cfg, {"rag": (state, rows)}, excluded=[{"id": "B007", "type": "B"}])
    assert "支えの無い主張の率 (採点役 (合議の校正・κ 0.85) による推定)" in report
    assert "**model_panel の校正**" in report and "流さなかった問い: 1 問 (B007)" in report


def test_比べの問いは種類で層別に割合どおり選び_同じ種なら同じ一覧():
    qs = [{"id": f"{t}{i:03d}", "type": t} for t, n in [("A", 84), ("B", 36), ("C", 49), ("D", 23)] for i in range(n)]
    s1, s2 = testeval.make_sample(qs, 60, 7), testeval.make_sample(qs, 60, 7)

    assert s1 == s2 and s1["by_type"] == {"A": 26, "B": 11, "C": 16, "D": 7}
    assert len(set(s1["ids"])) == 60 and s1["main_order"][:60] == s1["ids"]
    assert sorted(s1["main_order"]) == sorted(q["id"] for q in qs)
