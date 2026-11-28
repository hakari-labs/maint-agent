"""故障探求の表 (I3a)。LLM を使わず、語の座標から行 {symptom, test, cause, action, warning} を作る。

頁の型は列の見出しの並びで決める (12 冊の表の頁 47 頁を見て分けた・2026-11-27):
- stepped: MALFUNCTION / TEST OR INSPECTION / CORRECTIVE ACTION が縦に段で並ぶ手順形式 (Step N)。週 1 の字下げ解析。
- columns: 同じ 3 つの見出しが横に並ぶ 3 列の表。見出しの x で列に割る。
- cause_remedy: Cause / Remedy の 2 列 (TM 5-685)。症状は大文字の見出し行。2 段組の頁の片側にある。
- 見出しが無い頁は小さな流れ図なので、I3b (LLM) へ回す。

照合 (`missing_cells`) は、各セルの語がその頁の文字の層に、順に近くで並んでいるかを見る。
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter

WARN = re.compile(r"^(WARNING|CAUTION|NOTE)$")
STEP = re.compile(r"^Step\s*[,.'’]?\s*\d+")  # "Step ,1." のような読み取りの崩れも拾う
NUM = re.compile(r"^(\d+)\.(\s|$)")
MAL_NUM = re.compile(r"^\d+\.\s+[A-Z]{2}")  # 段付きの表の故障の行 ("2. LOW PRESSURE ...")
SUB = re.compile(r"^([a-z]\.|\(\d+\))\s")  # 処置の中の小さな歩 (a. / (1))
SECTION = re.compile(r"^(\d+-\d+\.(\s+[A-Z][a-z]|$)|Section\s+[IVX]+\.)")  # 本文の節の見出し ("3-7. General")
ENUM = re.compile(
    r"^(Step\s*[,.'’]?\s*\d+\.?|\d+\.|[a-z]\.|\(\d+\))\s*"
)  # 照合の前に外す番号の印 (配置の印で、中身ではない)
FOOTER = re.compile(r"^(\d+-\d+(\s|$)|Change\b|TM\b|TO\b|NAVFAC)")
# 列の見出しは大文字の行そのもの (本文の "corrective actions..." を見出しと取り違えない)
HDR = {
    "M": re.compile(r"^MALFUNCTION$"),
    "T": re.compile(r"^TEST\s+OR\s+INSPECTION$"),
    "A": re.compile(r"^CORRECTIVE\s+ACTION$"),
    "C": re.compile(r"^Cause$"),
    "R": re.compile(r"^Remedy$"),
}
ROW_GAP = 15  # これより広い縦の間隔は、同じセルの折り返しではない (行の高さは 11〜12pt)


def page_lines(page) -> list[dict]:
    """PyMuPDF の語を (block, line) でまとめた行。{y, x0, x1, t}。上から、左から。
    同じ行でも語の間が 15pt 以上空いた所では割る (隣の列の文字が 1 行に入る冊がある・TM 5-685)。"""
    groups: dict[tuple, list] = {}
    for w in page.get_text("words"):
        groups.setdefault((w[5], w[6]), []).append(w)
    out = []
    for ws in groups.values():
        ws.sort(key=lambda w: w[0])
        run = [ws[0]]
        for w in ws[1:] + [None]:
            if w is not None and w[0] - run[-1][2] < 15:
                run.append(w)
                continue
            out.append(
                dict(
                    y=round(run[0][1], 1),
                    x0=round(run[0][0], 1),
                    x1=round(run[-1][2], 1),
                    t=" ".join(x[4] for x in run),
                )
            )
            run = [w]
    return sorted(out, key=lambda r: (r["y"], r["x0"]))


def headers(lines: list[dict]) -> dict[str, dict]:
    return {k: l for k, rx in HDR.items() for l in lines if rx.match(l["t"].strip())}


def layout(lines: list[dict]) -> str | None:
    h = headers(lines)
    if {"M", "T", "A"} <= h.keys():
        return "columns" if abs(h["M"]["y"] - h["A"]["y"]) < 4 else "stepped"
    if {"C", "R"} <= h.keys() and abs(h["C"]["y"] - h["R"]["y"]) < 4:
        return "cause_remedy"
    return None


def extract(page) -> tuple[str | None, list[dict]]:
    """1 頁の表を行にする。型が分からない頁は (None, [])。"""
    lines = page_lines(page)
    kind = layout(lines)
    if kind == "stepped":
        return kind, stepped(lines)
    if kind == "columns":
        return kind, columns(lines)
    if kind == "cause_remedy":
        return kind, cause_remedy(lines, page.rect.width)
    return None, []


FIELDS = ("group", "symptom", "test", "cause", "action", "warning")


def _row(symptom="", test="", cause="", action="", warning="") -> dict:
    return dict(group="", symptom=symptom, test=test, cause=cause, action=action, warning=warning)


def stepped(lines: list[dict]) -> list[dict]:
    """字下げの階層で 故障 / 試験 (Step N.) / 処置 に割る (週 1 の anchored・41/41)。
    同じ高さの行は左から結合する (番号 "3." と見出しが別の行になる冊がある)。
    処置 = 直前の Step の字下げより 20pt 以上深い行。同じ塊の折り返しは縦の間隔 (15pt 未満) で判断する。
    WARNING / CAUTION / NOTE の塊は、次の手順の行の warning に付ける (処置と取り違えない)。"""
    hdr = next((l for l in lines if HDR["A"].match(l["t"].strip())), None)
    if not hdr:
        return []
    body = [l for l in lines if hdr["y"] + 4 < l["y"] < 740 and not FOOTER.match(l["t"])]
    left = min((l["x0"] for l in body), default=0)
    # 表の後ろに続く本文の節は入れない (節の見出しは左端から始まる。処置の中の "para 4-93." の折り返しと分ける)
    end = next((l["y"] for l in body if SECTION.match(l["t"]) and l["x0"] < left + 5), None)
    body = [l for l in body if end is None or l["y"] < end - 1]
    merged: list[dict] = []
    for l in sorted(body, key=lambda l: (l["y"], l["x0"])):
        # 故障の行と同じ高さに Step の行が並ぶ冊がある (TM 55-1905-217-12)。それは結合しない
        if (
            merged
            and abs(l["y"] - merged[-1]["y"]) < 3.5
            and not (STEP.match(l["t"]) and MAL_NUM.match(merged[-1]["t"]))
        ):
            m = merged[-1]
            if l["x0"] > m["x0"]:
                m["t"] += " " + l["t"]
            else:
                m["t"], m["x0"] = l["t"] + " " + m["t"], l["x0"]
        else:
            merged.append(dict(l))

    units: list[dict] = []
    sx = last_y = None
    group = ""
    for l in merged:
        t, x = l["t"].strip(), l["x0"]
        gap = l["y"] - last_y if last_y is not None else 99
        last_y = l["y"]
        prev = units[-1] if units else None
        if WARN.match(t):
            units.append(dict(k="warn", t=t, x=x))
            continue
        if (
            prev
            and prev["k"] == "warn"
            and (gap < ROW_GAP or WARN.match(prev["t"]))
            and not STEP.match(t)
            and not MAL_NUM.match(t)
        ):
            prev["t"] += " " + t  # 警告の本文 (見出しの直後の 1 塊と、その折り返し)
            continue
        if t.isupper() and not t[0].isdigit() and len(t.split()) <= 4 and x > left + 100:
            group = t  # 中央に置いた系統の見出し (ALTERNATOR など)。続く行の group に入れる
            continue
        if STEP.match(t):
            kind, sx = "test", x
        elif prev and prev["k"] == "mal" and gap >= ROW_GAP and x > prev["x"] + 10:
            kind, sx = "test", x  # Step の印の無い試験 (故障の行のすぐ下で、一段深い行)
        elif sx is not None and x >= sx + 20:
            kind = "act"
        elif sx is not None and x >= sx - 10 and prev and prev["k"] == "test" and gap < ROW_GAP:
            prev["t"] += " " + t
            continue
        else:
            kind = "mal"
        if (
            prev
            and prev["k"] == kind
            and (kind == "mal" and gap < ROW_GAP or kind == "act" and (gap < ROW_GAP or SUB.match(t)))
        ):
            prev["t"] += " " + t
        else:
            units.append(dict(k=kind, t=t, x=x, group=group))

    # 警告は次に来る手順 (試験か処置) に付ける。処置の後ろ・次の故障の前にある警告は、その手順の物。
    rows: list[dict] = []
    mal = warn = ""
    cur: dict | None = None
    for u in units:
        k = u["k"]
        if k == "warn":
            warn = (warn + "\n" + u["t"]).strip()
            continue
        if k == "mal":
            if cur is not None:
                cur["warning"] = _join(cur["warning"], warn)
                warn = ""
            mal, cur = u["t"], None
            continue
        if k == "test" or cur is None:
            cur = _row(mal, u["t"]) if k == "test" else _row(mal, action=u["t"])
            cur["group"] = u["group"]
            rows.append(cur)
        else:
            cur["action"] = (cur["action"] + " " + u["t"]).strip()  # 1 つの手順に処置が幾つもある
        cur["warning"] = _join(cur["warning"], warn)
        warn = ""
    if warn and rows:
        rows[-1]["warning"] = _join(rows[-1]["warning"], warn)
    return rows


def _join(a: str, b: str) -> str:
    """警告は 1 つずつ改行で区切って持つ (照合も 1 つずつ)。"""
    return (a + "\n" + b).strip()


def anchored(rec: dict) -> list[list[list[str]]]:
    """週 1 の比べ (scripts/06) が使う形: [[故障, 試験, 処置], ...] を 1 つの表として返す。"""
    if not any(HDR["A"].match(l["t"].strip()) for l in rec["lines"]):
        return []
    return [[[r["symptom"], r["test"], r["action"]] for r in stepped(rec["lines"])]]


def _is_label(t: str) -> bool:
    """図の引き出しの札 (CIRCUIT BREAKERS など)。表の中身ではない。"""
    return t.isupper() and len(t.split()) <= 3 and not WARN.match(t)


def columns(lines: list[dict]) -> list[dict]:
    """3 列の表。見出しの x の少し左を列の境にする。試験の列で番号 (N.) か広い間隔が来たら新しい行。
    処置は、その行より上で始まった一番下の試験の行に付ける。番号が試験より先へ進む処置は、試験の無い行にする。"""
    h = headers(lines)
    x_test, x_act, y0 = h["T"]["x0"] - 15, h["A"]["x0"] - 15, h["M"]["y"] + 4  # 見出しが列の中央に寄る冊がある
    footer_y = max(l["y"] for l in lines) - 1  # 頁の一番下の行 (頁番号) は表ではない
    symptoms: list[str] = []
    rows: list[dict] = []
    last = [-99.0, -99.0, -99.0]
    warn, warn_open = "", False
    for l in lines:
        t, y = l["t"].strip(), l["y"]
        if y <= y0 or y >= footer_y or _is_label(t):
            continue
        col = 0 if l["x0"] < x_test else 1 if l["x0"] < x_act else 2
        new = y - last[col] > ROW_GAP or NUM.match(t)
        last[col] = y
        if col == 0:
            if new or not symptoms:
                symptoms.append(t)
            else:
                symptoms[-1] += " " + t
        elif col == 1:
            if WARN.match(t):
                warn, warn_open = t, True
            elif warn_open and not NUM.match(t):
                warn += " " + t
            elif new or not rows:
                rows.append(dict(_row(test=t, warning=warn), _sym=len(symptoms) - 1, _y=y))
                warn, warn_open = "", False
            else:
                rows[-1]["test"] += " " + t
        else:
            owner = next((r for r in reversed(rows) if r["_y"] <= y + 3), None)
            m, mo = NUM.match(t), owner and NUM.match(owner["test"])
            if owner is None or (m and mo and int(m.group(1)) > int(mo.group(1)) and owner["action"]):
                owner = dict(_row(), _sym=len(symptoms) - 1, _y=y)
                rows.append(owner)
            owner["action"] = (owner["action"] + " " + t).strip()
    for r in rows:
        r["symptom"] = symptoms[r.pop("_sym")] if symptoms else ""
        del r["_y"]
    return rows


def cause_remedy(lines: list[dict], width: float) -> list[dict]:
    """Cause / Remedy の 2 列 (TM 5-685)。表は 2 段組の頁の片側にあるので、見出しの側の段だけを読む。
    大文字だけの行は症状の見出し。原因の行が「.」で終わるか、縦に 15pt より空いたら、次の原因の行は新しい行。
    処置は、その高さより上で始まった一番下の原因の行に付ける。"""
    h = headers(lines)
    y0, mid = h["C"]["y"] + 4, width / 2
    left = h["C"]["x0"] < mid
    region = []
    for l in lines:
        if l["y"] <= y0 or not ((l["x0"] < mid - 5) if left else (l["x0"] > mid - 40)):
            continue
        if region and l["y"] - region[-1]["y"] > 30 or re.match(r"^\d+-\d+\.\s", l["t"]):
            break  # 表の終わり (次の節の見出しか大きな空き)
        region.append(l)
    # 見出しは列の中央に寄る頁と左に揃う頁がある。列の境は、行の頭の x の多い 2 か所から決める。
    starts = Counter(round(l["x0"] / 4) for l in region if not _is_symptom(l["t"].strip()))
    x_rem = max(b for b, _ in starts.most_common(2)) * 4 - 6
    rows: list[dict] = []
    symptom, cause_open, cause_y = "", False, -99.0
    for l in region:
        t, y = l["t"].strip(), l["y"]
        if _is_symptom(t):
            symptom, cause_open = t, False
        elif l["x0"] < x_rem:
            if cause_open and rows and y - cause_y <= ROW_GAP:
                rows[-1]["cause"] += " " + t
            else:
                rows.append(dict(_row(symptom, cause=t), _y=y))
            cause_open, cause_y = not t.endswith("."), y
        else:
            owner = next((r for r in reversed(rows) if r["_y"] <= y + 3 and r["symptom"] == symptom), None)
            if owner is None:
                owner = dict(_row(symptom), _y=y)
                rows.append(owner)
            owner["action"] = (owner["action"] + " " + t).strip()
    for r in rows:
        del r["_y"]
    return rows


def _is_symptom(t: str) -> bool:
    return t.isupper() and bool(re.search(r"[A-Z]{3}", t))


# ---- 照合: 文字の実在 ----


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


class PageText:
    """頁の文字の層。語の並びを 3 通り持つ: PyMuPDF の順 / 行末のハイフンで割れた語をつないだ物 / 行を上から並べた物。
    文字の層の順は冊ごとに違い、2 行にまたがるセルの間に別の列の文字が長く入ることがあるため。"""

    def __init__(self, text: str, lines_text: str = "") -> None:
        self._streams = []
        for variant in (text, re.sub(r"-\s*\n\s*", "", text), lines_text):
            pos: dict[str, list[int]] = {}
            for i, tok in enumerate(tokens(variant)):
                pos.setdefault(tok, []).append(i)
            self._streams.append(pos)

    def has(self, text: str, max_gap: int) -> bool:
        """text の語が、頁の中に同じ順で、間に挟まる語が max_gap 以下の間隔で並んでいるか。"""
        toks = tokens(text)
        return bool(toks) and any(_chain(toks, pos, max_gap) for pos in self._streams)


def _chain(toks: list[str], pos: dict[str, list[int]], max_gap: int) -> bool:
    reach = pos.get(toks[0], [])
    for tok in toks[1:]:
        reach = [
            q for q in pos.get(tok, []) if (i := bisect_left(reach, q - max_gap - 1)) < len(reach) and reach[i] < q
        ]
        if not reach:
            return False
    return bool(reach)


CELL_GAP = 20  # 表のセルは、同じ高さの別の列の行が文字の層の中で間に入る


def missing_cells(rows: list[dict], page: PageText) -> list[dict]:
    """頁の文字の層に無いセルを含む行の指摘。{row, field, text}。"""
    out = []
    for i, r in enumerate(rows):
        for field in FIELDS:
            for piece in r[field].split("\n") if r[field] else ():
                if not page.has(ENUM.sub("", piece), CELL_GAP):
                    out.append(dict(row=i, field=field, text=piece[:200]))
    return out
