# maint-agent

設備の症状を日本語または英語で入力すると、英語の整備マニュアルを検索し、原因の候補を出典のページ番号と引用文つきで返す試作エージェント（検索した文書をもとに回答を作る RAG）です。

設備保全の現場では、知りたいことがマニュアルのどこかに書いてあっても、必要なときにすぐ見つけられないことがあります。LLM に調べさせれば速くなりますが、回答をどこまで信用できるか分からなければ現場では使えません。そこで本リポジトリでは、人が原文を確かめられるように出典ページと引用文を必ず付ける構成にし、LLM が原文にない内容を答えてしまう間違い（幻覚）を起き方ごとに 4 つに分類して、テスト用の 192 問で 1 回だけ評価しました。合否と料金の記録を残す自作ライブラリ [gateledger](https://github.com/hakari-labs/gateledger) の実例も兼ねています。

[![デモページの操作例: 質問 A018 を開くと、原因の候補・出典ページ・引用文を含む回答と、ステップごとの費用や時間・ゲートの合否を記録した実行ログが並んで表示されます](docs/demo.gif)](https://hakari-labs.github.io/maint-agent/)

**[デモページ](https://hakari-labs.github.io/maint-agent/)**（テスト用 192 問の記録から 30 問を再生する静的なページで、LLM は呼び出しません） / [評価レポート](eval/test_report.md) / Zenn 記事: [英語マニュアルの該当ページを10問中9問で出せた：設備保全のRAGと、消せなかった間違い](https://zenn.dev/hakari_labs/articles/maintenance-rag-hallucination-4types) ・ [LLMの採点で処理を止めてよいか](https://zenn.dev/hakari_labs/articles/llm-judge-authority-receipts) ・ [LLM費用のうち「やり直し」はいくらか](https://zenn.dev/hakari_labs/articles/llm-cost-receipts-drift-watch)

## 測定結果（目標に届かなかったものも含む）

目標に届かなかった結果もそのまま載せています。表中の Recall@8 は、検索の上位 8 件に正解が含まれる割合です。

| 測定項目（テスト用 192 問・95% 区間） | 結果 | 目標 |
|---|---|---|
| 引用のでっち上げ（文字列照合の前） | 1.9% [0.9, 3.0]。落ちた 18 回答は、1 回のやり直しですべて通りました | 目標を決めずに測定 |
| 答えのない質問への誤答 | 16.3% [6.1, 26.5]（8/49 問） | 10% 以下（届かなかった） |
| 引用に支えられていない主張（採点役による推定） | 69.0% [64.3, 73.4] | 5% 以下（届かなかった） |
| 検索の Recall@8 | 90.8% [86.7, 94.6] | 90% 以上（区間が目標をまたぐ） |
| 1 問あたりの費用 / やり直しに払った割合 | $0.174 [0.160, 0.188] / 5.7% [3.2, 8.4]（Bedrock の単価で試算） | 測定のみ |

- 文字列の照合で確認できる幻覚（引用のでっち上げ）は、LLM を使わずに検出して直せました。一方、文字列の照合だけでは防げない幻覚（引用に支えられていない主張、答えのない質問への誤答）は目標に届きませんでした。
- 採点役（Sonnet 5.5）と、その判定を見ずにラベルを付け直した別モデルとの一致度（κ、偶然の一致を除いた指標）は 0.37 [0.22, 0.53] でした。処理を止める権限を与える基準の 0.6 に届かなかったため、採点役には処理を止めさせていません（最初に測った 2 つのモデルの合議との κ は 0.85 でした）。
- 1 回きりの RAG は、調査ステップを挟む方式と比べて 1 問あたり $0.084 安く、21 秒速い結果でした。ただし、回答の質の差は 60 問の比較では判断できませんでした。
- 人の確認は受けていません。質問の確認も校正用のラベル付けもモデルが行っています。各数値の読み方や目標に届かなかった理由は、[評価レポート](eval/test_report.md) にまとめています。

題材には、米陸軍が公開している発電機・ディーゼルエンジンの技術マニュアル 18 冊（3,450 ページ）を使っています。工場の設備マニュアルは公開されていないため、代わりとして選びました。なお、画像だけで構成された文書の文字起こしや、設定理由の記録といった領域は扱っていません。

このリポジトリを作った背景として、筆者はメーカーの製造現場と研究開発の場で、知りたいことが文書のどこかに書いてあるのに必要なときに引き出せない場面を見てきました。問題が起きたときに LLM でそうした記録を引ける形にしたいと考え、その前段として「LLM の答えをどこまで信用できるか」を公開文書で検証したものが本リポジトリです。

In English: a QA agent over 18 public U.S. Army maintenance manuals that returns probable causes with page citations and verbatim quotes. It is the example app for [gateledger](https://github.com/hakari-labs/gateledger); the table above is a single run on a 192-question held-out test set. The evaluation report and the demo are in Japanese.

## 実行手順

パッケージ名は `hozen`（保全）です。このリポジトリには **マニュアルの本文を含めていません**。置いているのはマニュアルの一覧と、取得・確認・抽出用のスクリプトだけです。デモページ（`demo/`）にも引用文と警告文（Distribution Statement A の公開文書の原文）だけを載せており、ページの画像や前後の本文は置いていません。

| やりたいこと | 必要なもの | 実行コマンド・手順 |
|---|---|---|
| 回答と記録を見る | ブラウザのみ | [デモページ](https://hakari-labs.github.io/maint-agent/) を開く。手元では `python3 -m http.server --directory demo 8000` |
| テストと静的検査を回す | [uv](https://docs.astral.sh/uv/) | 下の 1 つ目 |
| マニュアルを取得して検索する | 上に加えて、約 91 MB の PDF を取得できる回線（LLM も認証情報も不要） | 下の 2 つ目 |
| 質問に回答させる | 上に加えて、Claude Code の `claude` コマンドと、AWS Bedrock（Titan Text Embeddings V2・`ap-southeast-2`）を呼べる認証 | 下の 3 つ目 |

```bash
# 1. 環境を整えてテストと検査を実行する（データも認証情報も不要）
git clone https://github.com/hakari-labs/maint-agent && cd maint-agent
uv sync --locked --extra bedrock --extra dev      # gateledger は PyPI から入る（CI も同じ）
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest -p no:cacheprovider

# 2. 18 冊をダウンロードし、取り込み・索引作成・検索を行う（LLM なし、埋め込みは手元の CPU）
export CUDA_VISIBLE_DEVICES=""
.venv/bin/python -I scripts/03_download.py manuals/catalog.csv   # 公開元から data/pdf/ へ取得（6 秒間隔・約 91 MB・約 5 分）
.venv/bin/hozen ingest                                            # 18 冊を data/ingest/<slug>/ へ取り込む（約 40 秒）
.venv/bin/hozen index                                             # data/lancedb/ に索引を作成（既定 BAAI/bge-small-en-v1.5・CPU で約 5 分）
.venv/bin/hozen search "engine cranks but fails to start" --mode hybrid -k 8 --equipment "TM 9-6115-671-14"

# 3. 質問に回答させる（claude -p と Bedrock を呼び出す）
.venv/bin/hozen flow                                              # フローチャートのページを claude -p で分岐に変換（処理済みのページはスキップ）
# 作業記録のツールを使う場合は、MaintIE の gold_release.json を data/maintie/ に置く（下の節を参照）
.venv/bin/hozen index --embedder amazon.titan-embed-text-v2:0     # 回答ステップが使う索引を作成
.venv/bin/hozen ask "MEP-805B のエンジンがクランキングするのに始動しない"       # 調査ステップ付き（既定）
.venv/bin/hozen ask "engine cranks but will not start" --form rag --json     # 1 回きりの RAG（JSON 出力）
```

PDF や索引がない状態で先のステップを実行すると、不足しているものと先に実行すべきコマンドを表示して停止します。

## 処理の流れとゲート

質問を受け取ってから回答を返すまでの流れは次のとおりです。
Q1 正規化（Haiku 5.5 で質問内の設備を 18 冊の TM に対応付け） → Q2 検索（Titan v2 の密ベクトル検索で上位 8 抜粋を取得し、名指しされた冊に加点） → G1 → Q3 調査（`--form agent` のみ、Opus 5.5 が 4 つのツールで最大 6 回調査） → Q4 回答（Opus 5.5 が JSON で出力） → G2・G3・G4 → 仕上げ。ここで抜粋は検索用に分けた本文のまとまり、密ベクトルは文章の意味を数値で表したベクトルを指します。

| ゲート | チェック内容 | 不合格時の動作 |
|---|---|---|
| G1 根拠の十分性（機械的） | 密ベクトルの類似度の最大値が 0.353 未満（開発用の答えがある 43 問を 1 問も打ち切らない値）、または質問の設備が 18 冊に含まれない | record。Q3・Q4 は LLM を呼ばずに「根拠なし」を返す |
| G2 引用の照合（機械的） | 引用が指定の抜粋内に実在する（空白・大文字小文字をそろえた部分一致・3 語以上）、かつページ番号が抜粋の範囲に収まる | repair を 1 回実行。残った該当引用は仕上げで外し、引用が残らない候補は除外（`dropped`） |
| G3 主張の裏付け確認（採点役） | 原因候補 1 件（cause・why・next_check と、引用およびその前後約 600 字）を 1 主張とし、主張ごとに Sonnet 5.5 が `rubrics/supported.md` で判定（gateledger の Judge・6 枠） | record（人のラベルで校正していない採点役には止める権限がない） |
| G4 警告文の引き継ぎ（機械的） | 引用位置で有効な WARNING / CAUTION（引用より前・同じ段落）が回答に含まれない | record。仕上げで原文のまま追加 |

- Python コードからは `from hozen.ask import ask; ask("...", "agent")` で呼び出せます。戻り値は回答の JSON に `run_id`・`cost_usd`・`dropped`・`trace` を足したものです。
- 費用は Bedrock の単価で試算した金額です（質問文の埋め込み費用も記録に入ります）。LLM は `claude -p` で実行しているため、実際の支払いは 0 円です。
- 作業記録のツールには、MaintIE の人手による注釈データ（https://github.com/nlp-tlp/maintie の `gold_release.json` を `data/maintie/` に配置・MIT）を使います。別の現場の記録であるため、原因の根拠には使わず件数の参考にとどめています。

## 検索と記録の仕様

- 利用できる埋め込みモデルは、`BAAI/bge-small-en-v1.5`（手元の CPU）、`amazon.titan-embed-text-v2:0`、`cohere.embed-multilingual-v3`（Bedrock・ap-southeast-2）です。
- Python コードからは `from hozen.search import Index; Index.open(名前).search(問い, k=8, mode="hybrid"|"dense"|"bm25", equipment=[...])` で検索できます。戻り値は `{id, slug, tm, kind, section, page_start, page_end, text, warning, rank, score, dense_sim, ranks}` の列です。`kind` は `text`（本文）、`ts_table`（故障探求表の行）、`ts_flow`（フローチャートの分岐）、`ts_page`（フローチャートに変換できなかったページ）のいずれかになります。
- LLM の呼び出しはすべて gateledger の Pipeline を通り、記録は `data/runs/` に残ります。料金の計算には `prices/bedrock-global-2026-11.toml`（Bedrock global の単価）を使っています。

## リポジトリ構成

`scripts/00`〜`07` は `requirements.txt` に記載したパッケージ（pdfplumber など）も使用します。

- `manuals/catalog.csv`: 候補マニュアルの一覧（TM 番号・題名・URL・SHA-256・Distribution Statement A・第三者の表示・文字の層・故障探求のページ数・利用可否・理由）
- `scripts/00_fetch_index.py`: armypubs の TM 一覧ページを取得
- `scripts/01_govinfo_search.py`: govinfo 公式 API（DEMO_KEY は 1 時間 10 回まで）で GOVPUB の陸軍マニュアルを検索
- `scripts/02*_armypubs_details.py`: armypubs の各マニュアルページで PDF の公開有無を確認（3 秒間隔）
- `scripts/03_download.py`: PDF を `data/pdf/` へダウンロード（govinfo.gov と armypubs.army.mil のみ許可・合計 1GB まで・6 秒間隔）
- `scripts/04_check_cover.py`: 表紙と全ページを確認（Distribution Statement A・第三者の表示・文字の層・故障探求ページ）
- `scripts/05_extract.py` / `06_compare_tables.py`: 表抽出の方法を比較（`eval/`）
- `scripts/07_build_catalog.py`: カタログを構築（取り込むのは usable が yes・fallback・wide の 18 冊）
- `scripts/09_ingest_numbers.py`: 取り込みの統計を集計（`eval/week2_ingest_numbers.json`、説明は `eval/week2_ingest_report.md`）
- `scripts/10_build_evalset.py`: 評価セット A・C と B の半分を作成（`eval/questions.jsonl`。残りは `15_build_evalset_w3.py` が追加し、合わせて開発用 87・テスト用 202）
- `scripts/11_retrieval_compare.py`: 検索方式を比較（開発用のみ・`eval/retrieval_dev.json`）
- `scripts/12_rag_cost.py`: 素の RAG の 1 問あたりの費用を計測（`eval/rag_cost_dev10.json`、説明は `eval/week2_eval_report.md`）
- `scripts/13_review_sheet.py`: 人が質問を確認するための HTML（`data/review/review_sheet.html`）を作成
- `scripts/14_fusion_dev.py`: bm25（単語一致ベースの検索）を RRF（複数検索の順位を統合する手法）で混ぜる重みと G1 のしきい値を開発用で決定（`eval/fusion_dev.json`・LLM なし）
- `scripts/16_answer_dev10.py`: 質問処理を開発用 10 問で実行（`eval/answer_dev10_<形>.json`、説明は `eval/week3_answer_dev10.md`）
- `scripts/17_label_claims.py`: 採点役の校正用に、開発用の回答から主張 150 件を集めてラベル付けページ（`data/review/judge_sheet.html`）を作成（偏りは `eval/judge_labels150.json`）
- `scripts/25_fable_labels.py`: 採点役の校正用ラベル 150 件を、別モデル 1 つ（Fable 5.2）が採点役の判定を見ずに付け直した結果から採点役との一致度を算出（`eval/judge_labels150_fable.json`・LLM なし）
- `scripts/18_g4_rule_diff.py`: G4 の古い規則と新しい規則の差を保存済みの 10 問で集計（`eval/g4_rule_diff.json`・LLM なし）
- `scripts/19_test_eval.py`: テスト用の評価を構成ごとに 1 回だけ実行（凍結した `eval/test_config.toml` → `eval/test_runs/` → `eval/test_report.md`）。手順は `eval/HUMAN_STEPS.md`
- `scripts/20_import_review.py`: 人が質問を確認した結果（`human_review.json`）を `eval/questions.jsonl` に取り込む
- `scripts/22_build_demo.py` / `24_record_demo_gif.py`: デモページの記録（`demo/demo.json`）と冒頭の GIF（`docs/demo.gif`）を作成。説明は `demo/README.md`

各スクリプトは `.venv/bin/python -I scripts/<name>.py` で実行します（PDF を置いたディレクトリ内からは実行しないでください）。`data/` は git の管理対象外です。なお、`13_review_sheet.py`・`17_label_claims.py`・`20_import_review.py` は確認用のツールのみを用意しており、実際の人の確認は行っていません。

## 開発の進め方

このリポジトリと gateledger は、2026-11-27〜28 の 2 日間で、コーディングエージェント（Claude Code）に実装・評価の実行・文書の下書きを任せて作成しました（各コミットの `Co-Authored-By` に記載しています）。筆者が担当したのは、目的と制約（題材・品質の目標・費用 0 円）の設定、どのモデルに何を任せるかの役割分担、結果の検収であり、設計の細部も設計役のモデルに決めさせました。

文書やコメント、コミットに現れる「週 1」〜「週 6」は計画上の段階名であり、暦の週ではありません。また、「設計書 §N」は実装前に書いた手元の設計メモの節番号で、このリポジトリには入れていません（公開している内容は、この README と `eval/` 以下の各レポートに記載しています）。

## ライセンス

コードと評価セット（質問・正解ページ・言い換え）は MIT ライセンスです。マニュアルの本文は含めていません（米陸軍の公開文書・Distribution Statement A）。作業記録は MaintIE（MIT）、デモページの書体は IBM Plex（SIL OFL 1.1・`demo/fonts/OFL.txt`）を使用しています。
