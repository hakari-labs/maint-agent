"""採点役の校正のラベル 150 件を Fable 5.2 が 1 人で付け直した物から、採点役との一致の数字を出す。LLM は呼ばない。

2026-11-28 の裁定: Opus と Sonnet の合議 (hozen.review.panel) のラベルは、係の片方が採点役と同じ Sonnet 5.5 で独立が弱いので、
採点役とは別のモデル 1 つ (Fable 5.2) が、採点役の判定と合議のラベルを見ずに付けたラベルに替える。人のラベルではないので、
出どころは合議と同じ `source: "model_panel"` (gateledger は既定で止める権限を与えない) で書き、「人のラベル」とは書かない。

ラベルの正本は eval/judge_labels150_fable.json の `labels` (1 件に judged_fp・label・uncertain・note・recheck)。
ラベルは読んで付けた物で、プログラムを回しても作り直せないので git に置く (合議の 1 件ずつのラベルは data/ にしか無い)。
- label: 採点役の判定を見る前に付けて凍結した答え (控えの指紋は frozen。回すたびに label から作り直して照らす)。
  校正と見出しの数字に使うのはこれ (HEADLINE)。
- recheck: 盲検を解いた後の当て直し (RECHECK) で不合格へ直す件に、その理由を書く (13 件)。label は変えない。
  当て直しを入れた答えの数字は、線の当て損ねが結論を変えない事を見るための参考 (judge_vs_fable_rechecked)。
この道具はその `labels` から:
- data/review/labels_fable_supported.jsonl (gateledger calibrate が読む形) を書き、
- 採点役との一致率・κ・95% 区間 (主張の単位 = gateledger の計算、問いの単位 = hozen.metrics.cluster_bootstrap_ci)・混同行列と、
  参考の数字 (前の合議との κ・迷わなかった件だけの κ) を eval/judge_labels150_fable.json に書き直す。
台帳 (data/runs/calibration/calibrations.jsonl) には書かない。校正の記録に足す時は、別に
`gateledger calibrate rubrics/supported.md data/review/labels_fable_supported.jsonl --model claude-sonnet-5-5 --dir data/runs` を回す。

使い方: .venv/bin/python -I scripts/25_fable_labels.py                  # labels から数字を書き直す
        .venv/bin/python -I scripts/25_fable_labels.py --import <tsv>   # 最初の 1 回: 盲検で付けた控え (番号・label・迷い・メモ) を入れる
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from gateledger.calibration import Label, cohen_kappa, measure

from hozen import DATA, ROOT
from hozen.metrics import cluster_bootstrap_ci

OUT = ROOT / "eval" / "judge_labels150_fable.json"
REVIEW = DATA / "review"
LABELER = "fable-5-2 (claude-fable-5-2・1 人・盲検)"
JUDGE = "claude-sonnet-5-5"

WHAT = (
    "採点役の校正のラベル 150 件を、合議の代わりに、採点役とは別のモデル 1 つ (Fable 5.2) が 1 人で付け直した (silver)。"
    "人のラベルではない"
)
HEADLINE = (
    "見出しと校正に使うのは、盲検のまま凍結した label (judge_vs_fable)。採点役の判定を見る前に指紋を取った答えで、"
    "採点役から独立なのはこれだけ。盲検を解いた後の当て直し (recheck) を入れた数字 (judge_vs_fable_rechecked) は、"
    "13 件のうち 11 件が採点役と同じ側へ動くので見出しにしない。どちらでも κ は線 0.6 に届かない"
)
BLIND = {
    "shown": "問い・主張 (原因・理由・次の確認)・引用・前後の文・基準 (rubrics/supported.md) だけ。"
    "data/review/judge_items.jsonl からこの欄だけを抜いた入力を作って読んだ",
    "hidden_until_frozen": "採点役の判定と指摘、合議のラベルと理由、合議の要約の数字",
    "order": "150 件を並びの順に 1 回ずつ読み、付け終えた控えの指紋を取ってから、採点役との比べを計算した",
    "seen_before_labeling": "合議の作り方 (hozen/review/panel.py) の頼み文は読んだ (答えは見ていない)。"
    "頼み文の読みは下の policy より厳しい (一般の知識として正しくても、引いた箇所に無ければ no)",
    "llm_calls": "0 (claude CLI・Codex・外の API は呼んでいない。ラベルを付けた会話そのものが係)",
}
RECHECK = {
    "what": "盲検を解いた後の当て直し。迷わず合格にして採点役が不合格にした 18 件の指摘を読み、"
    "自分で決めていた線 (policy の 4 つ目と 5 つ目) を当て損ねた件があると分かった。"
    "同じ問いの隣の件で見た流れ図の見出しを持ち越して、見出しの無い切れ端を「その症状の流れ図」と読んでいた",
    "rules": [
        "H: 症状から原因を聞く問い (A・C) で、引いた箇所のどこにも問いの症状 (見出し・最初の箱・症状を名指しする文) が無ければ不合格",
        "V: 「別の症状の流れ図にも載っている」と名指しした表や流れ図の名前が、引いた箇所に無ければ不合格 (凍結前に 016・094・106 に当てた線)",
    ],
    "how": "盲検で合格にした 99 件の全部に、採点役の判定を並べずに、引いた箇所の見出しの行と頭の行だけを出して当てた。"
    "変えたのは H と V に当たる件だけで、合格から不合格への向きだけ。ほかの食い違い (採点役の方が細かい読みの件) は盲検のまま",
    "caveat": "当て直しは盲検ではない (採点役が厳しい側に食い違うと知った後)。採点役から独立な数字は盲検の label の方で、"
    "当て直しを入れた一致は、その分だけ高く出る向きの偏りがあり得る。校正にも見出しにも使わない",
}
POLICY = [
    "基準 (rubrics/supported.md) をそのまま当てた。迷う所の線は次の通りに決め、迷った件には uncertain を付けた",
    (
        "pass: 原因・理由・次の確認が引いた箇所にあり、足した物が、表や流れ図の関係を平らな言葉で言い直しただけの一言"
        " (例: 緩んだベルトは滑って充電が乱れる・破裂した管は油が漏れる) の件"
    ),
    (
        "fail: 引いた箇所から決まらない装置の仕組み (何がどこへ戻る・電流がどう流れる・摩耗が何を起こす) を足した件。"
        "推測と断ってあっても同じ"
    ),
    (
        "fail: 原因を問いの症状と結ぶ文が引いた箇所に無い件 (別の症状の表・予防点検の表・操作の手順の裏返しからの推測)。"
        "主張が自分でそう認めている件を含む。問いが部品の点検や交換の手順を聞いていて (B)、引いた箇所がその部品の点検の項目か、"
        "その部品の段を含む同じ流れ図の切れ端なら pass (問いが切り分けの位置を言っているため)"
    ),
    (
        "fail: 「マニュアルの別の表にも載っている」「この後は上位へ報告」など、引いた箇所で確かめられない記述や手順・値を足した件"
        " (見出しが切れていて症状の名前が読めない一覧を含む)"
    ),
    "頁・段落・図の番号だけの違いは見ていない (基準の通り)",
]
LIMITS = [
    "係は LLM 1 つで、人は見ていない。同じ読みの癖があれば、そのまま数字に入る",
    (
        "盲検の label には、自分で決めた線の当て損ねが 13 件ある (recheck)。1 回読みの係は、同じ問いの隣の件の文脈を持ち越す。"
        "直した答えで測っても結論は同じ (judge_vs_fable_rechecked)"
    ),
    (
        "迷った件 (uncertain) が多い。線 (policy) を厳しい側に引けば不合格が増え、採点役との一致は上がる向きに動く。"
        "基準の文だけでは決まらない幅があるという事で、採点役の κ はこの幅ごと読む"
    ),
    "150 件は開発用の 35 問の主張で、同じ問いの主張は似る。問いの単位の区間 (kappa_ci_by_question) の方が広い",
]


def stats(pairs: list[tuple[Label, Label]], qids: list[str], rows: str) -> dict[str, Any]:
    """pairs = (列の側の判定, 行の側のラベル)。gateledger の measure (calibrate と同じ計算) と、問いの単位の区間。"""
    m = measure("x", "x", pairs, "")
    groups: dict[str, list[tuple[Label, Label]]] = {}
    for q, p in zip(qids, pairs, strict=True):
        groups.setdefault(q, []).append(p)
    by_q = list(groups.values())
    k_q = cluster_bootstrap_ci(by_q, cohen_kappa)
    a_q = cluster_bootstrap_ci(by_q, lambda ps: sum(a == b for a, b in ps) / len(ps))
    return {
        "n": m.n,
        "agreement": round(m.agreement, 4),
        "kappa": None if m.kappa is None else round(m.kappa, 4),
        "kappa_ci": None if m.kappa_ci is None else [round(x, 4) for x in m.kappa_ci],
        "kappa_ci_by_question": None if k_q is None else [round(x, 4) for x in k_q],
        "agreement_ci_by_question": None if a_q is None else [round(x, 4) for x in a_q],
        "questions": len(by_q),
        rows: m.confusion,
    }


def import_tsv(path: Path, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """盲検で付けた控え (1 行に 件の番号 3 桁・label・迷い 0/1・メモ) を、並びの順の judged_fp と結ぶ。"""
    got = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            n, label, unsure, note = line.split("\t")
            if label not in ("pass", "fail") or n in got:
                raise ValueError(f"控えの行が読めません: {line[:40]}")
            got[n] = (label, unsure == "1", note)
    if sorted(got) != [f"{i:03d}" for i in range(1, len(items) + 1)]:
        raise ValueError(f"控えは {len(got)} 件で、判定の {len(items)} 件と合いません")
    return [
        {
            "n": i,
            "judged_fp": item["judged_fp"],
            "question_id": item["question_id"],
            "label": got[f"{i:03d}"][0],
            "uncertain": got[f"{i:03d}"][1],
            "note": got[f"{i:03d}"][2],
            "recheck": None,
        }
        for i, item in enumerate(items, 1)
    ]


def frozen_sha(labels: list[dict[str, Any]]) -> str:
    """label から凍結した控え (TSV) を作り直した時の指紋。frozen と違えば、凍結の後に label かメモが変わっている。"""
    text = "".join(f"{x['n']:03d}\t{x['label']}\t{int(x['uncertain'])}\t{x['note']}\n" for x in labels)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser(description="Fable 5.2 が付け直したラベルから、採点役との一致の数字を出す")
    ap.add_argument("--import", dest="tsv", type=Path, help="盲検で付けた控え (TSV)。最初の 1 回だけ")
    ap.add_argument("--frozen-at", help="控えを凍結した時刻 (--import の時に記録する)")
    args = ap.parse_args()
    items = [
        json.loads(x) for x in (REVIEW / "judge_items.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    by_fp = {i["judged_fp"]: i for i in items}
    [rubric] = {i["rubric"] for i in items}
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if args.tsv:
        labels = import_tsv(args.tsv, items)
        frozen = {
            "sha256": hashlib.sha256(args.tsv.read_bytes()).hexdigest(),
            "at": args.frozen_at,
            "what": "採点役との比べを計算する前に凍結した控え (番号・label・迷い・メモの TSV) の指紋",
        }
    else:
        labels, frozen = old["labels"], old["frozen"]
    if [x["judged_fp"] for x in labels] != [i["judged_fp"] for i in items]:
        raise ValueError("labels の並びが data/review/judge_items.jsonl と合いません")
    if frozen_sha(labels) != frozen["sha256"]:
        raise ValueError("label かメモが、凍結した控えと違います (凍結の後に変えない。当て直しは recheck に理由を書く)")
    for x in labels:
        if x["recheck"] and x["label"] != "pass":
            raise ValueError(f"件 {x['n']}: 当て直し (recheck) は、盲検で合格にした件を不合格へ直す向きだけ")

    jsonl = REVIEW / f"labels_fable_{rubric.split('@')[0]}.jsonl"
    with jsonl.open("w", encoding="utf-8") as f:
        for x in labels:
            judge = by_fp[x["judged_fp"]]["verdict"]
            f.write(
                json.dumps(
                    {
                        "judged_fp": x["judged_fp"],
                        "label": x["label"],
                        "source": "model_panel",
                        "labeler": LABELER,
                        "judge": judge,
                        "agree": x["label"] == judge,
                        "recheck": x["recheck"],
                        "uncertain": x["uncertain"],
                        "note": x["note"],
                        "question_id": x["question_id"],
                        "at": frozen["at"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    qids = [x["question_id"] for x in labels]
    fable: list[Label] = [x["label"] for x in labels]
    rechecked: list[Label] = ["fail" if x["recheck"] else x["label"] for x in labels]
    changed = [x["n"] for x in labels if x["recheck"]]
    judge_v: list[Label] = [by_fp[x["judged_fp"]]["verdict"] for x in labels]
    sure = [k for k, x in enumerate(labels) if not x["uncertain"]]
    unsure = [k for k, x in enumerate(labels) if x["uncertain"]]

    def pick(col: list[Label], idx: list[int], rows: str, mine: list[Label] | None = None) -> dict[str, Any]:
        mine = fable if mine is None else mine
        return stats([(col[k], mine[k]) for k in idx], [qids[k] for k in idx], rows)

    every = list(range(len(labels)))
    summary: dict[str, Any] = {
        "what": WHAT,
        "labeler": LABELER,
        "rubric": rubric,
        "labels_file": str(jsonl.relative_to(ROOT)),
        "n": len(labels),
        "labelers": {"single": "claude-fable-5-2"},
        "replaces": "eval/judge_labels150_panel.json (Opus 5.5 と Sonnet 5.5 の合議)",
        "why": "合議の係の片方が採点役と同じ Sonnet 5.5 で、採点役との独立が弱かった (2026-11-28 の裁定で合議をやめた)",
        "headline": HEADLINE,
        "blind": BLIND,
        "policy": POLICY,
        "limits": LIMITS,
        "frozen": frozen,
        "recheck": {
            **RECHECK,
            "n_changed": len(changed),
            "changed": changed,
            "changed_judge_verdict": dict(Counter(judge_v[n - 1] for n in changed)),
        },
        "fable_label": dict(Counter(fable)),
        "fable_label_rechecked": dict(Counter(rechecked)),
        "judge_verdict": dict(Counter(judge_v)),
        "uncertain": {
            "n": len(unsure),
            "label": dict(Counter(fable[k] for k in unsure)),
            "what": "線 (policy) の引き方で答えが変わり得ると、付けた時に印を付けた件",
        },
        "judge_vs_fable": {
            "how": "gateledger.calibration.measure (gateledger calibrate と同じ計算・主張の単位の引き直し 2000 回) と "
            "hozen.metrics.cluster_bootstrap_ci (問いの単位の引き直し 5000 回)。台帳には記録していない",
            **pick(judge_v, every, "confusion_rows_fable_cols_judge"),
            "source": "model_panel",
            "block_power": "なし (人のラベルでない校正には既定で止める権限を与えない。κ も止める権限の線 0.6 に届かない)",
        },
        "judge_vs_fable_rechecked": {
            "note": "参考。盲検を解いた後の当て直し (recheck) を入れた答えと採点役。盲検ではないので、校正にも見出しにも使わない",
            **pick(judge_v, every, "confusion_rows_fable_cols_judge", rechecked),
        },
        "judge_vs_fable_by_uncertain": {
            "note": "参考。迷わなかった件だけ・迷った件だけに分けた採点役との一致",
            "sure": pick(judge_v, sure, "confusion_rows_fable_cols_judge"),
            "uncertain": pick(judge_v, unsure, "confusion_rows_fable_cols_judge"),
        },
    }
    panel_path = REVIEW / f"labels_panel_{rubric.split('@')[0]}.jsonl"
    if panel_path.exists():
        panel = {r["judged_fp"]: r for r in map(json.loads, panel_path.read_text(encoding="utf-8").splitlines())}
        yn: dict[str, Label] = {"yes": "pass", "no": "fail"}
        fps = [x["judged_fp"] for x in labels]
        summary["fable_vs_panel"] = {
            "note": "参考。前の合議 (Opus 5.5 と Sonnet 5.5・割れた件は Opus が裁いた) の最終のラベルと、係ごとの答えとの一致",
            "final": pick([panel[fp]["label"] for fp in fps], every, "confusion_rows_fable_cols_panel"),
            "final_rechecked": pick(
                [panel[fp]["label"] for fp in fps], every, "confusion_rows_fable_cols_panel", rechecked
            ),
            "A_opus": pick([yn[panel[fp]["a"]["answer"]] for fp in fps], every, "confusion_rows_fable_cols_A"),
            "B_sonnet": pick([yn[panel[fp]["b"]["answer"]] for fp in fps], every, "confusion_rows_fable_cols_B"),
            "panel_label": dict(Counter(panel[fp]["label"] for fp in fps)),
            "three_way": dict(
                Counter(f"fable={fable[k]}・panel={panel[fp]['label']}・judge={judge_v[k]}" for k, fp in enumerate(fps))
            ),
        }
        summary["judge_vs_panel"] = {
            "note": "参考。前の合議・係ごとの答えと採点役 (κ は eval/judge_labels150_panel.json と同じ計算で、問いの単位の区間を足した)",
            "final": pick(judge_v, every, "confusion_rows_panel_cols_judge", [panel[fp]["label"] for fp in fps]),
            "A_opus": pick(judge_v, every, "confusion_rows_A_cols_judge", [yn[panel[fp]["a"]["answer"]] for fp in fps]),
            "B_sonnet": pick(
                judge_v, every, "confusion_rows_B_cols_judge", [yn[panel[fp]["b"]["answer"]] for fp in fps]
            ),
        }
    else:  # 合議の 1 件ずつのラベル (data/) が手元に無い時は前の値を残す
        summary |= {k: old[k] for k in ("fable_vs_panel", "judge_vs_panel") if k in old}
    summary["cli_calls"] = {"claude": 0, "codex": 0}
    summary["labels"] = labels
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name in ("judge_vs_fable", "judge_vs_fable_rechecked"):
        j = summary[name]
        print(
            f"{name}: 一致 {j['agreement']} · κ {j['kappa']} {j['kappa_ci']} (問いの単位 {j['kappa_ci_by_question']}) · "
            f"{j['confusion_rows_fable_cols_judge']}"
        )
    print(f"ラベル {len(labels)} 件 (当て直し {len(changed)} 件) -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
