import json
import zlib

from gateledger import FakeProvider, FakeReply, Judge, Ledger, Usage
from gateledger.records import fingerprint

from hozen.ask import claim_item, make_pipeline, parse_json
from hozen.search import Index, build_index

U = Usage(input=1000, output=200)


class HashEmbedder:
    """語の袋を 64 次元に畳む決まった埋め込み (テスト用)。"""

    name = "test-hash"

    def _vec(self, text):
        v = [0.0] * 64
        for w in text.lower().split():
            v[zlib.crc32(w.encode()) % 64] += 1.0
        n = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


def chunk(cid, page, section, text):
    return {
        "id": cid,
        "slug": "gov_lps37164",
        "tm": "TM 9-6115-671-14",
        "title": "t",
        "kind": "text",
        "section": section,
        "page_start": page,
        "page_end": page,
        "text": text,
        "warning": False,
    }


CHUNKS = [
    chunk(
        "g:40:t0",
        40,
        "Troubleshooting table",
        "Troubleshooting: engine cranks but fails to start\nCause: Fuel filter clogged.\nAction: See paragraph 3-12.",
    ),
    chunk("g:41:0", 41, "3-12. Fuel filter", "3-12. Fuel filter. Inspect the fuel filter for water."),
    chunk(
        "g:42:0",
        42,
        "3-12. Fuel filter",
        "WARNING\nDiesel fuel is flammable. Do not smoke near the generator.\n(a) Drain the fuel filter bowl.",
    ),
    chunk("g:90:0", 90, "5-1. Voltage regulator", "voltage regulator contacts dirty clean the contacts"),
]
QUESTION = "engine cranks but fails to start fuel filter"


def reply(obj):
    return FakeReply(json.dumps(obj, ensure_ascii=False), U)


def answer(*causes):
    return reply(
        {
            "no_evidence": False,
            "missing_info": [],
            "causes": [
                {
                    "cause": name,
                    "why": "表に載っている",
                    "next_check": "3-12 頁",
                    "warnings": [],
                    "past_cases": None,
                    "evidence": [{"source_id": s, "page": p, "quote": q}],
                }
                for name, s, p, q in causes
            ],
        }
    )


def setup(tmp_path, form, replies, judge=None):
    build_index(HashEmbedder(), CHUNKS, tmp_path / "idx")
    provider = FakeProvider(replies)
    ledger = Ledger(tmp_path / "runs")
    pipe = make_pipeline(
        form, index=Index(tmp_path / "idx", HashEmbedder()), provider=provider, ledger=ledger, judge=judge
    )
    return pipe, provider


def records(tmp_path, run_id):
    return [json.loads(line) for line in (tmp_path / "runs" / f"{run_id}.jsonl").read_text().splitlines()]


Q1 = reply({"named_equipment": "MEP-805B", "equipment": ["TM 9-6115-671-14", "TM 0-0000-000-00"]})


def test_RAGはでっち上げの引用を1回直させ_残った候補を落として記録する(tmp_path):
    good = ("燃料フィルターの詰まり", "g:40:t0", 40, "Fuel filter clogged")
    bad = ("噴射ポンプの摩耗", "g:40:t0", 40, "injection pump worn out")
    pipe, provider = setup(tmp_path, "rag", [Q1, answer(good, bad), answer(good, bad)])
    res = pipe.run(QUESTION)

    assert res.output["status"] == "answered" and res.output["equipment"] == ["TM 9-6115-671-14"]
    assert [c["cause"] for c in res.output["causes"]] == ["燃料フィルターの詰まり"]
    assert res.output["causes"][0]["evidence"][0] == {
        "source_id": "g:40:t0",
        "tm": "TM 9-6115-671-14",
        "page": 40,
        "quote": "Fuel filter clogged",
    }
    assert [d["cause"] for d in res.output["dropped"]] == ["噴射ポンプの摩耗"]
    assert "injection pump worn out" in provider.requests[2]["messages"][0]["content"]  # 直しの依頼に指摘が入る
    gates = [(r["gate"], r["attempt"], r["verdict"]) for r in records(tmp_path, res.run_id) if r["type"] == "gate"]
    assert ("G2_quotes", 1, "fail") in gates and ("G2_quotes", 2, "fail") in gates
    assert ("G3_supported", 1, "waived") in gates and ("G1_grounds", 1, "pass") in gates
    reasons = [r["reason"] for r in records(tmp_path, res.run_id) if r["type"] == "call"]
    assert reasons == ["initial", "initial", "repair"]


