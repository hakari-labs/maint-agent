"""取り込む冊: manuals/catalog.csv の usable が yes・fallback・wide の 18 冊 (設計書 v1.2 §4.1)。"""

import csv
from dataclasses import dataclass
from pathlib import Path

from . import DATA, ROOT

CATALOG = ROOT / "manuals" / "catalog.csv"
USABLE = ("yes", "fallback", "wide")


@dataclass(frozen=True)
class Book:
    slug: str
    tm: str
    title: str
    kind: str
    usable: str
    sha256: str
    pages: int

    @property
    def pdf(self) -> Path:
        return DATA / "pdf" / f"{self.slug}.pdf"

    @property
    def short_title(self) -> str:
        """埋め込みの頭に付ける短い題 (コロンの後の装備名を 1 節だけ)。"""
        name = self.title.split(":", 1)[-1].split(",")[0].split("(")[0].strip()
        return name[:80]


def books(slugs: list[str] | None = None) -> list[Book]:
    with CATALOG.open(encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["usable"] in USABLE]
    out = [Book(r["slug"], r["tm"], r["title"], r["kind"], r["usable"], r["sha256"], int(r["pages"])) for r in rows]
    if slugs:
        out = [b for b in out if b.slug in slugs]
    return out
