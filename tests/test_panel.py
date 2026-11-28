"""ラベル係 (hozen.review.panel) の読み方・束の組み方・裁きの見せ方と、合議が合っていないとした問いを除く口。"""

import json
import re

import pytest

from hozen.evalset import load_questions
from hozen.review import panel

ITEM = {
    "judged_fp": "sha256:x",
    "verdict": "fail",
    "findings": [{"part": "why", "reason": "採点役の指摘"}],
    "shown": {
        "question": "Q?",
        "claim": {"cause": "c", "why": "w", "next_check": "n"},
        "evidence": [{"tm": "TM 1", "page": 3, "quote": "q", "passage": "p"}],
    },
}


class FakeCaller:
    """頼み文を控え、件の id ごとに決まった答えを返す。"""

    def __init__(self, answer_of):
        self.answer_of, self.prompts = answer_of, []

    def ask(self, model, prompt):
        self.prompts.append((model, prompt))
        if '{"answer"' in prompt.split("返す形:")[-1] and "係の答え" in prompt:
            return '{"answer": "yes", "reason": "裁き"}'
        ids = re.findall(r"### 件 (c\d+) real=(\S+)", prompt)
        return json.dumps([{"id": c, "answer": self.answer_of(real), "reason": "r"} for c, real in ids])


def test_係に見せる文に採点役の判定と指摘を入れない():
    text = panel.claim_text(ITEM, "c1")
    assert "採点役の指摘" not in text and "fail" not in text and "q" in text and "p" in text


def test_応答の件が欠けたり答えが決まりの外なら止める():
    ok = panel.parse_answers('前置き [{"id": "c1", "answer": "Yes", "reason": "r"}]', ["c1"], ("yes", "no"))
    assert ok == {"c1": {"answer": "yes", "reason": "r"}}
    with pytest.raises(ValueError):
        panel.parse_answers('[{"id": "c1", "answer": "maybe"}]', ["c1"], ("yes", "no"))
    with pytest.raises(ValueError):
        panel.parse_answers('[{"id": "c1", "answer": "yes"}]', ["c1", "c2"], ("yes", "no"))


def test_束に分けて頼み件のidを元に戻す():
    ids = [f"fp{i}" for i in range(7)]
    caller = FakeCaller(lambda real: "yes" if real in ("fp1", "fp4") else "no")
    got = panel.label_all(
        caller,
        ids,
        lambda real, c: f"### 件 {c} real={real}",
        "{items}",
        "m",
        ("yes", "no"),
        batch=3,
        seed=1,
        workers=2,
    )
    assert len(caller.prompts) == 3  # 7 件を 3 件ずつ
    assert {k for k, v in got.items() if v["answer"] == "yes"} == {"fp1", "fp4"} and sorted(got) == ids


def test_裁き役には係の名前とモデルを伏せて両方の理由を見せる():
    caller = FakeCaller(lambda real: "yes")
    a = {"fp": {"answer": "yes", "reason": "Aの理由"}}
    b = {"fp": {"answer": "no", "reason": "Bの理由"}}
    out = panel.adjudicate(caller, ["fp"], lambda real, c: "件の本文", panel.CLAIM_ADJ, a, b, ("yes", "no"), 1)
    [(model, prompt)] = caller.prompts
    assert out == {"fp": {"answer": "yes", "reason": "裁き"}} and model == panel.MODEL_ADJ
    assert "Aの理由" in prompt and "Bの理由" in prompt and "係1" in prompt and "係2" in prompt
    assert panel.MODEL_A not in prompt and panel.MODEL_B not in prompt


def test_合議が合っていないとした問いを除いて読める(tmp_path):
    rows = [
        {"id": "A1", "split": "test", "panel_check": {"final": "ng"}},
        {"id": "A2", "split": "test", "panel_check": {"final": "ok"}},
        {"id": "A3", "split": "dev"},
    ]
    path = tmp_path / "q.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert [r["id"] for r in load_questions("test", path)] == ["A1", "A2"]
    assert [r["id"] for r in load_questions("test", path, drop_panel_ng=True)] == ["A2"]
