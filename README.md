# maint-agent (作業中)

設備保全の文書を読む質問応答の題材 (設計書 §4)。このリポジトリには **マニュアルの本文を置かない**。置くのは一覧と、取得・確認・抽出のスクリプトだけ。

- `manuals/catalog.csv` — 候補の一覧 (TM 番号・題名・URL・SHA-256・Distribution Statement A・第三者の表示・文字の層・故障探求の頁数・使えるか・理由)
- `scripts/00_fetch_index.py` — armypubs の TM 一覧頁を取る
- `scripts/01_govinfo_search.py` — govinfo 公式 API (DEMO_KEY は 1 時間 10 回まで) で GOVPUB の陸軍の冊を探す
- `scripts/02*_armypubs_details.py` — armypubs の各冊の頁で、PDF の公開の有無を見る (3 秒おき)
- `scripts/03_download.py` — PDF を `data/pdf/` へ (govinfo.gov と armypubs.army.mil だけ許す・合計 1GB まで・6 秒おき)
- `scripts/04_check_cover.py` — 表紙と全頁の確認 (Distribution Statement A・第三者の表示・文字の層・故障探求の頁)
- `scripts/05_extract.py` / `06_compare_tables.py` — 表の抽出の方法比べ (`eval/`)
- `scripts/07_build_catalog.py` — 一覧の組み立て (取り込むのは usable が yes・fallback・wide の 18 冊)
- `scripts/09_ingest_numbers.py` — 週 2 の取り込みの数字 (`eval/week2_ingest_numbers.json`・説明は `eval/week2_ingest_report.md`)
- `scripts/10_build_evalset.py` — 評価セット A・C と B の半分 (`eval/questions.jsonl`・開発用 67 / テスト用 158・LLM の点検済みで人は未確認)
- `scripts/11_retrieval_compare.py` — 検索の比べ (開発用だけ・`eval/retrieval_dev.json`)
- `scripts/12_rag_cost.py` — 素の RAG の 1 問の費用 (`eval/rag_cost_dev10.json`)。説明は `eval/week2_eval_report.md`
- `scripts/13_review_sheet.py` — 人が問いを確かめる HTML (`data/review/review_sheet.html`)

実行は `.venv/bin/python -I scripts/<name>.py` (PDF を置いたディレクトリの中からは実行しない)。`data/` は git に入れない。

## 取り込みと検索 (週 2・パッケージ `hozen`)

```bash
VIRTUAL_ENV=.venv uv pip install -e ../gateledger -e ".[bedrock,dev]"
export CUDA_VISIBLE_DEVICES=""                # 埋め込みは CPU で動かす
.venv/bin/hozen ingest                        # I1〜I4: 18 冊 → data/ingest/<slug>/ (LLM なし・約 40 秒)
.venv/bin/hozen flow                          # I3b: 流れ図の頁を claude -p で分岐に (結果のある頁は飛ばす)
.venv/bin/hozen index [--embedder 名前]        # data/lancedb/<名前>/ に索引 (既定 BAAI/bge-small-en-v1.5)
.venv/bin/hozen search "engine cranks but fails to start" --mode hybrid -k 8 --equipment "TM 9-6115-671-14"
.venv/bin/python -I -m pytest -q -p no:cacheprovider
```

- 埋め込みの名前: `BAAI/bge-small-en-v1.5` (手元・CPU) / `amazon.titan-embed-text-v2:0` / `cohere.embed-multilingual-v3` (Bedrock・ap-southeast-2)。
- コードから: `from hozen.search import Index; Index.open(名前).search(問い, k=8, mode="hybrid"|"dense"|"bm25", equipment=[...])`。
  結果は `{id, slug, tm, kind, section, page_start, page_end, text, warning, rank, score, dense_sim, ranks}` の列。
  `kind` = `text` (本文) / `ts_table` (故障探求の表の行) / `ts_flow` (流れ図の分岐) / `ts_page` (流れ図にできなかった頁)。
- LLM の呼び出しは全部 gateledger の Pipeline を通り、記録は `data/runs/`。料金は `prices/bedrock-global-2026-11.toml` (Bedrock global の単価)。
