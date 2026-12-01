# demo: 実行記録の再生ページ

テスト用の評価（構成 `main`、192 問・1 回だけ実行）の記録から 30 問を選び、回答と実行記録を並べて見せる静的なページです。回答には原因の候補・出典ページ・引用文を、実行記録には処理段階ごとの費用と時間、ゲート（各段階の判定）の合否を表示します。

入力欄はなく、LLM も API も呼び出しません。HTML・CSS・素の JavaScript だけでできており、ビルドは不要です。外部から読み込むリソースもなく、フォントも `fonts/` に同梱しています。

## ページを見る

```bash
cd demo && python3 -m http.server 8000    # http://localhost:8000/ を開く
```

`index.html` を直接開くとブラウザの制限で `demo.json` を読み込めないため、上のようにローカルで配信して開いてください。URL の末尾に `#A018` のように質問の id を付けると、その質問を開いた状態で表示されます。`?theme=dark` を付けるとダークテーマになります。

## ファイル構成

| ファイル | 内容 |
|---|---|
| `index.html`・`style.css`・`app.js` | ページ本体。`app.js` が `demo.json` を読み込んで描画する |
| `demo.json` | 見出しの数値と、選んだ 30 問の回答・実行記録。`scripts/22_build_demo.py` で生成 |
| `fonts/` | IBM Plex Sans JP と IBM Plex Mono を、ページで使う文字だけに絞った woff2（SIL OFL 1.1、`fonts/OFL.txt`） |

## データの作り直し

```bash
python3 -I scripts/22_build_demo.py           # demo/demo.json を生成する（LLM は呼ばない）
python3 -I scripts/22_build_demo.py --check   # 書き込まずに、現在の demo.json と同じ結果になるか確認する
```

- 元データには `eval/test_runs/main/rows.jsonl`・`eval/questions.jsonl`・`eval/test_report.md` と、手元にだけある `data/runs/`（gateledger の実行台帳）・`eval/test_runs/raw/`（claude -p の生の応答）を使います。後ろの 2 つは git に入れていないため、作り直せるのはテスト評価を実行した手元の環境だけです。
- 見出しの数値は `rows.jsonl` から数え直し、評価レポートの表の値と一致しなければ処理を止めます。95% 区間と目標は、レポートの表からそのまま転記します。
- 回答の本文は生の応答から組み立て、原因と出典ページが `rows.jsonl` の行と一致しなければ処理を止めます。

## 30 問の選び方

`scripts/22_build_demo.py` の `SLOTS` に、30 個の枠（質問の種類 A〜D と結果の条件）をあらかじめ定義しています。枠を上から順に見ていき、条件に当てはまる質問のうち、まだ選んでいない冊（マニュアル）の質問を優先し、その中で費用が中央値に最も近い 1 問を選びます。回答の出来を見て選ぶ枠はありません。選んだ理由は枠の条件文から作り、質問ごとに `why_picked` に入れています。

| 種類 | 全体（192 問） | 選んだ数 | 枠の内訳 |
|---|---|---|---|
| A 症状から原因 | 84 | 10 | 1 回で通った 3（日本語・マニュアルの英語・現場の英語）、正解のページを引けなかった 1、採点役が全部通した 1、全部落とした 1、やり直しで通った 2、「根拠なし」（外れ）1、費用が最大 1 |
| B 手順をたどる | 36 | 6 | 正解のページを引いた 2、引けなかった 2、やり直しで通った 1、「根拠なし」（外れ）1 |
| C 答えのない質問 | 49 | 10 | G1 で止めた 3、調べて「根拠なし」3、誤答 4 |
| D 作業記録の集計 | 23 | 4 | 処置が合った 1（23 問中この 1 問だけ）、合わなかった 1、「根拠なし」2 |

回答しなかった例や誤答、やり直しが入った例を多めに入れているため、30 問の内訳は 192 問全体の割合とは異なります。全体の数値はページの先頭と `eval/test_report.md` に載せています。

## 掲載しているテキスト

デモに載せているのは、回答が引いた引用文（3 語からの短い抜粋）と、回答に付いた警告文（原文のまま）だけです。いずれも Distribution Statement A（一般公開可・配布制限なし）の公開文書からの原文で、ページ番号のリンクから公開元 PDF の該当ページを開けます。ページの画像や、引用の前後の本文は載せていません。

## フォントを絞り直す

ページの文言や `demo.json` の質問を更新して新しい漢字が増えたときに実行します（実行しなくても、足りない文字は端末のフォントで表示されます）。

```bash
pip install fonttools brotli
python3 demo/fonts/subset.py <IBM Plex の TTF を置いた場所>
```

文字を絞ったフォントは改変に当たります。OFL では改変後のフォントに予約名（Plex）を使えないため、フォント内部の名称を Hozen Sans JP / Hozen Mono に変更しています。

## 公開するとき

- 公開先は `https://hakari-labs.github.io/maint-agent/` です。リンク先のリポジトリ（`https://github.com/hakari-labs/maint-agent`）は、`app.js` の先頭にある `REPO` で指定しています。
- GitHub Pages はブランチの `/` か `/docs` しか直接公開できないため、`demo/` は GitHub Actions で公開しています（`.github/workflows/pages.yml` で `actions/upload-pages-artifact` に `path: demo` を指定）。リポジトリの Settings → Pages → Source を「GitHub Actions」にしたうえで、main へ push するか、Actions の画面から手動で実行します。
- README の GIF（`docs/demo.gif`）は、`scripts/24_record_demo_gif.py` で撮り直せます。ローカルでページを配信し、Playwright（ブラウザの自動操作ツール）で操作を録画したあと、ffmpeg で GIF に変換する仕組みです。
- 静的ファイルだけの構成なので、月額は 0 円です。
