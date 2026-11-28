"""機械的なゲート (設計書 §4.4 の G1・G2・G4)。LLM を使わず、同じ入力に必ず同じ結果を返す。

どれも gateledger の Gate の check の形 `check(output, stage_input) -> 指摘の list` で呼べる。指摘が空なら合格。
指摘を作る関数とは別に、指摘に従って回答を直す関数 (落とす・足す) を置く。直すのは最後のステージ (hozen.ask) で、
ゲートは指摘を記録するだけにする (落ちた時の扱いは Pipeline に登録する側が決める)。
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from typing import Any

Chunk = dict[str, Any]  # 索引の塊 1 つ (hozen.search の結果の 1 件と同じ形)

# G1: 密ベクトルの類似度の最大値のしきい値 (Titan v2・元の問い)。開発用の答えのある 43 問を 1 問も打ち切らない値
# (誤って打ち切る率 2% 以下 = 43 問中 0 問)。答えの無い開発用 22 問のうち 2 問をここで止める (eval/fusion_dev.json)。
MIN_TOP_SIM = 0.353
MIN_QUOTE_WORDS = 3  # 1〜2 語の引用はどの塊にもありうるので、出典の証拠にならない

_WARN_HEAD = re.compile(r"^(WARNING|CAUTION)S?$")
_BLOCK_END = re.compile(r"^(WARNINGS?|CAUTIONS?|NOTES?)$|^\(?[a-z0-9]{1,2}[.)](\s|$)|^Step \d")
_WARN_WORDS = 60
_PARA_HEAD = re.compile(r"^\d+(\.\d+)+\.?(\s|$)|^\d+-\d+\.?(\s|$)")  # 3.3.8 / 3-12. で始まる行
_REF_END = re.compile(r"(?i)\b(paragraphs?|para\.?|refer to|see)\s*$")  # 前の行がこれで終われば、番号は参照の折り返し


def norm(text: str) -> str:
    """照合用: 小文字にし、空白 (PDF の改行を含む) と引用符の違いをそろえる。"""
    text = text.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return " ".join(text.split())


# ---- G1 根拠は足りるか ----


def grounds_findings(
    top_sim: float, named_equipment: str | None, equipment: list[str], asks_work_orders: bool = False
) -> list[str]:
    """調査へ進まず「根拠なし」を返すべき理由。空なら進む。

    RRF の点は順位から作る値で高さに意味が無いので使わず、密ベクトルの類似度の最大値で見る。
    作業記録を聞く問い (種類 D の形) は、根拠がマニュアルでなく作業記録なので、類似度と設備の判定を当てない
    (開発用の D 11 問で決めた: 部位の名前を設備と読む・マニュアルとの類似度が線より低い、の 2 つで止まっていた)。
    """
    if asks_work_orders:
        return []
    reasons = []
    if top_sim < MIN_TOP_SIM:
        reasons.append(f"いちばん近い塊でも類似度 {top_sim:.3f} (しきい値 {MIN_TOP_SIM})")
    if named_equipment and not equipment:
        reasons.append(f"問いの設備 {named_equipment!r} は、取り込んだ 18 冊のどれにも当たらない")
    return reasons


# ---- G2 引用の照合 ----


def quote_findings(answer: dict[str, Any], chunks: Iterable[Chunk]) -> list[dict[str, Any]]:
    """各原因の引用が、指した塊の文字に実在し、頁が塊の頁の範囲に入るか。崩れた回答の形もここで指す。"""
    if "parse_error" in answer:
        return [{"reason": "回答が JSON として読めない", "text": answer["parse_error"]}]
    by_id = {c["id"]: c for c in chunks}
    findings: list[dict[str, Any]] = []
    for cause in answer.get("causes", []):
        name = cause.get("cause", "")
        evidence = cause.get("evidence") or []
        if not evidence:
            findings.append({"cause": name, "reason": "引用が 1 つも無い"})
        for ev in evidence:
            reason = _evidence_problem(ev, by_id)
            if reason:
                findings.append(
                    {"cause": name, "source_id": ev.get("source_id"), "quote": ev.get("quote"), "reason": reason}
                )
    return findings


def _evidence_problem(ev: dict[str, Any], by_id: dict[str, Chunk]) -> str | None:
    chunk = by_id.get(str(ev.get("source_id")))
    if chunk is None:
        return "渡していない塊の id を指している"
    quote = norm(str(ev.get("quote") or ""))
    if len(quote.split()) < MIN_QUOTE_WORDS:
        return f"引用が {MIN_QUOTE_WORDS} 語より短い"
    if quote not in norm(chunk["text"]):
        return "引用の文が、指した塊に無い"
    page = ev.get("page")
    if not isinstance(page, int) or not chunk["page_start"] <= page <= chunk["page_end"]:
        return f"頁 {page} が塊の頁 ({chunk['page_start']}〜{chunk['page_end']}) に入らない"
    return None


def drop_unquoted(answer: dict[str, Any], chunks: Iterable[Chunk]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """G2 の直しの後にも残った不一致を落とす。(残す原因, 落とした原因) を返す。

    引用 1 つずつを見て、合わない引用だけを外す。引用が 1 つも残らない原因は落とす。
    """
    by_id = {c["id"]: c for c in chunks}
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for cause in answer.get("causes", []):
        good = [ev for ev in cause.get("evidence") or [] if _evidence_problem(ev, by_id) is None]
        if good:
            kept.append(cause | {"evidence": good})
        else:
            dropped.append(cause)
    return kept, dropped


# ---- G4 警告文の引き継ぎ ----


def warnings_for(chunk: Chunk, quote: str) -> list[str]:
    """引用の位置で効いている WARNING / CAUTION の文。引用が塊に無ければ空。

    マニュアルの警告は、その後ろの手順に掛かる。だから引用より前にあり、間に段落の番号 (3.3.8・3-12.) を挟まない警告だけを
    数える。本文の警告は見出しの行の後ろを次の見出しか手順の印まで、表の行は Warning: の行。
    """
    raw = chunk["text"].splitlines()
    joined, starts = "", []
    active: list[str] = []
    in_force: list[list[str]] = []
    for i, line in enumerate(raw):
        heading, warning = _warning_at(raw, i)
        text = norm(line)
        if heading:
            active = []
        if warning:
            active = [*active, warning]
        if text:
            starts.append(len(joined))
            in_force.append(active)
            joined += text + " "
    at = joined.find(norm(quote))
    if at < 0:
        return []
    return list(dict.fromkeys(in_force[bisect_right(starts, at) - 1]))


def _warning_at(lines: list[str], i: int) -> tuple[bool, str | None]:
    """i 行目が (段落の番号の行か, 始まる警告文)。"""
    head = lines[i].strip()
    if head.startswith("Warning: "):  # 故障探求の表の行 (hozen.search の _rows_text)
        return False, "WARNING: " + head.removeprefix("Warning: ")
    if not _WARN_HEAD.match(head):
        wrapped_ref = i > 0 and bool(_REF_END.search(lines[i - 1].strip()))  # "refer to paragraph" + 改行 + "3.12.4."
        return bool(_PARA_HEAD.match(head)) and not wrapped_ref, None
    body: list[str] = []
    for nxt in lines[i + 1 :]:
        if _BLOCK_END.match(nxt.strip()) or len(body) >= _WARN_WORDS:
            break
        body += nxt.split()
    return False, f"{head.rstrip('S')}: {' '.join(body[:_WARN_WORDS])}" if body else None


def missing_warnings(answer: dict[str, Any], chunks: Iterable[Chunk]) -> list[dict[str, Any]]:
    """原因の引用の位置で効いている警告文のうち、その原因の warnings に無い物。照合は警告の本文の先頭 6 語。"""
    by_id = {c["id"]: c for c in chunks}
    findings: list[dict[str, Any]] = []
    for cause in answer.get("causes", []):
        given = " ".join(norm(w) for w in cause.get("warnings") or [])
        seen: set[str] = set()
        for ev in cause.get("evidence") or []:
            source_id = str(ev.get("source_id"))
            if source_id not in by_id:
                continue
            for warning in warnings_for(by_id[source_id], str(ev.get("quote") or "")):
                head = " ".join(norm(warning.split(":", 1)[1]).split()[:6])
                if head not in given and warning not in seen:
                    seen.add(warning)
                    findings.append({"cause": cause.get("cause", ""), "source_id": source_id, "warning": warning})
    return findings


def add_warnings(causes: list[dict[str, Any]], missing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """G4 の指摘の警告文を、元の文のまま原因の warnings の末尾へ足す。"""
    out = []
    for cause in causes:
        extra = [m["warning"] for m in missing if m["cause"] == cause.get("cause", "")]
        out.append(cause | {"warnings": list(dict.fromkeys([*(cause.get("warnings") or []), *extra]))})
    return out
