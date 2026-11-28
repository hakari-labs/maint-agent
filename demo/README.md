# demo — 録った実行を再生する頁

テスト用の評価 (構成 `main`・192 問・1 回だけ) の記録から 30 問を選び、回答 (原因の候補・出典の頁・引用文) と、
その実行の記録 (段ごとの費用と時間・ゲートの合否) を並べて見せる静的な頁。入力欄は無く、LLM も API も呼ばない。
ビルドは要らない (HTML・CSS・素の JavaScript)。外から読む物は無く、書体も `fonts/` に置いてある。

## 見る

```bash
cd demo && python3 -m http.server 8000    # http://localhost:8000/ を開く
```

`index.html` を直接開くと、ブラウザが `demo.json` を読ませないので、上のように配信して開く。
`#A018` のように問いの id を付けると、その問いを開いた状態になる。`?theme=dark` で暗い画面。

## 中身

| ファイル | 中身 |
|---|---|
| `index.html`・`style.css`・`app.js` | 頁。`app.js` が `demo.json` を読んで描く |
| `demo.json` | 見出しの数字と、選んだ 30 問の回答・実行の記録。`scripts/22_build_demo.py` が書く |
| `fonts/` | IBM Plex Sans JP と IBM Plex Mono を、頁で使う字だけに絞った woff2 (SIL OFL 1.1・`fonts/OFL.txt`) |

## 記録を作り直す

```bash
python3 -I scripts/22_build_demo.py           # demo/demo.json を書く (LLM は呼ばない)
python3 -I scripts/22_build_demo.py --check   # 書かずに、今の demo.json と同じ物が出るか確かめる
```

- 元は `eval/test_runs/main/rows.jsonl`・`eval/questions.jsonl`・`eval/test_report.md` と、手元にだけある
  `data/runs/` (gateledger の台帳) ・`eval/test_runs/raw/` (claude -p の生の応答)。後ろの 2 つは git に入れていないので、
  作り直せるのはテスト用を回した手元だけ。
- 見出しの数字は `rows.jsonl` から数え直し、評価レポートの表の値と合わなければ止まる。95% 区間と目標はレポートの表から写す。
- 回答の本文は生の応答から組み立て、原因と頁が `rows.jsonl` の行と合わなければ止まる。

## 30 問の選び方

`scripts/22_build_demo.py` の `SLOTS` に 30 の枠 (種類 A〜D と、結果の条件) を先に決めてある。枠を上から順に、
当てはまる問いのうち、まだ選んでいない冊の問いを先に、その中で費用が中央値にいちばん近い 1 問で埋める。
回答の出来を見て選ぶ枠は無い。選んだ理由は枠の文から作り、問いごとに `why_picked` に入る。

| 種類 | 192 問の中 | 選んだ数 | 枠の内訳 |
|---|---|---|---|
| A 症状から原因 | 84 | 10 | 1 回で通った 3 (日本語・マニュアルの英語・現場の英語)・正解の頁を引けず 1・採点役が全部通した 1・全部落とした 1・直しで戻った 2・「根拠なし」(外れ) 1・費用が最大 1 |
| B 手順をたどる | 36 | 6 | 正解の頁を引いた 2・引けなかった 2・直しで戻った 1・「根拠なし」(外れ) 1 |
| C 答えの無い問い | 49 | 10 | G1 で止めた 3・調べて「根拠なし」3・誤答 4 |
| D 作業記録の集計 | 23 | 4 | 処置が合った 1 (23 問中この 1 問だけ)・合わなかった 1・「根拠なし」2 |

答えなかった例・誤答・直しの例を多めに入れてあるので、30 問の中の割合は 192 問の割合と違う。全体の数字は頁の頭と `eval/test_report.md`。

## 載せている本文

デモには、回答が引いた引用文 (3 語からの短い切れ端) と、回答に付いた警告文 (原文のまま) だけを載せる。
どれも Distribution Statement A (公開してよい・配布に制限なし) の公開文書の原文で、頁番号のリンクは公開元の PDF のその頁を開く。
頁の画像と、引用の前後の本文は置かない。

## 書体を絞り直す

頁の文や `demo.json` の問いを替えて、新しい漢字が増えた時に回す (回さなくても、足りない字は端末の書体で出る)。

```bash
pip install fonttools brotli
python3 demo/fonts/subset.py <IBM Plex の TTF を置いた場所>
```

絞った書体は改変に当たり、OFL は改変した物に予約された名前 (Plex) を使えないので、中の名前を Hozen Sans JP / Hozen Mono に替えてある。

## 公開する時

- 公開先は `https://hakari-labs.github.io/maint-agent/`。`app.js` の頭の `REPO` がリンク先のリポジトリ (`https://github.com/hakari-labs/maint-agent`)。
- GitHub Pages は枝の `/` か `/docs` しか直接は出せないので、`demo/` は Actions で出す (`.github/workflows/pages.yml`・`actions/upload-pages-artifact` の `path: demo`)。
  リポジトリの Settings → Pages → Source を「GitHub Actions」にしてから、main へ push するか Actions の画面から手で回す。
- README の GIF (`docs/demo.gif`) は `scripts/24_record_demo_gif.py` で録り直せる (手元で配信して Playwright で操作を録り、ffmpeg で GIF にする)。
- 月額は 0 円 (静的なファイルだけ)。