def test_索引に無い設備はG1で止め_回答のLLMを呼ばない(tmp_path):
    pipe, provider = setup(tmp_path, "agent", [reply({"named_equipment": "forklift", "equipment": []})])
    res = pipe.run("forklift engine cranks but fails to start")  # 文は似ていても、設備が索引に無い

    assert res.output["status"] == "no_evidence" and len(res.output["missing_info"]) == 1
    assert "forklift" in res.output["missing_info"][0]
    assert len(provider.requests) == 1
    gates = {r["gate"]: r["verdict"] for r in records(tmp_path, res.run_id) if r["type"] == "gate"}
    assert gates["G1_grounds"] == "fail" and gates["G2_quotes"] == "pass"


def test_調査は節を開いて手順の塊を集め_回答が落とした警告文を足す(tmp_path):
    research = [
        reply({"calls": [{"tool": "open_section", "args": {"id": "g:41:0"}}, {"tool": "no_such_tool", "args": {}}]}),
        reply({"done": True, "keep": ["g:40:t0", "g:42:0", "made-up"]}),
    ]
    final = answer(("燃料フィルターの詰まり", "g:42:0", 42, "Drain the fuel filter bowl"))
    pipe, provider = setup(tmp_path, "agent", [Q1, *research, final])
    res = pipe.run(QUESTION)

    trace = res.output["trace"]
    assert trace[0]["ids"] == ["g:41:0", "g:42:0"] and "error" in trace[1] and trace[2]["done"]
    q4_prompt = provider.requests[3]["messages"][0]["content"]
    assert "[g:42:0]" in q4_prompt and "[g:90:0]" not in q4_prompt  # 選んだ塊だけを回答へ渡す
    assert res.output["causes"][0]["warnings"] == [
        "WARNING: Diesel fuel is flammable. Do not smoke near the generator."
    ]
    gates = {r["gate"]: r["verdict"] for r in records(tmp_path, res.run_id) if r["type"] == "gate"}
    assert gates["G4_warnings"] == "fail" and gates["G2_quotes"] == "pass"


def test_G3は届ける原因を1つずつ採点役に見せ_空きの枠は払わない(tmp_path):
    rubric = tmp_path / "supported.md"
    rubric.write_text("主張が引用だけで言えれば pass。", encoding="utf-8")
    first = ("燃料フィルターの詰まり", "g:40:t0", 40, "Fuel filter clogged")
    second = ("燃料フィルターの水", "g:41:0", 41, "Inspect the fuel filter for water")
    judged = [
        reply({"verdict": "pass", "findings": []}),
        reply({"verdict": "fail", "findings": [{"part": "why", "reason": "引用に無い"}]}),
    ]
    pipe, provider = setup(
        tmp_path, "rag", [Q1, answer(first, second), *judged], judge=Judge(rubric, model="claude-sonnet-5-5")
    )
    res = pipe.run(QUESTION)

    assert len(provider.requests) == 4  # Q1・Q4・原因 2 つ。残りの 4 枠は採点しない
    gates = {r["gate"]: r for r in records(tmp_path, res.run_id) if r["type"] == "gate"}
    assert [gates[f"G3_supported_{i}"]["verdict"] for i in range(1, 7)] == [
        "pass",
        "fail",
        "pass",
        "pass",
        "pass",
        "pass",
    ]
    assert gates["G3_supported_3"]["judge"] is None
    assert gates["G3_supported_2"]["judge"]["advisory_reason"]  # 校正なしの判定は止めない
    shown = [claim_item(res.output["question"], c, {ch["id"]: ch for ch in CHUNKS}) for c in res.output["causes"]]
    assert shown[0]["evidence"][0]["passage"].startswith("Troubleshooting: engine cranks")  # 引用の前後の文も見せる
    assert [gates[f"G3_supported_{i}"]["judge"]["judged_fp"] for i in (1, 2)] == [fingerprint(x) for x in shown]


def test_応答のJSONは前後の文を外して読み_読めなければ印を付ける():
    assert parse_json('Here it is:\n{"a": 1}\nDone.') == {"a": 1}
    assert "parse_error" in parse_json("no json here")


def test_調査のモデルだけを替えられる(tmp_path):
    build_index(HashEmbedder(), CHUNKS, tmp_path / "idx")
    final = answer(("燃料フィルターの詰まり", "g:40:t0", 40, "Fuel filter clogged"))
    pipe = make_pipeline(
        "agent",
        index=Index(tmp_path / "idx", HashEmbedder()),
        ledger=Ledger(tmp_path / "runs"),
        provider=FakeProvider([Q1, reply({"done": True, "keep": ["g:40:t0"]}), final]),
        research_model="claude-haiku-5-5",
    )
    res = pipe.run(QUESTION)

    models = {r["stage"]: r["model_requested"] for r in records(tmp_path, res.run_id) if r["type"] == "call"}
    assert models == {
        "Q1_normalize": "claude-haiku-5-5",
        "Q3_research": "claude-haiku-5-5",
        "Q4_answer": "claude-opus-5-5",
    }
