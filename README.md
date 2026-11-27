# maint-agent (作業中)

設備保全の文書を読む質問応答の題材 (設計書 §4)。このリポジトリには **マニュアルの本文を置かない**。置くのは一覧と、取得・確認・抽出のスクリプトだけ。

- `manuals/catalog.csv` — 候補の一覧 (TM 番号・題名・URL・SHA-256・Distribution Statement A・第三者の表示・文字の層・故障探求の頁数・使えるか・理由)
- `scripts/00_fetch_index.py` — armypubs の TM 一覧頁を取る
- `scripts/01_govinfo_search.py` — govinfo 公式 API (DEMO_KEY は 1 時間 10 回まで) で GOVPUB の陸軍の冊を探す
- `scripts/02*_armypubs_details.py` — armypubs の各冊の頁で、PDF の公開の有無を見る (3 秒おき)
- `scripts/03_download.py` — PDF を `data/pdf/` へ (govinfo.gov と armypubs.army.mil だけ許す・合計 1GB まで・6 秒おき)
- `scripts/04_check_cover.py` — 表紙と全頁の確認 (Distribution Statement A・第三者の表示・文字の層・故障探求の頁)
- `scripts/05_extract.py` / `06_compare_tables.py` — 表の抽出の方法比べ (`eval/`)
- `scripts/07_build_catalog.py` — 一覧の組み立て / `scripts/08_extract_final.py` — 頁番号つき JSONL

実行は `.venv/bin/python -I scripts/<name>.py` (PDF を置いたディレクトリの中からは実行しない)。`data/` は git に入れない。
