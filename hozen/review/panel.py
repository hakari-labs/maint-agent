"""ラベル係: 人のラベルの代わりに、採点役とは別の 2 つのモデルの合議でラベルを作る (silver)。人は見ていない。

人のラベル付け (採点役の校正 150 件・テスト用の問い 202 問の確認) を人がしないので、その代わりに使う。数字を偽らないため、
出力のどこにも「人のラベル」「human_checked」とは書かず、`source: "model_panel"`・`review_status: "panel_checked"` と書く。

作り:
- 係 A と係 B が、人のラベルの画面と同じ問いに、採点役の判定を見ずに別々に答え、理由を 1〜2 文書く。
  採点役の基準 (rubrics/supported.md) は写さず、係ごとに独立した手順の頼み文で頼む (A = 全体を読んで答える手順・
  B = 主張を一文ずつに分けて引いた箇所に探す手順)。束 (数件を 1 回の呼び出しで) の組み方も係ごとに別の種で並べる。
- 2 人が食い違った件だけ、裁き役 (Opus 5.5・別の頼み文) が両者の理由を見て (どちらが A かは伏せ、並びは件ごとに無作為) 決める。
- 係 B は Codex CLI (gpt-6-astra) の予定だったが、2026-11-27 は Codex の利用の上限 (12/2 まで) で使えないので、
  Claude Sonnet 5.5 を別の頼み文で使う (採点役と同じモデルなので、係 B と採点役の独立は弱い。記録に残す)。
- LLM は claude CLI だけ (定額の中・API キーは使わない)。呼び出しの総数は data/review/panel_calls.json に数え、--max-calls で止める。

出力:
- claims: data/review/labels_panel_<基準>.jsonl (gateledger calibrate が読む形・1 行に judged_fp・label・source・labeler ほか)
          と eval/judge_labels150_panel.json (係どうしの一致率と κ・裁きに回った数)。
- evalset: eval/questions.jsonl のテスト用の問いに panel_check と review_status: panel_checked を足す (問いの中身は変えない)
          と eval/evalset_panel_check.json (合っていないとされた問いの一覧)。テスト用の問いを回答の構成では回さない。

使い方: .venv/bin/python -I -m hozen.review.panel claims [--max-calls N]
        .venv/bin/python -I -m hozen.review.panel evalset [--max-calls N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from gateledger.calibration import Label, measure

from hozen import DATA, ROOT
from hozen.llm import ClaudeCLIProvider

MODEL_A = "claude-opus-5-5"
MODEL_B = "claude-sonnet-5-5"  # Codex (gpt-6-astra) が上限で使えない間の代わり
MODEL_ADJ = "claude-opus-5-5"
LABELER = "panel:opus-5-5+sonnet-5-5(+adjudicator)"
FALLBACK_NOTE = (
    "係 B は Codex CLI (gpt-6-astra) の予定だったが、2026-11-27 に Codex が利用の上限 (2026-12-02 まで) で使えなかったため、"
    "Claude Sonnet 5.5 を別の頼み文で使った。採点役も Sonnet 5.5 なので、係 B と採点役の独立は弱い"
)
REVIEW = DATA / "review"
WORK = REVIEW / "panel_work"  # 呼び出しの応答の控え (回し直しで同じ呼び出しを繰り返さない)
CALLS = REVIEW / "panel_calls.json"
QUESTIONS = ROOT / "eval" / "questions.jsonl"
PAGE_CHARS = 6000
SEED = 20261127

COMMON_SYSTEM = (
    "あなたはラベル付けの係です。読むのは与えられた資料だけで、外の知識やマニュアルの他の頁を想像で足しません。"
    "答えは指定の JSON だけを返します (説明・コードブロックは不要)。理由は日本語で 1〜2 文、根拠の箇所を具体的に挙げます。"
)

# ---- 採点役の校正のラベル (claims) ----

CLAIM_ASK_A = """整備の質問への回答から取り出した「主張」が、回答が引いた箇所 (引用と、その前後の文) だけで言えるかを、件ごとに答えてください。

