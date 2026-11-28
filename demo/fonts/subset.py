"""デモの頁で使う字だけに書体を絞って、woff2 を作り直す (頁の文や demo.json の問いを替えた後に回す)。

    pip install fonttools brotli
    python3 demo/fonts/subset.py <IBM Plex の TTF を置いた場所>

元の TTF (SIL Open Font License 1.1): IBMPlexSansJP-Regular / -SemiBold と IBMPlexMono-Regular / -Medium。
https://github.com/google/fonts の ofl/ibmplexsansjp と ofl/ibmplexmono にある。

絞った書体は元の書体の改変に当たり、OFL は改変した物に予約された名前 (Plex) を使う事を禁じているので、
中の名前を Hozen Sans JP / Hozen Mono に替える。字の形は変えていない。
"""

from __future__ import annotations

import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent
SOURCES = [DEMO / "index.html", DEMO / "app.js", DEMO / "demo.json"]
ALWAYS = (
    "".join(chr(c) for c in range(0x20, 0x7F))
    + "".join(chr(c) for c in range(0x3041, 0x3097))  # ひらがな
    + "".join(chr(c) for c in range(0x30A1, 0x30FD))  # カタカナ
    + "、。・「」『』（）〜ー…—–‘’“”°±×÷→←κ　"
)
FONTS = [  # (元のファイル, 出すファイル, 中の名前, 太さの名前)
    ("IBMPlexSansJP-Regular.ttf", "hozen-sans-jp-400.woff2", "Hozen Sans JP", "Regular"),
    ("IBMPlexSansJP-SemiBold.ttf", "hozen-sans-jp-600.woff2", "Hozen Sans JP", "SemiBold"),
    ("IBMPlexMono-Regular.ttf", "hozen-mono-400.woff2", "Hozen Mono", "Regular"),
    ("IBMPlexMono-Medium.ttf", "hozen-mono-500.woff2", "Hozen Mono", "Medium"),
]


def rename(font: TTFont, family: str, style: str) -> None:
    """名前の表から予約された名前を外す。著作権 (0)・ライセンス (13・14) は残し、ほかの名前は捨てる。"""
    names = font["name"]
    keep = {0: None, 13: None, 14: None}
    for record in list(names.names):
        if record.nameID in keep and keep[record.nameID] is None:
            keep[record.nameID] = record.toUnicode()
    names.names = []
    full = f"{family} {style}"
    values = {
        1: family,
        2: style,
        3: f"{full}; subset of IBM Plex",
        4: full,
        6: full.replace(" ", ""),
        10: "Subset of an IBM Plex typeface, renamed as the SIL Open Font License requires for modified versions.",
    }
    for name_id, text in {**{k: v for k, v in keep.items() if v}, **values}.items():
        names.setName(text, name_id, 3, 1, 0x409)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    src = Path(sys.argv[1])
    chars = set(ALWAYS)
    for path in SOURCES:
        chars |= set(path.read_text(encoding="utf-8"))
    text = "".join(sorted(c for c in chars if c >= " "))
    for source, out, family, style in FONTS:
        options = subset.Options()
        options.flavor = "woff2"
        options.layout_features = ["kern", "liga", "ccmp", "locl", "mark", "mkmk", "zero"]
        options.name_IDs = ["*"]
        options.notdef_outline = True
        font = subset.load_font(str(src / source), options)
        subsetter = subset.Subsetter(options)
        subsetter.populate(text=text)
        subsetter.subset(font)
        rename(font, family, style)
        wanted = set(text) if "Sans" in family else {c for c in text if c < "\u0100"}  # 等幅は欧文だけを持つ
        missing = sorted(wanted - {chr(c) for c in font.getBestCmap()} - {" ", "\u3000"})
        subset.save_font(font, str(HERE / out), options)
        print(
            f"{out}: {(HERE / out).stat().st_size / 1024:.0f} KB・{len(font.getBestCmap())} 字"
            + (f"・この書体に無い字 {len(missing)} ({''.join(missing[:40])})" if missing else "")
        )


if __name__ == "__main__":
    main()
