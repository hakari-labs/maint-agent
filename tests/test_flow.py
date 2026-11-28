import json

import pytest
from gateledger import FakeProvider, FakeReply, Ledger, Usage
from gateledger.records import CallRecord, GateRecord

from hozen import flow

PAGE = {
    "slug": "tm",
    "page": 3,
    "text": "ENGINE FAILS\nCheck fuel.\nYes\nNo\nAdd fuel.\nNotify maintenance.",
    "lines_text": "",
}


def reply(branches, title="ENGINE FAILS"):
    return FakeReply(json.dumps({"title": title, "branches": branches}), Usage(input=3000, output=800))


@pytest.fixture(autouse=True)
def no_pdf(monkeypatch):
    monkeypatch.setattr(flow, "render_png", lambda slug, page: b"png")


def run(tmp_path, *replies):
    provider = FakeProvider(replies)
    pipe = flow.make_pipeline(provider, Ledger(tmp_path))
    return flow.run_page(pipe, PAGE), pipe.ledger.read(pipe.ledger.latest()), provider


def test_頁に無いノードは1回だけ直させ直れば全部残す(tmp_path):
    bad = [{"from": "Check fuel.", "answer": "No", "to": "Replace injector."}]
    good = [{"from": "Check fuel.", "answer": "No", "to": "Add fuel."}]
    res, records, provider = run(tmp_path, reply(bad), reply(good))
    assert res["attempts"] == 2 and res["kept"] == good and res["dropped"] == []
    assert "Replace injector." in provider.requests[1]["messages"][0]["content"][1]["text"]  # 指摘が渡る
    calls = [r for r in records if isinstance(r, CallRecord)]
    assert [c.reason for c in calls] == ["initial", "repair"]
    assert calls[0].cost_usd == pytest.approx(3000 * 2e-6 + 800 * 10e-6)  # Sonnet 5.5 の Bedrock global の単価


def test_直しても残る枝は捨てて記録する(tmp_path):
    branches = [
        {"from": "Check fuel.", "answer": "Yes", "to": "Notify maintenance."},
        {"from": "Check fuel.", "answer": "No", "to": "Replace injector."},
    ]
    res, records, _ = run(tmp_path, reply(branches), reply(branches))
    assert res["kept"] == branches[:1]
    assert res["dropped"][0]["to"] == "Replace injector."
    gates = [r for r in records if isinstance(r, GateRecord)]
    assert [g.verdict for g in gates] == ["fail", "fail"]


def test_題は頁にある部分だけ残し_やり直しの理由にしない(tmp_path):
    ok = [{"from": "Check fuel.", "answer": "No", "to": "Add fuel."}]
    res, _, _ = run(tmp_path, reply(ok, title="ENGINE FAILS / MADE UP HEADING"))
    assert (res["attempts"], res["title"]) == (1, "ENGINE FAILS")


def test_JSONが読めない時はやり直す(tmp_path):
    ok = [{"from": "Check fuel.", "answer": "No", "to": "Add fuel."}]
    res, _, _ = run(tmp_path, FakeReply("sorry", Usage(input=10, output=1)), reply(ok))
    assert res["attempts"] == 2 and res["kept"] == ok