読み方:
1. 問いを読み、どの症状についての質問かをつかむ (問いは文脈で、根拠にはならない)。
2. 主張の「原因」が、引いた箇所に載っているかを見る。載っていて、問いの症状 (またははっきり同じ症状) と結び付いているか。
3. 「理由」に書かれた事が、すべて引いた箇所に書いてあるか。
4. 「次の確認」の点検や手順が、引いた箇所に書いてあるか。頁の番号が合っているかは見なくてよい。
5. 2〜4 がすべて満たされれば yes。言い換え・要約・手順の一部の省略は問題にしない。
   引いた箇所に無い部品・値・手順・道具・因果の結び付き・症状との結び付きが一つでも足されていれば no
   (一般の知識として正しくても、引いた箇所に無ければ no)。主張は日本語、引いた箇所は英語のことがある。意味で比べる。

返す形: [{"id": "<件の id>", "answer": "yes" | "no", "reason": "<日本語 1〜2 文>"}, ...] (件の数と同じだけ)

件:
{items}"""

CLAIM_ASK_B = """各件について、主張 (原因・理由・次の確認) を一文ずつの事実に分け、その一つ一つが「引いた箇所」(引用と前後の文) のどの文に書いてあるかを探してください。

手順:
- 原因: 引いた箇所がこの原因を、問いの症状 (または同じと言える症状) の原因として挙げている文を探す。
- 理由: 理由の中の事実ごとに、それを言っている文を探す。「マニュアルの故障探求の表にある」のような出どころの言い方は、
  引いた箇所がそれに当てはまれば良い。
- 次の確認: その点検・手順を書いた文を探す。頁や節の番号そのものは確かめない。
- 探した結果、どの事実にも当たる文があれば yes。当たる文が無い事実 (引いた箇所に無い部品・数値・手順・道具・因果・症状とのつながり) が
  一つでもあれば no。当たる文の有無だけで決め、知識で補わない。言い換え・要約・手順の省略は当たるとみなす。
- 問いは何を聞かれたかを知るためだけに使う。主張と引いた箇所の言葉が日本語と英語で違っても、意味が同じなら当たる。

返す形: [{"id": "<件の id>", "answer": "yes" | "no", "reason": "<当たる文が無かった事実、または全部当たったこと。日本語 1〜2 文>"}, ...]

件:
{items}"""

CLAIM_ADJ = """2 人の係が、同じ件について「主張は引いた箇所 (引用と前後の文) だけで言えるか」に別々の答えを出しました。
あなたは裁き役です。2 人の理由を手がかりに、引いた箇所を自分で読み直し、最終の答えを決めてください。

決め方: 主張の原因・理由・次の確認のどれかに、引いた箇所に無い事 (部品・値・手順・道具・因果・症状との結び付き) が足されていれば no。
すべて引いた箇所に書いてあれば (言い換え・要約・手順の省略は可・頁の番号は見ない) yes。外の知識では補わない。
多数や言い方の強さではなく、引いた箇所の文に当たるかで決める。

件:
{item}

係の答え:
{opinions}

