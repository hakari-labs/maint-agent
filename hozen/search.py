"""検索 (設計書 §4.3): 密ベクトル・BM25・両方を RRF で合わせた物の 3 通り。

索引は LanceDB のファイルで、取り込みの結果から作るビルドの成果物 (data/lancedb/<埋め込みの名前>/)。
埋め込みを替えた索引を並べて置ける (手元の bge-small・Bedrock の Titan v2・Cohere 多言語 v3)。名前は make_embedder を参照。
開く側 (Index) は書き込まない。

評価の担当が呼ぶ口:
    from hozen.search import Index
    idx = Index.open()                                  # 既定の埋め込みの索引
    hits = idx.search("engine cranks but will not start", k=8, mode="hybrid", equipment=["TM 9-6115-671-14"])
    hits[0] -> {id, slug, tm, kind, section, page_start, page_end, text, warning, rank, score, dense_sim, ranks}
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import lancedb
from lancedb.index import FTS
import pyarrow as pa

from . import DATA
from .corpus import books
from .flow import branch_text, load_results
from .ingest import OUT as INGEST, read_jsonl

DEFAULT_EMBEDDER = "BAAI/bge-small-en-v1.5"
RRF_K = 60
POOL = 50  # 合わせる前に、それぞれから取る件数
BOOST = 0.5 / (RRF_K + 1)  # 名指しの設備の冊への加点 (1 位の票の半分)。絞り込みにはしない (名前の揺れで 0 件にしない)
TABLE = "chunks"


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedder:
    """fastembed (ONNX・CPU だけ)。Bedrock の埋め込みと比べるまでの仮の物。"""

    QUERY_PREFIX = {
        "BAAI/bge-small-en-v1.5": "Represent this sentence for searching relevant passages: ",
        "intfloat/multilingual-e5-large": "query: ",
    }
    DOC_PREFIX = {"intfloat/multilingual-e5-large": "passage: "}

    def __init__(self, name: str = DEFAULT_EMBEDDER, threads: int = 8) -> None:
        from fastembed import TextEmbedding

        self.name = name
        self._model = TextEmbedding(
            name, cache_dir=str(DATA / "models"), threads=threads, providers=["CPUExecutionProvider"]
        )

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        prefix = self.DOC_PREFIX.get(self.name, "")
        return [v.tolist() for v in self._model.embed([prefix + t for t in texts], batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.embed([self.QUERY_PREFIX.get(self.name, "") + text]))).tolist()


class BedrockEmbedder:
    """Bedrock の埋め込み (Titan Text Embeddings V2・Cohere Embed Multilingual v3)。どちらも 1024 次元。
    使ったトークンは応答の頭 (x-amzn-bedrock-input-token-count) から数え、cost_usd で「幾ら払ったか」を出す。"""

    # 100 万トークンあたり USD。AWS の料金 API (ap-southeast-2・2026-11-27)
    PRICES = {"amazon.titan-embed-text-v2:0": 0.026, "cohere.embed-multilingual-v3": 0.10}
    COHERE_MAX_CHARS = 2048  # Cohere v3 の 1 件の上限 (文字)。長い塊は先頭だけを使う

    def __init__(self, name: str, region: str = "ap-southeast-2", threads: int = 8) -> None:
        import boto3
        from botocore.config import Config

        self.name = name
        self.tokens = 0
        self.threads = threads
        self._client = boto3.client(
            "bedrock-runtime", region_name=region, config=Config(retries={"mode": "adaptive", "max_attempts": 10})
        )

    @property
    def cost_usd(self) -> float:
        return self.tokens * self.PRICES[self.name] / 1_000_000

    def _invoke(self, body: dict) -> dict:
        r = self._client.invoke_model(modelId=self.name, body=json.dumps(body))
        self.tokens += int(r["ResponseMetadata"]["HTTPHeaders"].get("x-amzn-bedrock-input-token-count", 0))
        return json.loads(r["body"].read())

    def _titan(self, text: str) -> list[float]:
        return self._invoke({"inputText": text, "dimensions": 1024, "normalize": True})["embedding"]

    def _cohere(self, texts: list[str], input_type: str) -> list[list[float]]:
        texts = [t[: self.COHERE_MAX_CHARS] for t in texts]
        return self._invoke({"texts": texts, "input_type": input_type, "truncate": "END"})["embeddings"]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(self.threads) as ex:
            if self.name.startswith("cohere."):
                batches = [texts[i : i + 96] for i in range(0, len(texts), 96)]  # 1 回 96 件まで
                return [v for b in ex.map(lambda b: self._cohere(b, "search_document"), batches) for v in b]
            return list(ex.map(self._titan, texts))

    def embed_query(self, text: str) -> list[float]:
        return self._cohere([text], "search_query")[0] if self.name.startswith("cohere.") else self._titan(text)


def make_embedder(name: str = DEFAULT_EMBEDDER) -> Embedder:
    """名前から埋め込みを作る。Bedrock のモデル ID なら Bedrock、それ以外は手元の fastembed。"""
    return BedrockEmbedder(name) if name in BedrockEmbedder.PRICES else FastEmbedder(name)


def index_dir(name: str) -> Path:
    return DATA / "lancedb" / re.sub(r"[^A-Za-z0-9._-]+", "_", name)


# ---- 作る側 ----


def collect_chunks() -> list[dict]:
    """取り込みの結果を、索引に入れる塊にそろえる。kind = text / ts_table / ts_flow / ts_page。"""
    meta = {b.slug: b for b in books()}
    out: list[dict] = []
    for slug in meta:
        d = INGEST / slug
        out += read_jsonl(d / "chunks.jsonl")
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for r in read_jsonl(d / "rows.jsonl"):
            groups[(r["page"], r["group"], r["symptom"])].append(r)
        for n, ((page, group, symptom), rows) in enumerate(groups.items()):
            out.append(
                dict(
                    id=f"{slug}:{page}:t{n}",
                    slug=slug,
                    kind="ts_table",
                    section="Troubleshooting table",
                    page_start=page,
                    page_end=page,
                    text=_rows_text(group, symptom, rows),
                    warning=any(r["warning"] for r in rows),
                )
            )
    flows = {(r["slug"], r["page"]): r for r in load_results()}
    for slug in meta:
        for p in read_jsonl(INGEST / slug / "pages.jsonl"):
            if p["layout"] != "flow":
                continue
            res = flows.get((slug, p["page"]))
            if res and res["kept"]:
                out.append(
                    dict(
                        id=f"{slug}:{p['page']}:f",
                        slug=slug,
                        kind="ts_flow",
                        section="Troubleshooting flowchart",
                        page_start=p["page"],
                        page_end=p["page"],
                        text=branch_text(res),
                        warning=False,
                    )
                )
            else:  # 流れ図にできなかった頁は、頁の文字のまま入れる (設計書 §9 の手当て)
                out.append(
                    dict(
                        id=f"{slug}:{p['page']}:p",
                        slug=slug,
                        kind="ts_page",
                        section="Troubleshooting flowchart (text only)",
                        page_start=p["page"],
                        page_end=p["page"],
                        text=p["text"].strip(),
                        warning=False,
                    )
                )
    for c in out:
        b = meta[c["slug"]]
        c.update(tm=b.tm, title=b.short_title, warning=bool(c["warning"]))
    return out


def _rows_text(group: str, symptom: str, rows: list[dict]) -> str:
    lines = [f"Troubleshooting: {group + ' - ' if group else ''}{symptom}".rstrip(": ")]
    for r in rows:
        for label, key in (("Warning", "warning"), ("Test", "test"), ("Cause", "cause"), ("Action", "action")):
            if r[key]:
                lines.append(f"{label}: {r[key]}".replace("\n", " "))
    return "\n".join(lines)


def build_index(embedder: Embedder, chunks: list[dict] | None = None, path: Path | None = None) -> dict:
    """索引を作り直す。全文索引も作り、最後に optimize して読むだけの形に固める。"""
    chunks = collect_chunks() if chunks is None else chunks
    docs = [f"{c['tm']} {c['title']}. {c['section']}\n{c['text']}" for c in chunks]
    vectors = embedder.embed_documents(docs)
    rows = [dict(c, fts_text=f"{c['section']}\n{c['text']}", vector=v) for c, v in zip(chunks, vectors)]
    path = path or index_dir(embedder.name)
    db = lancedb.connect(path)
    schema = pa.schema(
        [
            *(pa.field(k, pa.string()) for k in ("id", "slug", "tm", "title", "kind", "section", "text", "fts_text")),
            pa.field("page_start", pa.int32()),
            pa.field("page_end", pa.int32()),
            pa.field("warning", pa.bool_()),
            pa.field("vector", pa.list_(pa.float32(), len(vectors[0]))),
        ]
    )
    tbl = db.create_table(TABLE, data=pa.Table.from_pylist(rows, schema=schema), mode="overwrite")
    tbl.create_index(
        "fts_text", config=FTS(), replace=True
    )  # BM25 の全文索引 (ベクトルは件数が少ないので総当たりで引く)
    tbl.optimize()
    kinds: dict[str, int] = defaultdict(int)
    for c in chunks:
        kinds[c["kind"]] += 1
    info = {
        "embedder": embedder.name,
        "dim": len(vectors[0]),
        "chunks": len(chunks),
        "kinds": dict(kinds),
        "built": datetime.now(UTC).isoformat(timespec="seconds"),
        "embed_tokens": getattr(embedder, "tokens", None),
        "embed_cost_usd": getattr(embedder, "cost_usd", None),
    }
    (path / "meta.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    return info


# ---- 引く側 ----


class Index:
    """読み取り専用の索引。search の結果は dict の列 (vector と fts_text は外す)。"""

    def __init__(self, path: Path, embedder: Embedder) -> None:
        self.meta = json.loads((path / "meta.json").read_text())
        if self.meta["embedder"] != embedder.name:
            raise ValueError(f"索引は {self.meta['embedder']} で作られています ({embedder.name} では引けません)")
        self.tbl = lancedb.connect(path).open_table(TABLE)
        self.embedder = embedder
        self._tm = {b.tm.replace(" ", "").lower(): b.slug for b in books()}  # 設備の名指しは TM 番号でも slug でもよい

    @classmethod
    def open(cls, name: str = DEFAULT_EMBEDDER, embedder: Embedder | None = None) -> Index:
        path = index_dir(name)
        # 埋め込みの口 (Bedrock の認証など) を作る前に確かめ、次の一手が分かる文で止める
        if not (path / "meta.json").exists():
            raise FileNotFoundError(
                f"索引がありません: {path}。先に `hozen ingest` と `hozen index --embedder {name}` を回してください"
            )
        return cls(path, embedder or make_embedder(name))

    def dense(self, query: str, n: int = POOL) -> list[dict]:
        rows = (
            self.tbl.search(self.embedder.embed_query(query), vector_column_name="vector")
            .distance_type("cosine")
            .limit(n)
            .to_list()
        )
        for r in rows:
            r["dense_sim"] = 1 - r.pop("_distance")
        return rows

    def bm25(self, query: str, n: int = POOL) -> list[dict]:
        q = " ".join(re.findall(r"[A-Za-z0-9]+", query))  # 全文検索の書式の記号を外す
        if not q:
            return []
        rows = self.tbl.search(q, query_type="fts", fts_columns="fts_text").limit(n).to_list()
        for r in rows:
            r["bm25"] = r.pop("_score")
        return rows

    def search(self, query: str, *, k: int = 8, mode: str = "hybrid", equipment: Sequence[str] = ()) -> list[dict]:
        """mode = dense / bm25 / hybrid。どれも順位から RRF の点を出し (hybrid は 2 つの和)、名指しの冊に加点して並べる。
        dense_sim (密ベクトルの類似度) は、密ベクトルの上位 POOL 件に入った塊にだけ付く (G1 の判定に使う)。"""
        lists = (
            {"dense": self.dense(query)}
            if mode == "dense"
            else {"bm25": self.bm25(query)}
            if mode == "bm25"
            else {"dense": self.dense(query), "bm25": self.bm25(query)}
        )
        boosted = {self._tm.get(e.replace(" ", "").lower(), e) for e in equipment}
        hits: dict[str, dict] = {}
        for name, rows in lists.items():
            for rank, r in enumerate(rows, 1):
                h = hits.setdefault(
                    r["id"],
                    {k_: v for k_, v in r.items() if k_ not in ("vector", "fts_text", "dense_sim", "bm25")}
                    | {"score": 0.0, "dense_sim": None, "ranks": {}},
                )
                h["score"] += 1 / (RRF_K + rank)
                h["ranks"][name] = rank
                if name == "dense":
                    h["dense_sim"] = round(r["dense_sim"], 4)
        for h in hits.values():
            h["score"] += BOOST if h["slug"] in boosted else 0.0
        top = sorted(hits.values(), key=lambda h: -h["score"])[:k]
        for i, h in enumerate(top, 1):
            h["rank"] = i
        return top
