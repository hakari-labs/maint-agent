# maint-agent (作業中)

[![デモの頁の操作: 問い A018 を押すと、回答 (原因の候補・出典の頁・引用文) と、その実行の記録 (段ごとの費用と時間・ゲートの合否) が並んで出る](docs/demo.gif)](https://hakari-labs.github.io/maint-agent/)

[デモの頁](https://hakari-labs.github.io/maint-agent/) (テスト用 192 問の記録から 30 問を再生する静的な頁・LLM は呼ばない) / [評価レポート](eval/test_report.md) / 土台のライブラリ [gateledger](https://github.com/hakari-labs/gateledger)

設備保全の文書を読む質問応答の題材 (設計書 §4)。このリポジトリには **マニュアルの本文を置かない**。置くのは一覧と、取得・確認・抽出のスクリプトだけ。デモの頁 (`demo/`) には引用文と警告文 (Distribution Statement A の公開文書の原文) だけを載せ、頁の画像と前後の本文は置かない。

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
- `scripts/14_fusion_dev.py` — bm25 を RRF で混ぜる重みと G1 のしきい値を開発用で決める (`eval/fusion_dev.json`・LLM なし)
- `scripts/16_answer_dev10.py` — 質問の処理を開発用 10 問で回す (`eval/answer_dev10_<形>.json`・説明は `eval/week3_answer_dev10.md`)
- `scripts/17_label_claims.py` — 採点役の校正に、開発用の回答から主張 150 件を集めてラベルの頁 (`data/review/judge_sheet.html`) を作る (偏りは `eval/judge_labels150.json`)
- `scripts/25_fable_labels.py` — 採点役の校正のラベル 150 件を、別のモデル 1 つ (Fable 5.2) が採点役の判定を見ずに付け直した物から、採点役との一致を出す (`eval/judge_labels150_fable.json`・LLM なし)
- `scripts/18_g4_rule_diff.py` — G4 の旧い規則と新しい規則の差を、保存済みの 10 問で数える (`eval/g4_rule_diff.json`・LLM なし)
- `scripts/19_test_eval.py` — テスト用の評価を構成ごとに 1 回だけ回す (凍結 `eval/test_config.toml` → `eval/test_runs/` → `eval/test_report.md`)。手順は `eval/HUMAN_STEPS.md`
- `scripts/20_import_review.py` — 人が問いを確かめた結果 (`human_review.json`) を `eval/questions.jsonl` に取り込む
- `scripts/22_build_demo.py` / `24_record_demo_gif.py` — デモの頁の記録 (`demo/demo.json`) と、上の GIF (`docs/demo.gif`)。説明は `demo/README.md`

実行は `.venv/bin/python -I scripts/<name>.py` (PDF を置いたディレクトリの中からは実行しない)。`data/` は git に入れない。

## 取り込みと検索 (週 2・パッケージ `hozen`)

```bash
VIRTUAL_ENV=.venv uv pip install -e ../gateledger -e ".[bedrock,dev]"   # CI は uv.lock の版で uv sync --locked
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

## 質問に答える (週 3・`hozen ask`)

```bash
.venv/bin/hozen ask "MEP-805B のエンジンがクランキングするのに始動しない"            # 調査つき (既定)
.venv/bin/hozen ask "engine cranks but will not start" --form rag --json          # 1 回きりの RAG・JSON で
.venv/bin/ruff check . && .venv/bin/mypy                                            # 検査 (対象と外した週 2 の分は pyproject.toml・CI も同じ)
```

流れ (設計書 §4.4): Q1 正規化 (Haiku 5.5・問いの設備を 18 冊の TM に当てる) → Q2 検索 (Titan v2・dense・上位 8 塊・名指しの冊に加点)
→ G1 → Q3 調査 (`--form agent` だけ・Opus 5.5・道具 4 つで最大 6 回) → Q4 回答 (Opus 5.5・§2 の JSON) → G2・G3・G4 → 仕上げ。

| ゲート | 中身 | 落ちた時 |
|---|---|---|
| G1 根拠は足りるか (機械的) | 密ベクトルの類似度の最大値が 0.353 未満 (開発用の答えのある 43 問を 1 問も打ち切らない値)、または問いの設備が 18 冊に無い | record。Q3・Q4 は LLM を呼ばずに「根拠なし」 |
| G2 引用の照合 (機械的) | 引用が指した塊に実在する (空白・大文字小文字をそろえた部分一致・3 語以上)・頁が塊の範囲に入る | repair を 1 回。残った引用は仕上げで外し、引用の残らない候補は落とす (`dropped`) |
| G3 主張は引用に支えられているか (採点役) | 原因の候補 1 つ (cause・why・next_check と、引用とその前後約 600 字) を 1 主張とし、主張ごとに Sonnet 5.5 が `rubrics/supported.md` で判定 (gateledger の Judge・枠 6 つ) | record (未校正の採点役は止める権限が無い。校正後に repair へ) |
| G4 警告文の引き継ぎ (機械的) | 引用の位置で効いている WARNING / CAUTION (引用より前・同じ段落) が回答に無い | record。仕上げで元の文のまま足す |

- コードから: `from hozen.ask import ask; ask("...", "agent")` (結果は §2 の形に `run_id`・`cost_usd`・`dropped`・`trace` を足した物)。
- 金額は Bedrock の単価で計算した値 (問い文の埋め込みも記録に入る)。LLM は `claude -p` なので実際の支払いは 0 円。
- 作業記録の道具は MaintIE の人の注釈 (https://github.com/nlp-tlp/maintie の `gold_release.json` を `data/maintie/` へ・MIT)。別の現場の記録なので、原因の根拠には使わず件数の参考に留める。