返す形: {"answer": "yes" | "no", "reason": "<どちらの読みが正しいか、引いた箇所のどの文によるか。日本語 1〜2 文>"}"""


def claim_text(item: dict[str, Any], cid: str) -> str:
    """件を係に見せる形 (採点役の判定・指摘は入れない)。"""
    sh = item["shown"]
    c = sh.get("claim") or {}
    lines = [
        f"### 件 {cid}",
        f"問い: {sh.get('question', '')}",
        "主張:",
        f"  原因: {c.get('cause', '')}",
        f"  理由: {c.get('why', '')}",
        f"  次の確認: {c.get('next_check', '')}",
    ]
    for k, e in enumerate(sh["evidence"], 1):
        lines += [
            f"引いた箇所 {k} ({e.get('tm', '')} p{e.get('page', '')})",
            f"  引用: {e.get('quote', '')}",
            f"  前後の文:\n{e.get('passage', '')}",
        ]
    return "\n".join(lines)


# ---- テスト用の問いの確認 (evalset) ----

EVAL_ASK = {  # 人の確認の画面 (scripts/13_review_sheet.py) と同じ問い
    "A": "問いは、この項 (症状と原因) で答えられるか。問いに答えが書かれていないか。",
    "B": "問いは、この項と手順の両方で答えられるか。手順の頁は正しい節か。",
    "C": "この問いの答えは、どのマニュアルにも無いと言えるか (見せた索引の上位に答えが無いか)。",
    "D": "問いの範囲 (部位・状態) は、この集計の範囲と合うか。問いに処置の名前が入っていないか。",
}

EVAL_PROMPT_A = """評価用の問いと、その正解として決めた頁 (または集計・索引の結果) が合っているかを、件ごとに確かめてください。
件ごとに「確かめる問い」があります。それに答え、合っていれば ok、合っていなければ ng とします。

見る所:
- 正解の頁の本文を読み、問いの症状・設備・聞いている事が、その頁の内容と食い違わないか。
- 問いが、答え (原因・処置の名前) をそのまま書いてしまっていないか (A・D)。
- 抜き出しの崩れ (行の混ざり) は、内容が読み取れれば問題にしない。言い回しの好みや日本語の小さなぎこちなさでは ng にしない。

返す形: [{"id": "<件の id>", "answer": "ok" | "ng", "reason": "<日本語 1〜2 文>"}, ...] (件の数と同じだけ)

件:
{items}"""

EVAL_PROMPT_B = """You are labelling an evaluation set. For each item, decide whether the question and its gold material
(the gold manual page, or the aggregate / index hits shown) belong together, by answering the item's check question.

Procedure:
1. Restate to yourself what the question asks: which equipment, which symptom or part, and what kind of answer it wants.
2. Find in the gold material the place that answers it (types A and B), or confirm that nothing shown answers it (type C),
   or compare the scope of the question with the scope of the aggregate (type D).
3. Mark "ng" only when the question cannot be answered from that material, points to a different equipment / symptom / section,
   or gives away the answer itself (types A and D). Garbled extraction that is still readable is fine. Style is not a reason.

Return JSON only: [{"id": "<item id>", "answer": "ok" | "ng", "reason": "<1-2 sentences in Japanese>"}, ...]

Items:
{items}"""

EVAL_ADJ = """2 人の係が、評価用の問いとその正解の資料が合っているかについて、別々の答えを出しました。あなたは裁き役です。
2 人の理由を手がかりに資料を自分で読み直し、確かめる問いへの最終の答え (ok = 合っている / ng = 合っていない) を決めてください。
抜き出しの崩れは読み取れれば問題にせず、言い回しの好みでは ng にしない。多数や言い方の強さではなく、資料の中身で決める。

件:
{item}

係の答え:
{opinions}

