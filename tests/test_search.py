import hashlib
import zlib

import pytest

from hozen.search import Index, build_index


class HashEmbedder:
    """語の袋を 64 次元に畳む決まった埋め込み (テスト用)。"""

    name = "test-hash"

    def _vec(self, text):
        v = [0.0] * 64
        for w in text.lower().split():
            v[zlib.crc32(w.encode()) % 64] += 1.0
        n = sum(x * x for x in v) ** 0.5 or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


def chunk(i, slug, text):
    return dict(
        id=f"{slug}:{i}",
        slug=slug,
        tm=slug.upper(),
        title="t",
        kind="text",
        section="s",
        page_start=i,
        page_end=i,
        text=text,
        warning=False,
    )


CHUNKS = [
    chunk(1, "gov_lps37164", "fuel filter clogged replace fuel filter"),
    chunk(2, "gov_lps36903", "fuel filter clogged replace fuel filter element"),
    chunk(3, "gov_lps36903", "starter solenoid test and replace"),
    chunk(4, "army_tm5_685", "voltage regulator contacts dirty clean contacts"),
]


def digest(path):
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(path.rglob("*")) if p.is_file()}


def test_3通りで引けて_名指しの冊に加点し_索引を書き換えない(tmp_path):
    info = build_index(HashEmbedder(), CHUNKS, tmp_path)
    assert info["chunks"] == 4
    before = digest(tmp_path)
    idx = Index(tmp_path, HashEmbedder())
    for mode in ("dense", "bm25", "hybrid"):
        assert idx.search("starter solenoid", k=2, mode=mode)[0]["id"] == "gov_lps36903:3"
    hits = idx.search("fuel filter clogged", k=2, equipment=["gov_lps37164"])
    assert hits[0]["id"] == "gov_lps37164:1" and hits[0]["dense_sim"] is not None
    assert set(hits[0]["ranks"]) == {"dense", "bm25"}
    assert digest(tmp_path) == before


def test_索引が無い時は_埋め込みの口を作る前に_先に回す命令を言って止まる():
    with pytest.raises(FileNotFoundError, match="hozen index --embedder no/such-embedder"):
        Index.open("no/such-embedder")
