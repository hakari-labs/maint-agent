"""I4 分割: 節の単位で塊にする。手順の歩と WARNING / CAUTION は、その次の塊と離さない。

塊は {id, slug, kind="text", section (章 > 節 > 段落の道筋), page_start, page_end, text, warning} を持つ。
頁の頭と足 (冊の 3 割以上の頁に出る同じ文) と目次の点線の行は捨てる。
"""

from __future__ import annotations

import re
from collections import Counter

MAX_WORDS = 300  # 塊の目安。手順の歩が続く時だけ 2 倍まで延ばす
MIN_WORDS = 80  # これより短い段落は次の段落とまとめる
CHAPTER = re.compile(r"^(CHAPTER|Chapter|APPENDIX|Appendix)\s+[0-9A-Z]{1,3}\b")
SECTION = re.compile(r"^(Section|SECTION)\s+[IVX]+\b")
PARA = re.compile(r"^(\d{1,2}-\d{1,3}\.|\d{1,2}(\.\d{1,3}){1,3}\.?)\s+[A-Z(]")  # 3-2. General / 4.8.25 I/O MODULE
STEP = re.compile(r"^(\d{1,2}\.|[a-z]\.|\(\d{1,2}\)|Step\s*\d+)\s")
WARN_HEAD = re.compile(r"^(WARNING|CAUTION|NOTE)S?\b")
LEADER = re.compile(r"(\.\s?){6,}")


def page_blocks(page) -> list[str]:
    """PyMuPDF の文字の塊 (段落に近い単位)。行の中の空白を詰め、行の切れ目は残す。
    2 段組の左右の行が 1 つの塊に交互に入っている物 (古い冊に多い) は、左の段・右の段の 2 つに分ける。
    表 (短いセルが並ぶ) は分けない。"""
    mid = page.rect.width / 2
    out = []
    for blk in page.get_text("dict")["blocks"]:
        if blk["type"] != 0:  # 画像の塊
            continue
        lines = [(l["bbox"], "".join(s["text"] for s in l["spans"])) for l in blk["lines"]]
        left = [t for b, t in lines if b[2] < mid + 15]  # 左の段は中央を少し越えて書かれる冊がある
        right = [t for b, t in lines if b[0] > mid - 15]
        prose = all(len(side) >= 2 and sum(map(len, side)) / len(side) >= 30 for side in (left, right))
        for group in [left, right] if prose and len(left) + len(right) == len(lines) else [[t for _, t in lines]]:
            t = re.sub(r"[ \t]+", " ", "\n".join(group))
            t = re.sub(r" *\n *", "\n", t).strip()
            if t:
                out.append(t)
    return out


def _key(block: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", block.lower()))


def chunks(slug: str, pages: list[dict], skip: set[int]) -> list[dict]:
    """pages = [{page, blocks}]。skip の頁 (表・流れ図として別に取り込む頁) は塊にしない。"""
    seen = Counter(k for p in pages for k in {_key(b) for b in p["blocks"]})
    running = {k for k, n in seen.items() if n >= max(3, 0.3 * len(pages))}
    path = {"chapter": "", "section": "", "para": ""}
    out: list[dict] = []
    cur: dict | None = None
    sticky = header_only = False

    def flush() -> None:
        nonlocal cur
        if cur is not None and cur["words"] >= 8:  # 頁の頭の残り (版の番号だけの塊など) は捨てる
            out.append(
                dict(
                    id=f"{slug}:{cur['page_start']}:{len(out)}",
                    slug=slug,
                    kind="text",
                    section=cur["section"],
                    page_start=cur["page_start"],
                    page_end=cur["page_end"],
                    text="\n".join(cur["blocks"]),
                    warning=cur["warning"],
                )
            )
            cur = None

    for p in pages:
        if p["page"] in skip:
            flush()
            continue
        for b in p["blocks"]:
            if _key(b) in running or LEADER.search(b):
                continue
            first, n = b.split("\n", 1)[0], len(b.split())
            if CHAPTER.match(first) or SECTION.match(first):
                level = "chapter" if CHAPTER.match(first) else "section"
                path[level] = " ".join(b.split("\n")[:2])[:80]
                path["para"] = ""
                if level == "chapter":
                    path["section"] = ""
                flush()
            elif PARA.match(first):
                path["para"] = first[:60]
                if cur and cur["words"] >= MIN_WORDS and not sticky:
                    flush()
            limit = 2 * MAX_WORDS if STEP.match(first) else MAX_WORDS
            if cur and cur["words"] + n > limit and not sticky:
                flush()
            if cur is None:
                section = " > ".join(v for v in path.values() if v)
                cur = dict(section=section, page_start=p["page"], page_end=p["page"], blocks=[], words=0, warning=False)
            cur["blocks"].append(b)
            cur["words"] += n
            cur["page_end"] = p["page"]
            is_warn = bool(WARN_HEAD.match(first))
            cur["warning"] |= is_warn and not first.startswith("NOTE")
            sticky = is_warn or header_only  # 警告の見出しと本文は、その後ろの歩と同じ塊に入れる
            header_only = is_warn and n <= 3
    flush()
    return out