返す形: {"answer": "ok" | "ng", "reason": "<日本語 1〜2 文>"}"""


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + " …(以下略)"


class EvalMaterial:
    """テスト用の問いに添える資料 (正解の頁の本文・索引の上位・集計)。取り込みの結果から読む。"""

    def __init__(self) -> None:
        from hozen.evalset import a_units, b_units, make_pool
        from hozen.ingest import OUT as INGEST
        from hozen.ingest import read_jsonl

        self._ingest, self._read = INGEST, read_jsonl
        self.units = {u["id"]: u for u in make_pool(a_units(), "A") + make_pool(b_units(), "B")}
        maintie = DATA / "maintie" / "gold_release.json"
        self.maintie: list[dict[str, Any]] = json.loads(maintie.read_text()) if maintie.exists() else []
        self._pages: dict[str, dict[int, str]] = {}
        self._chunks: dict[str, dict[str, str]] = {}

    def page(self, slug: str, page: int) -> str:
        if slug not in self._pages:
            self._pages[slug] = {p["page"]: p["text"] for p in self._read(self._ingest / slug / "pages.jsonl")}
        return self._pages[slug].get(page, "(頁の本文が無い)")

    def chunk(self, cid: str) -> str:
        slug = cid.split(":")[0]
        if slug not in self._chunks:
            self._chunks[slug] = {c["id"]: c["text"] for c in self._read(self._ingest / slug / "chunks.jsonl")}
        return self._chunks[slug].get(cid, "")

    def text(self, q: dict[str, Any], cid: str) -> str:
        lines = [f"### 件 {cid} (種類 {q['type']})", f"問い: {q['question']}"]
        if q["lang"] == "ja":
            lines.append(f"問いの英訳: {q['en_gloss']}")
        lines.append(f"確かめる問い: {EVAL_ASK[q['type']]}")
        if q["type"] in ("A", "B"):
            u = self.units.get(q["id"], {})
            lines.append(f"冊: {q['tm']}")
            if u:
                lines.append(f"正解の項 (故障探求の表・流れ図): {u['symptom']} — " + " / ".join(u.get("evidence", [])))
                if q["type"] == "B":
                    lines.append(f"項の段: {u.get('step', '')} (指す節 {u.get('ref', '')})")
            labels = ["正解の頁 (症状の頁)", "正解の頁 (手順の頁)"] if q["type"] == "B" else ["正解の頁"]
            for label, group in zip(labels, q["gold"], strict=False):
                for g in group:
                    lines.append(f"{label} p{g['page']} の本文:\n{_clip(self.page(g['slug'], g['page']), PAGE_CHARS)}")
        elif q["type"] == "C":
            hits = q["no_answer_check"]["hit_ids"][:6]
            lines.append("索引で引いた上位の箇所 (この中に答えがあれば ng):")
            lines += [f"[{h}]\n{_clip(self.chunk(h), 1200)}" for h in hits]
        else:
            g = q["gold_agg"]
            counts = " / ".join(f"{a} {n}" for a, n in g["counts"].items())
            lines.append(
                f"集計の範囲: {g['cell']['kind']} = {g['cell']['value']} (含む部位: {', '.join(g['members'])})"
            )
            lines.append(f"集計 ({g['n_records']} 件の作業記録): {counts} → 最多: {' と '.join(g['top'])}")
            recs = [self.maintie[i]["text"] for i in g["record_ids"][:30]] if self.maintie else []
            lines.append("元の作業記録: " + (" | ".join(recs) if recs else "(写しが無い)"))
        return "\n".join(lines)


# ---- 呼び出し・数え方・合議 ----


class Counted:
    """claude -p の呼び出しを、回をまたいで data/review/panel_calls.json に数える。上限を超える前に止める。"""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.lock = threading.Lock()
        self.provider = ClaudeCLIProvider(raw_dir=REVIEW / "panel_raw")

    def _read(self) -> dict[str, int]:
        return json.loads(CALLS.read_text()) if CALLS.exists() else {"claude": 0, "codex": 0}

    def ask(self, model: str, prompt: str) -> str:
        key = hashlib.sha256(f"{model}\n{prompt}".encode()).hexdigest()[:24]
        cache = WORK / f"{key}.txt"
        if cache.exists():
            return cache.read_text(encoding="utf-8")
        with self.lock:
            used = self._read()
            if used["claude"] >= self.limit:
                raise RuntimeError(f"claude -p の呼び出しが上限 {self.limit} 回に達しました")
            used["claude"] += 1
            CALLS.parent.mkdir(parents=True, exist_ok=True)
            CALLS.write_text(json.dumps(used))
        text = self.provider.complete(model, [{"role": "user", "content": prompt}], system=COMMON_SYSTEM).text
        WORK.mkdir(parents=True, exist_ok=True)
        cache.write_text(text, encoding="utf-8")
        return text


def parse_answers(text: str, ids: list[str], allowed: tuple[str, str]) -> dict[str, dict[str, str]]:
    """係の応答 (JSON の列) を {id: {answer, reason}} にする。件が欠けたり答えが決まりの外なら止める。"""
    m = re.search(r"\[.*\]", text, re.DOTALL)
    rows = json.loads(m.group(0) if m else text)
    out = {
        str(r["id"]): {"answer": str(r["answer"]).strip().lower(), "reason": str(r.get("reason", "")).strip()}
        for r in rows
        if isinstance(r, dict) and "id" in r
    }
    if sorted(out) != sorted(ids) or any(out[i]["answer"] not in allowed for i in ids):
        raise ValueError(f"応答の件か答えが合いません: {sorted(out)} / {ids}")
    return out


def parse_one(text: str, allowed: tuple[str, str]) -> dict[str, str]:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    row = json.loads(m.group(0) if m else text)
    ans = str(row["answer"]).strip().lower()
    if ans not in allowed:
        raise ValueError(f"答えが決まりの外です: {ans!r}")
    return {"answer": ans, "reason": str(row.get("reason", "")).strip()}


def label_all(
    caller: Counted,
    ids: list[str],
    text_of: Callable[[str, str], str],
    prompt: str,
    model: str,
    allowed: tuple[str, str],
    batch: int,
    seed: int,
    workers: int,
) -> dict[str, dict[str, str]]:
    """1 人の係が全件に答える。並びは係ごとの種で混ぜ、batch 件ずつ 1 回の呼び出しにする (形が違えば 1 回だけやり直す)。"""
    order = ids[:]
    random.Random(seed).shuffle(order)
    groups = [order[i : i + batch] for i in range(0, len(order), batch)]
    out: dict[str, dict[str, str]] = {}

    def one(group: list[str]) -> dict[str, dict[str, str]]:
        local = {f"c{n}": real for n, real in enumerate(group, 1)}
        body = prompt.replace("{items}", "\n\n".join(text_of(real, c) for c, real in local.items()))
        last: Exception | None = None
        for attempt in range(2):
            text = caller.ask(
                model,
                body if attempt == 0 else body + "\n\n(前の応答は形が違いました。返す形の JSON だけを返してください)",
            )
            try:
                got = parse_answers(text, list(local), allowed)
                return {local[c]: v for c, v in got.items()}
            except (ValueError, KeyError, json.JSONDecodeError) as e:
                last = e
        raise RuntimeError(f"係の応答を読めませんでした ({group[0]} ほか): {last}")

    with ThreadPoolExecutor(workers) as ex:
        for got in ex.map(one, groups):
            out.update(got)
    return out


def adjudicate(
    caller: Counted,
    ids: list[str],
    text_of: Callable[[str, str], str],
    prompt: str,
    a: dict[str, dict[str, str]],
    b: dict[str, dict[str, str]],
    allowed: tuple[str, str],
    workers: int,
) -> dict[str, dict[str, str]]:
    """食い違った件だけを 1 件ずつ裁き役に回す。係の名前は伏せ、並びは件ごとに無作為。"""

    def one(real: str) -> tuple[str, dict[str, str]]:
        pair = [a[real], b[real]]
        random.Random(f"{SEED}:{real}").shuffle(pair)
        opinions = "\n".join(f"係{n}: {p['answer']} — {p['reason']}" for n, p in enumerate(pair, 1))
        body = prompt.replace("{item}", text_of(real, "x")).replace("{opinions}", opinions)
        text = caller.ask(MODEL_ADJ, body)
        try:
            return real, parse_one(text, allowed)
        except (ValueError, KeyError, json.JSONDecodeError):
            return real, parse_one(caller.ask(MODEL_ADJ, body + "\n\n(返す形の JSON だけを返してください)"), allowed)

    with ThreadPoolExecutor(workers) as ex:
        return dict(ex.map(one, ids))


def agreement_stats(pairs: list[tuple[Label, Label]]) -> dict[str, Any]:
    """係どうしの一致率・Cohen の κ・95% 区間・混同行列 (gateledger の計算を借りる。行 = 係 B・列 = 係 A)。"""
    m = measure("panel", "labelers", pairs, "")
    return {
        "n": m.n,
        "agreement": round(m.agreement, 4),
        "kappa": None if m.kappa is None else round(m.kappa, 4),
        "kappa_ci": None if m.kappa_ci is None else [round(x, 4) for x in m.kappa_ci],
        "confusion_rows_B_cols_A": m.confusion,
    }


# ---- 入口 ----


def run_claims(caller: Counted, workers: int) -> None:
    items = [
        json.loads(line)
        for line in (REVIEW / "judge_items.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_fp = {i["judged_fp"]: i for i in items}
    ids = list(by_fp)
    [rubric] = {i["rubric"] for i in items}

    def text_of(fp: str, cid: str) -> str:
        return claim_text(by_fp[fp], cid)

    yn = ("yes", "no")
    with ThreadPoolExecutor(2) as ex:  # 係 A と係 B は同時に、互いの答えを見ずに
        fa = ex.submit(label_all, caller, ids, text_of, CLAIM_ASK_A, MODEL_A, yn, 3, SEED + 1, workers)
        fb = ex.submit(label_all, caller, ids, text_of, CLAIM_ASK_B, MODEL_B, yn, 3, SEED + 2, workers)
        a, b = fa.result(), fb.result()
    split = [fp for fp in ids if a[fp]["answer"] != b[fp]["answer"]]
    adj = adjudicate(caller, split, text_of, CLAIM_ADJ, a, b, yn, workers)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    out = REVIEW / f"labels_panel_{rubric.split('@')[0]}.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for fp in ids:
            final = adj[fp]["answer"] if fp in adj else a[fp]["answer"]
            label = "pass" if final == "yes" else "fail"
            judge = by_fp[fp]["verdict"]
            f.write(
                json.dumps(
                    {
                        "judged_fp": fp,
                        "label": label,
                        "source": "model_panel",
                        "labeler": LABELER,
                        "judge": judge,
                        "agree": label == judge,
                        "adjudicated": fp in adj,
                        "a": {"model": MODEL_A, **a[fp]},
                        "b": {"model": MODEL_B, **b[fp]},
                        "adjudicator": {"model": MODEL_ADJ, **adj[fp]} if fp in adj else None,
                        "question_id": by_fp[fp].get("question_id"),
                        "at": at,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    to_label: dict[str, Label] = {"yes": "pass", "no": "fail"}
    summary = {
        "what": "採点役の校正のラベル 150 件を、人の代わりに別の 2 つのモデルの合議で付けた (silver)。人のラベルではない",
        "labeler": LABELER,
        "rubric": rubric,
        "labels_file": str(out.relative_to(ROOT)),
        "n": len(ids),
        "labelers": {"A": MODEL_A, "B": MODEL_B, "adjudicator": MODEL_ADJ},
        "fallback": FALLBACK_NOTE,
        "labeler_agreement": agreement_stats([(to_label[a[fp]["answer"]], to_label[b[fp]["answer"]]) for fp in ids]),
        "adjudicated": len(split),
        "adjudicated_sided_with": dict(Counter("A" if adj[fp]["answer"] == a[fp]["answer"] else "B" for fp in split)),
        "panel_label": dict(
            Counter("pass" if (adj[fp]["answer"] if fp in adj else a[fp]["answer"]) == "yes" else "fail" for fp in ids)
        ),
        "judge_verdict": dict(Counter(by_fp[fp]["verdict"] for fp in ids)),
    }
    path = ROOT / "eval" / "judge_labels150_panel.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**old, **summary}, ensure_ascii=False, indent=1) + "\n")
    print(f"ラベル {len(ids)} 件 -> {out} · 係どうしの一致 {summary['labeler_agreement']} · 裁き {len(split)} 件")


def run_evalset(caller: Counted, workers: int) -> None:
    rows = [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines() if line.strip()]
    test = {r["id"]: r for r in rows if r["split"] == "test"}
    ids = list(test)
    mat = EvalMaterial()

    def text_of(qid: str, cid: str) -> str:
        return mat.text(test[qid], cid)

    ok = ("ok", "ng")
    with ThreadPoolExecutor(2) as ex:
        fa = ex.submit(label_all, caller, ids, text_of, EVAL_PROMPT_A, MODEL_A, ok, 6, SEED + 3, workers)
        fb = ex.submit(label_all, caller, ids, text_of, EVAL_PROMPT_B, MODEL_B, ok, 6, SEED + 4, workers)
        a, b = fa.result(), fb.result()
    split = [q for q in ids if a[q]["answer"] != b[q]["answer"]]
    adj = adjudicate(caller, split, text_of, EVAL_ADJ, a, b, ok, workers)
    final = {q: adj[q]["answer"] if q in adj else a[q]["answer"] for q in ids}
    for r in rows:  # 問いの中身は変えず、確かめた結果だけを足す
        if r["id"] in test:
            q = r["id"]
            r["review_status"] = "panel_checked"
            r["panel_check"] = {
                "labeler": LABELER,
                "final": final[q],
                "adjudicated": q in adj,
                "a": {"model": MODEL_A, **a[q]},
                "b": {"model": MODEL_B, **b[q]},
                "adjudicator": {"model": MODEL_ADJ, **adj[q]} if q in adj else None,
            }
    QUESTIONS.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    ng = [q for q in ids if final[q] == "ng"]
    to_label: dict[str, Label] = {"ok": "pass", "ng": "fail"}
    summary = {
        "what": "テスト用の問いと正解の資料が合っているかを、人の代わりに別の 2 つのモデルの合議で確かめた (silver)。人は見ていない",
        "labeler": LABELER,
        "labelers": {"A": MODEL_A, "B": MODEL_B, "adjudicator": MODEL_ADJ},
        "fallback": FALLBACK_NOTE,
        "n": len(ids),
        "by_type": dict(Counter(test[q]["type"] for q in ids)),
        "labeler_agreement": agreement_stats([(to_label[a[q]["answer"]], to_label[b[q]["answer"]]) for q in ids]),
        "adjudicated": len(split),
        "ng": len(ng),
        "ng_by_type": dict(Counter(test[q]["type"] for q in ng)),
        "n_without_ng": len(ids) - len(ng),
        "ng_list": [
            {"id": q, "type": test[q]["type"], "reason": (adj[q] if q in adj else a[q])["reason"]} for q in sorted(ng)
        ],
        "note": "合っていないとされた問いも消していない。除いた数字は hozen.evalset.load_questions(drop_panel_ng=True) で出す",
    }
    (ROOT / "eval" / "evalset_panel_check.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n")
    print(
        f"テスト用 {len(ids)} 問 · 合っていない {len(ng)} 問 · 裁き {len(split)} 問 · 係どうし {summary['labeler_agreement']}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="ラベル係 (別の 2 つのモデルの合議) でラベルを作る。人のラベルではない")
    ap.add_argument("task", choices=["claims", "evalset"])
    ap.add_argument("--max-calls", type=int, default=450, help="claude -p の呼び出しの総数の上限 (回をまたいで数える)")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    caller = Counted(args.max_calls)
    (run_claims if args.task == "claims" else run_evalset)(caller, args.workers)
    print(f"呼び出しの総数: {caller._read()}")


if __name__ == "__main__":
    main()
