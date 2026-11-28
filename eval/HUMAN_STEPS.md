# テスト用の評価: 人の確認とラベルが来た時の手順

作業の手順 (人に渡す物ではない)。テスト用の数字は、下の 1・2 が済み、3 で凍結し直した後に 1 回だけ出す。
台本の決まり (二度目を止める・続きから回す) は `hozen/testeval.py` の先頭。

## 本番の条件 (2026-11-27 の裁定・下の 1・2 より優先)

- 人の確認と人のラベルは来ない。テスト用の問いは別の 2 つの LLM の合議で確かめた (`panel_checked`・`eval/evalset_panel_check.json`)。
  台本は `human_checked` か `panel_checked` で本番を始める。合議が「合っていない」とした 10 問は流さず (`drop_panel_ng`)、見出しは 192 問の数字。
- 採点役の校正は、モデルが付けたラベル 150 件 (`source: model_panel`)。回した時点は 2 つのモデルの合議で κ 0.85、11/28 に別のモデル 1 つ (Fable 5.2) が判定を見ずに付け直したラベルでは κ 0.37 [0.22, 0.53] (`eval/judge_labels150_fable.json`)。gateledger は人のラベルでない校正に止める権限を与えないので G3 は record のまま。次に回す評価では、採点役の指標は「参考: κ 0.37 が 0.6 未満」と出る。
- 比べの構成 (main 以外) は、回す前に層別に無作為に選んだ 60 問 (`eval/test_compare_sample.json`・`scripts/19_test_eval.py sample`) だけに流す。
  claude -p は合計 1,500 回まで。超えそうなら agent_haiku → agent_sonnet → rag の順に落とす。

## 0. 凍結の前に決める事 (開発用だけで決める)

- **済み (2026-11-27)**: D の G1 は、Q1 に「部位の名前は設備ではない」と書き、作業記録を聞く問い (`asks_work_orders`) には類似度と設備の判定を
  当てない形にした。開発用の D 11 問は全部 G1 を通り、C の索引に無い設備の 8 問は全部止まる (`eval/g1_dev_check.json`)。
  ただし回答 (Q4) は原因ごとにマニュアルの引用を求めるので、D は G1 を通っても「根拠なし」を返す (D004・D029 で確かめた・直していない)。

- 作業記録の問い (D) が G1 で止まる。開発用 D004 の確かめで、Q1 が部位の名前 (チップインジケータなど) を「設備」と読み、
  18 冊に無いので G1 が「根拠なし」を返した (類似度も 0.335 で線の 0.353 未満)。このままだと D は作業記録の道具まで届かず、
  テスト用の D 23 問はほぼ 0 になる。直すなら開発用の D 11 問で決めてから凍結する (例: Q1 に「部位の名前は設備ではない」と書く、
  D の形の問いでは G1 の設備の判定を外す)。直さないなら、レポートの §5 に理由と一緒に書く。
- 採点役の校正が止める権限の線に届いたら (下の 2)、`eval/test_config.toml` の `g3_on_fail` を `repair` にするか決める (設計書 §4.4)。

## 1. テスト用の問いの人の確認 (202 問・約 3.5 時間)

1. `data/review/review_sheet.html` を開き、「分け」をテスト用にする (無ければ `.venv/bin/python -I scripts/13_review_sheet.py`)。
2. 1 問ずつ元の頁を開いて はい / いいえ を付ける。A は表の抽出の誤りを頁の画像で、B は手順の頁を必ず、流れ図から作った問いは分岐の結びを見る (設計書 §4.5)。
3. 「書き出し」で保存した `human_review.json` を取り込む: `.venv/bin/python -I scripts/20_import_review.py <human_review.json>`
   (「はい」の問いが `human_checked` になる。台本はテスト用が全部 `human_checked` になるまで本番を始めない)。
4. 「いいえ」の問いは、`eval/questions.jsonl` の問いか正解を直すか、外す。直したら頁で「はい」を付け直して 3 をもう一度。
   外した数と理由はレポートの §5 に書く。開発用と重なる 14 問 (`eval/test_overlap_with_dev.json`) を外したら、その一覧も直す。
5. この後に `scripts/10`・`15` を回すと人の確認が消える。回したら 3 をもう一度。

## 2. 採点役の校正 (150 件・約 2.5 時間)

1. `data/review/judge_sheet.html` で 150 件に はい / いいえ を付け、「書き出し」で `labels_supported@f505050c3394.jsonl` を保存する。
   この頁の基準の版は凍結した版と同じ (`supported@f505050c3394`)。基準を直したら校正もやり直しになる。
2. `.venv/bin/gateledger calibrate rubrics/supported.md <labels の JSONL> --model claude-sonnet-5-5 --dir data/runs`
   (κ・区間・混同行列が出て、`data/runs/calibration/calibrations.jsonl` に追記される。台帳に判定の無いラベルがあれば止まる)。
3. κ が 0.6 未満か件数が 100 未満なら、採点役の 2 つの指標はレポートで自動的に「参考」になる。見出しは機械的な 2 つ (でっち上げ率・C の誤答率) にする。

## 3. 凍結し直して、テスト用を 1 回だけ回す

1. 0〜2 で直した物を全部コミットしてから `.venv/bin/python -I scripts/19_test_eval.py freeze`。`eval/test_freeze.json` をコミットする
   (このコミットが「テスト用を見る前に構成を決めた」記録になる。どれか 1 構成でも回し始めた後は凍結し直せない)。
2. `CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/19_test_eval.py run --config main`。落ちたら同じ命令で続きから回る。
   続けて `--config rag`・`agent_sonnet`・`agent_haiku` (省くと全部を順に)。
   claude -p の回数の目安: 調査つきは答えた問い 1 問で約 8 回 (調査 3〜5・回答・原因ごとの採点役)、G1 で止まる問いは 1 回。
   main だけで 1,000〜1,500 回ほどになるので、サブスクの上限に当たったら止めて、時間をおいて同じ命令で続ける。
3. 回し終えると `eval/test_report.md` ができる (`report` でいつでも作り直せる・LLM なし)。§5 (届かなかった数字・効かなかった工夫) を手で書き、
   `eval/test_runs/` と一緒にコミットする。見出しの数字を `gateledger/README.md` のコメントの表へ写す。
4. 回している途中や後に誤りを見つけても、直して回し直さない (テスト用を見た後の直しになる)。誤りと、その影響の見込みを §5 に書く。
