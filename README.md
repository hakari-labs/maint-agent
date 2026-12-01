# maint-agent

設備の症状を日本語か英語で聞くと、英語の整備マニュアルから、原因の候補を出典の頁と引用文つきで返すエージェント。

設備の保全の担当は、知りたい事がマニュアルのどこかに書いてあるのに、要る時に引き出せない。LLM に引かせれば速くなるが、答えをどこまで信用してよいかが分からなければ、現場では使えない。
そこで、答えに頁と引用を付けて人が原文を確かめられる形にし、LLM の間違い (幻覚) を起き方で 4 つに分けて、テスト用の 192 問で 1 回だけ測った。[gateledger](https://github.com/hakari-labs/gateledger) (合否と料金の記録を残すライブラリ) を実際に使った例でもある。

[![デモの頁の操作: 問い A018 を押すと、回答 (原因の候補・出典の頁・引用文) と、その実行の記録 (段ごとの費用と時間・ゲートの合否) が並んで出る](docs/demo.gif)](https://hakari-labs.github.io/maint-agent/)

**[デモの頁](https://hakari-labs.github.io/maint-agent/)** (テスト用 192 問の記録から 30 問を再生する静的な頁・LLM は呼ばない) / [評価レポート](eval/test_report.md) / 記事 (Zenn): [設備保全マニュアルを引く AI (RAG) の間違いを 4 つに分けて測った](https://zenn.dev/hakari_labs/articles/maintenance-rag-hallucination-4types)・[LLM の答えを別の LLM に採点させ、不合格なら止めてよいか](https://zenn.dev/hakari_labs/articles/llm-judge-authority-receipts)・[LLM の請求のうち、やり直しに払ったのはいくらか](https://zenn.dev/hakari_labs/articles/llm-cost-receipts-drift-watch)

## 測った結果 (届かなかった物も)

| 測った物 (テスト用 192 問・95% 区間) | 結果 | 目標 |
|---|---|---|
| 引用のでっち上げ (文字列の照合の前) | 1.9% [0.9, 3.0]。落ちた 18 回答は、1 回の直しで全部戻った | 置かずに測った |
| 答えの無い問いへの誤答 | 16.3% [6.1, 26.5] (8/49 問) | 10% 以下・届かず |
| 支えの無い主張 (採点役による推定) | 69.0% [64.3, 73.4] | 5% 以下・届かず |
| 検索の Recall@8 | 90.8% [86.7, 94.6] | 90% 以上・線上 |
| 1 問の費用 / やり直しに払った割合 | $0.174 [0.160, 0.188] / 5.7% [3.2, 8.4] (Bedrock の単価で計算した値) | 測って出した |

- 文字列の照合で確かめられる幻覚 (引用のでっち上げ) は、LLM を使わずに見つけて直せた。照合では消せない幻覚 (支えの無い主張・答えの無い問いへの誤答) は、目標に届かなかった。
- 採点役 (Sonnet 5.5) と、判定を見ずにラベルを付けた別のモデルとの κ は 0.37 [0.22, 0.53] で、止める権限の線 0.6 に届かない。最初に測った 2 つのモデルの合議との κ は 0.85 だった。採点役には何も止めさせていない。
- 1 回きりの RAG は、調査つきより 1 問 $0.084 安く 21 秒速い。質の差は 60 問では言えなかった。
- 人の確認は無い。問いの確認も校正のラベルも、モデルが付けた。数字の読み方と、届かなかった理由は [評価レポート](eval/test_report.md) に書いた。

題材は、米陸軍が公開している発電機・ディーゼルエンジンの技術マニュアル 18 冊 (3,450 頁)。工場の設備マニュアルは公開されていないので、その代わりにした。画像のままの文書の文字起こしと、設定の理由の記録は扱っていない。
作った動機: 筆者はメーカーの製造の現場と研究開発で、知りたい事が文書のどこかに書いてあるのに、要る時に引き出せない場面を見てきた。そうした記録を、問題が起きた時に LLM が引ける形にしたい。その手前にある「LLM の答えをどこまで信用できるか」を、公開されている文書で測ったのがこのリポジトリになる。

In English: a QA agent over 18 public U.S. Army maintenance manuals that returns probable causes with page citations and verbatim quotes. It is the example app for [gateledger](https://github.com/hakari-labs/gateledger); the table above is a single run on a 192-question held-out test set. The evaluation report and the demo are in Japanese.

## 動かす

パッケージ名は `hozen` (保全)。このリポジトリには **マニュアルの本文を置かない**。置くのは一覧と、取得・確認・抽出のスクリプトだけ。デモの頁 (`demo/`) には引用文と警告文 (Distribution Statement A の公開文書の原文) だけを載せ、頁の画像と前後の本文は置かない。

| やりたい事 | 要る物 | 命令 |
|---|---|---|
| 回答と記録を見る | ブラウザだけ | [デモの頁](https://hakari-labs.github.io/maint-agent/) を開く。手元では `python3 -m http.server --directory demo 8000` |
| テストと検査を回す | [uv](https://docs.astral.sh/uv/) | 下の 1 つ目 |
| マニュアルを落として検索する | 上に加えて、約 91 MB の PDF を落とす回線 (LLM も鍵も要らない) | 下の 2 つ目 |
| 質問に答えさせる | 上に加えて、Claude Code の `claude` コマンドと、AWS Bedrock (Titan Text Embeddings V2・`ap-southeast-2`) を呼べる認証 | 下の 3 つ目 |

```bash
# 1. 入れて、テストと検査を回す (データも鍵も要らない)
git clone https://github.com/hakari-labs/maint-agent && cd maint-agent
uv sync --locked --extra bedrock --extra dev      # gateledger は PyPI から入る (CI も同じ)
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest -p no:cacheprovider

# 2. 18 冊を落として、取り込み・索引・検索 (LLM なし。埋め込みは手元の CPU)
export CUDA_VISIBLE_DEVICES=""
.venv/bin/python -I scripts/03_download.py manuals/catalog.csv   # 公開元から data/pdf/ へ (6 秒おき・約 91 MB・約 5 分)
.venv/bin/hozen ingest                                            # 18 冊 → data/ingest/<slug>/ (約 40 秒)
.venv/bin/hozen index                                             # data/lancedb/ に索引 (既定 BAAI/bge-small-en-v1.5・CPU で約 5 分)
.venv/bin/hozen search "engine cranks but fails to start" --mode hybrid -k 8 --equipment "TM 9-6115-671-14"

# 3. 質問に答えさせる (claude -p と Bedrock を呼ぶ)
.venv/bin/hozen flow                                              # 流れ図の頁を claude -p で分岐に (結果のある頁は飛ばす)
# 作業記録の道具を使う時は、MaintIE の gold_release.json を data/maintie/ に置く (下の節)
.venv/bin/hozen index --embedder amazon.titan-embed-text-v2:0     # 回答の段が使う索引
.venv/bin/hozen ask "MEP-805B のエンジンがクランキングするのに始動しない"       # 調査つき (既定)
.venv/bin/hozen ask "engine cranks but will not start" --form rag --json     # 1 回きりの RAG・JSON で
```

PDF や索引が無いまま先の段を回すと、足りない物と先に回す命令を言って止まる。

## 質問の流れとゲート

流れ: Q1 正規化 (Haiku 5.5・問いの設備を 18 冊の TM に当てる) → Q2 検索 (Titan v2・dense・上位 8 塊・名指しの冊に加点)
→ G1 → Q3 調査 (`--form agent` だけ・Opus 5.5・道具 4 つで最大 6 回) → Q4 回答 (Opus 5.5・JSON で返す) → G2・G3・G4 → 仕上げ。

| ゲート | 中身 | 落ちた時 |
|---|---|---|
| G1 根拠は足りるか (機械的) | 密ベクトルの類似度の最大値が 0.353 未満 (開発用の答えのある 43 問を 1 問も打ち切らない値)、または問いの設備が 18 冊に無い | record。Q3・Q4 は LLM を呼ばずに「根拠なし」 |
| G2 引用の照合 (機械的) | 引用が指した塊に実在する (空白・大文字小文字をそろえた部分一致・3 語以上)・頁が塊の範囲に入る | repair を 1 回。残った引用は仕上げで外し、引用の残らない候補は落とす (`dropped`) |
| G3 主張は引用に支えられているか (採点役) | 原因の候補 1 つ (cause・why・next_check と、引用とその前後約 600 字) を 1 主張とし、主張ごとに Sonnet 5.5 が `rubrics/supported.md` で判定 (gateledger の Judge・枠 6 つ) | record (人のラベルで校正していない採点役には、止める権限が無い) |
| G4 警告文の引き継ぎ (機械的) | 引用の位置で効いている WARNING / CAUTION (引用より前・同じ段落) が回答に無い | record。仕上げで元の文のまま足す |

- コードから: `from hozen.ask import ask; ask("...", "agent")` (結果は、回答の JSON に `run_id`・`cost_usd`・`dropped`・`trace` を足した物)。
- 金額は Bedrock の単価で計算した値 (問い文の埋め込みも記録に入る)。LLM は `claude -p` なので実際の支払いは 0 円。
- 作業記録の道具は MaintIE の人の注釈 (https://github.com/nlp-tlp/maintie の `gold_release.json` を `data/maintie/` へ・MIT)。別の現場の記録なので、原因の根拠には使わず件数の参考に留める。

## 検索と記録の細部

- 埋め込みの名前: `BAAI/bge-small-en-v1.5` (手元・CPU) / `amazon.titan-embed-text-v2:0` / `cohere.embed-multilingual-v3` (Bedrock・ap-southeast-2)。
- コードから: `from hozen.search import Index; Index.open(名前).search(問い, k=8, mode="hybrid"|"dense"|"bm25", equipment=[...])`。
  結果は `{id, slug, tm, kind, section, page_start, page_end, text, warning, rank, score, dense_sim, ranks}` の列。
  `kind` = `text` (本文) / `ts_table` (故障探求の表の行) / `ts_flow` (流れ図の分岐) / `ts_page` (流れ図にできなかった頁)。
- LLM の呼び出しは全部 gateledger の Pipeline を通り、記録は `data/runs/`。料金は `prices/bedrock-global-2026-11.toml` (Bedrock global の単価)。

## リポジトリの中身

`scripts/00`〜`07` は `requirements.txt` の物 (pdfplumber など) も使う。

- `manuals/catalog.csv` — 候補の一覧 (TM 番号・題名・URL・SHA-256・Distribution Statement A・第三者の表示・文字の層・故障探求の頁数・使えるか・理由)
- `scripts/00_fetch_index.py` — armypubs の TM 一覧頁を取る
- `scripts/01_govinfo_search.py` — govinfo 公式 API (DEMO_KEY は 1 時間 10 回まで) で GOVPUB の陸軍の冊を探す
- `scripts/02*_armypubs_details.py` — armypubs の各冊の頁で、PDF の公開の有無を見る (3 秒おき)
- `scripts/03_download.py` — PDF を `data/pdf/` へ (govinfo.gov と armypubs.army.mil だけ許す・合計 1GB まで・6 秒おき)
- `scripts/04_check_cover.py` — 表紙と全頁の確認 (Distribution Statement A・第三者の表示・文字の層・故障探求の頁)
- `scripts/05_extract.py` / `06_compare_tables.py` — 表の抽出の方法比べ (`eval/`)
- `scripts/07_build_catalog.py` — 一覧の組み立て (取り込むのは usable が yes・fallback・wide の 18 冊)
- `scripts/09_ingest_numbers.py` — 取り込みの数字 (`eval/week2_ingest_numbers.json`・説明は `eval/week2_ingest_report.md`)
- `scripts/10_build_evalset.py` — 評価セット A・C と B の半分 (`eval/questions.jsonl`。残りは `15_build_evalset_w3.py` が足し、合わせて開発用 87・テスト用 202)
- `scripts/11_retrieval_compare.py` — 検索の比べ (開発用だけ・`eval/retrieval_dev.json`)
- `scripts/12_rag_cost.py` — 素の RAG の 1 問の費用 (`eval/rag_cost_dev10.json`)。説明は `eval/week2_eval_report.md`
- `scripts/13_review_sheet.py` — 人が問いを確かめる HTML (`data/review/review_sheet.html`) (人の確認は行っていない。道具だけ)
- `scripts/14_fusion_dev.py` — bm25 を RRF で混ぜる重みと G1 のしきい値を開発用で決める (`eval/fusion_dev.json`・LLM なし)
- `scripts/16_answer_dev10.py` — 質問の処理を開発用 10 問で回す (`eval/answer_dev10_<形>.json`・説明は `eval/week3_answer_dev10.md`)
- `scripts/17_label_claims.py` — 採点役の校正に、開発用の回答から主張 150 件を集めてラベルの頁 (`data/review/judge_sheet.html`) を作る (偏りは `eval/judge_labels150.json`) (人の確認は行っていない。道具だけ)
- `scripts/25_fable_labels.py` — 採点役の校正のラベル 150 件を、別のモデル 1 つ (Fable 5.2) が採点役の判定を見ずに付け直した物から、採点役との一致を出す (`eval/judge_labels150_fable.json`・LLM なし)
- `scripts/18_g4_rule_diff.py` — G4 の旧い規則と新しい規則の差を、保存済みの 10 問で数える (`eval/g4_rule_diff.json`・LLM なし)
- `scripts/19_test_eval.py` — テスト用の評価を構成ごとに 1 回だけ回す (凍結 `eval/test_config.toml` → `eval/test_runs/` → `eval/test_report.md`)。手順は `eval/HUMAN_STEPS.md`
- `scripts/20_import_review.py` — 人が問いを確かめた結果 (`human_review.json`) を `eval/questions.jsonl` に取り込む (人の確認は行っていない。道具だけ)
- `scripts/22_build_demo.py` / `24_record_demo_gif.py` — デモの頁の記録 (`demo/demo.json`) と、上の GIF (`docs/demo.gif`)。説明は `demo/README.md`

実行は `.venv/bin/python -I scripts/<name>.py` (PDF を置いたディレクトリの中からは実行しない)。`data/` は git に入れない。

## 作り方

このリポジトリと gateledger は、2026-11-27〜28 の 2 日間に、コーディングエージェント (Claude Code) に実装・評価の実行・文書の下書きを任せて作った (各コミットの `Co-Authored-By`)。筆者がしたのは、狙いと制約 (題材・品質の線・費用 0 円)、どのモデルに何を任せるかの分け方、結果の検収で、設計の細部も設計役のモデルに決めさせた。
文書・コメント・コミットに出る「週 1」〜「週 6」は計画の段の名前で、暦の週ではない。「設計書 §N」は、作る前に書いた手元の設計メモの節の番号で、このリポジトリには入れていない (中身のうち公開している物は、この README と `eval/` の各レポートにある)。

## ライセンス

コードと評価セット (問い・正解の頁・言い換え) は MIT。マニュアルの本文は入れていない (米陸軍の公開文書・Distribution Statement A)。作業記録は MaintIE (MIT)、デモの書体は IBM Plex (SIL OFL 1.1・`demo/fonts/OFL.txt`)。
