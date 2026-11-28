"""作業記録 (MaintIE の人の注釈 1,076 件・MIT) を引く。調査のステージ (Q3) の道具 2 つの中身。

MaintIE は鉱山の重機の作業指示の短文で、マニュアルの設備とは別の現場の物。だから回答では「似た作業記録」の
参考の件数として扱い、原因の根拠 (引用) には使わない。注釈の種類は PhysicalObject (部品)・State (状態)・
Activity (処置) などで、件数と多い処置はこの注釈から数える。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from . import DATA

SOURCE = DATA / "maintie" / "gold_release.json"
_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class WorkOrder:
    text: str
    objects: tuple[str, ...]
    states: tuple[str, ...]
    activities: tuple[str, ...]


@cache
def load(path: Path = SOURCE) -> tuple[WorkOrder, ...]:
    if not path.exists():
        raise FileNotFoundError(f"作業記録 {path} がありません。MaintIE の gold_release.json を置いてください")
    rows: list[dict[str, Any]] = json.loads(path.read_text())
    return tuple(_work_order(r) for r in rows)


def _work_order(row: dict[str, Any]) -> WorkOrder:
    tokens: list[str] = row["tokens"]
    spans: dict[str, list[str]] = {"PhysicalObject": [], "State": [], "Activity": []}
    for e in row["entities"]:
        top = e["type"].split("/")[0]
        if top in spans:
            spans[top].append(" ".join(tokens[e["start"] : e["end"]]).lower())
    text = row["text"].removeprefix("<id> ")
    return WorkOrder(text, tuple(spans["PhysicalObject"]), tuple(spans["State"]), tuple(spans["Activity"]))


def search(query: str, k: int = 8) -> list[str]:
    """問いの語を多く含む作業記録の文を k 件 (語の重なりの数で並べる。同点は短い文を先に)。"""
    words = set(_WORD.findall(query.lower()))
    scored = [(len(words & set(_WORD.findall(w.text.lower()))), w.text) for w in load()]
    return [text for score, text in sorted(scored, key=lambda s: (-s[0], len(s[1])))[:k] if score > 0]


def count_similar(part: str, symptom: str = "") -> dict[str, Any]:
    """部品の注釈に part を含み、(symptom があれば) 状態の注釈に symptom を含む作業記録の件数と、多い処置 3 つ。"""
    part, symptom = part.lower().strip(), symptom.lower().strip()
    hits = [
        w for w in load() if any(part in o for o in w.objects) and (not symptom or any(symptom in s for s in w.states))
    ]
    actions = Counter(a for w in hits for a in set(w.activities))
    return {
        "part": part,
        "symptom": symptom,
        "work_orders": len(hits),
        "most_common_actions": [{"action": a, "count": n} for a, n in actions.most_common(3)],
        "examples": [w.text for w in hits[:3]],
    }
