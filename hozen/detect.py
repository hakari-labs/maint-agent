"""頁の文字から見分ける物: 配布の表示・第三者の著作権表示・故障探求の頁 (scripts/04 から移した)。"""

import re

DIST_A = re.compile(r"DISTRIBUTION\s+STATEMENT\s+A\b|public\s+release\W{0,4}\s*distribution\s+is\s+unlimi", re.I)
DIST_ANY = re.compile(r"DISTRIBUTION\s+STATEMENT\s+([A-F])", re.I)
NOT_SUBJECT = re.compile(
    r"not\W{0,4}sub-?\s*ject\W{0,3}to\s+copyright", re.I
)  # 政府の「著作権の対象外」の宣言は第三者の表示ではない
THIRD = re.compile(
    r"©|\(c\)\s*(?:19|20)\d{2}|copyright|all\s+rights\s+reserved|reproduced\s+by\s+permission|used\s+with\s+permission|courtesy\s+of",
    re.I,
)
# 故障探求の頁: (a) 表の見出し行 (b) 「TABLE x-y ... TROUBLESHOOTING」の表題行。目次の点線の行は除く。
TS_CAP = re.compile(r"^\s*TABLE\s+[\w\-\.]+\s*[\.:\-]?\s*[^\n.]{0,70}?TROUBLE\s*SHOOTING[^\n.]{0,30}$", re.I | re.M)
TS_COLS = re.compile(
    r"(malfunction|symptom)\W{0,12}(test\s+or\s+inspection|probable\s+cause|corrective)|test\s+or\s+inspection\W{0,12}corrective\s+action|problem\W{0,12}solution|symptom\W{0,20}problem",
    re.I | re.S,
)
TS_TITLE = re.compile(
    r"^\s*(?:Section\s+[IVX]+\.\s*)?(?:[A-Z0-9/\-\s\.\(\)&,]{0,40}T\s?R\s?O\s?U\s?B\s?L\s?E\s?S\s?H\s?O\s?O\s?T\s?I\s?N\s?G[A-Z0-9/\-\s\.\(\)&,]{0,40}|TROUBLESHOOTING[A-Za-z0-9/\-\s\.\(\)&,]{0,40})\s*$",
    re.M,
)  # 見出し行だけの頁 (手順形式の故障探求)
YESNO = re.compile(r"^\s*(?:Yes|No|OK|Not OK)\s*$", re.I | re.M)


def ts_kind(text: str) -> str | None:
    """故障探求の頁なら "table" か "flow" (Yes / No の印が 4 つ以上で列の見出しが無い頁)。"""
    if "......" in text[:600] and "TABLE" not in text[:600].upper():
        return None
    cap, cols = bool(TS_CAP.search(text)), bool(TS_COLS.search(text))
    if not (cap or cols):
        return None
    return "flow" if len(YESNO.findall(text)) >= 4 and not cols else "table"


def third_party_hits(text: str) -> list[str]:
    """第三者の著作権表示らしい箇所 (前後の文字つき)。政府の「対象外」の宣言は除く。"""
    text = NOT_SUBJECT.sub(" ", text)
    return [re.sub(r"\s+", " ", text[max(0, m.start() - 60) : m.end() + 60]) for m in THIRD.finditer(text)]
