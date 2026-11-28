"""採点役と同じ物を人が判定する一覧 (HTML 1 枚・1 件 約 1 分)。設計書 §4.6「採点役を信用してよいかを先に測る」の道具。

1 件 = 採点役に見せた物そのもの (gateledger の Judge の view の返り値・hozen.ask.claim_item)。問い・主張 (原因・理由・次の確認)・
主張の引用と前後の文 (PDF のその頁へのリンク) を出し、「主張は引いた箇所だけで言えるか」の はい (合格) / いいえ (不合格)・メモを付ける。
人が先に答え、採点役の判定と指摘は答えた後にだけ出す (先に見せると人の答えが判定に引っ張られ、κ が高く出るため)。
答えは最初の 1 回だけ受け付ける。判定を見た後に押し直して採点役に寄せられないように、ボタンを閉じる (直したい時はメモに書く)。
答えはブラウザに残り (localStorage)、「書き出し」で gateledger の校正にそのまま渡せる JSONL を保存する:

    gateledger calibrate <基準のファイル> labels_<基準>.jsonl --model <採点役> --dir <台帳>

書き出しの 1 行: judged_fp・human (人の最初の判定 pass / fail)・judge (採点役の判定)・agree・memo・at。

入力は JSONL で、1 行が採点役の判定 1 件 (台帳の判定 `GateRecord.judge` と、採点役に見せた物 shown を合わせた物):
    {"judged_fp": "sha256:…" (= shown の指紋), "rubric": "supported@…", "model_served": "claude-sonnet-5-5",
     "verdict": "pass" | "fail", "findings": [{"part": "why", "reason": "…"}],
     "shown": {"question": "…", "claim": {"cause": "…", "why": "…", "next_check": "…"},
               "evidence": [{"tm": "TM 9-6115-671-14", "page": 377, "quote": "…", "passage": "…"}]},
     "question_id": "A012", "slugs": {"TM 9-6115-671-14": "gov_lps37164"}}   (slugs は PDF へのリンク用・任意)
1 枚に載せるのは 1 つの (基準の版, 採点役) の組だけ (κ はこの組ごとに測るため)。同じ judged_fp は 1 件だけ
(校正は judged_fp ごとに 1 件に潰れるので、重なりがあると測った一致が採点の単位とずれる)。
出力の既定は data/review/judge_sheet.html (data/ は git に入れない。PDF へのリンクは ../pdf/ を指す)。

判断の助けの日本語訳 (任意): --ja に `hozen.review.translate_ja` の出力 ({judged_fp: {question, cause, why, next_check, evidence: [{quote, passage}]}}) を渡すと、
原文の各欄の下に「参考訳 (判定は原文で)」を小さく添える。判定は原文で付ける物で、訳は答え・書き出し・保存の鍵に何も足さない
(前後の文の訳は既定で畳む)。

使い方: .venv/bin/python -I -m hozen.review.judge_sheet <判定の JSONL> [-o 出力.html] [--ja <訳の JSON>]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from hozen import DATA

REQUIRED = ("judged_fp", "rubric", "model_served", "verdict", "shown")

TEMPLATE = r"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>採点役の校正のラベル付け</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+JP:wght@400;600&family=IBM+Plex+Mono:wght@400&display=swap">
<style>
/* 評価セットの確認 (review_sheet.html) と同じ 1 列の作業票。色は はい / いいえ と、今の 1 件の印だけに使う */
:root{--ja-bg:#eef2f6;--ja-line:#9fb3c8;--bg:#f6f7f8;--panel:#ffffff;--fg:#1d2329;--muted:#5d6872;--line:#d9dee3;--accent:#24588f;--yes:#1f7a4d;--no:#b2332b;
--sans:"IBM Plex Sans JP","Hiragino Sans","Noto Sans JP",system-ui,sans-serif;--mono:"IBM Plex Mono",ui-monospace,Menlo,monospace;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--ja-bg:#222a33;--ja-line:#4a5b6d;--bg:#14181c;--panel:#1b2026;--fg:#e4e8ec;--muted:#9aa5ae;--line:#2e353d;--accent:#7fb0e0;--yes:#5cc28f;--no:#ef7d74;color-scheme:dark}}
:root[data-theme="dark"]{--ja-bg:#222a33;--ja-line:#4a5b6d;--bg:#14181c;--panel:#1b2026;--fg:#e4e8ec;--muted:#9aa5ae;--line:#2e353d;--accent:#7fb0e0;--yes:#5cc28f;--no:#ef7d74;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 var(--sans)}
.wrap{max-width:760px;margin:0 auto;padding-block:24px 80px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
header{position:sticky;top:0;background:var(--bg);padding-block:12px;border-bottom:1px solid var(--line);z-index:2;display:grid;gap:6px}
h1{font-size:18px;margin:0;font-weight:600}
.sub{font:12px/1.5 var(--mono);color:var(--muted);margin:0;overflow-wrap:anywhere}
.bar{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;font-size:13px;color:var(--muted)}
.count{font-variant-numeric:tabular-nums;color:var(--fg);font-weight:600}
select,button{font:inherit;font-size:13px;color:var(--fg);background:var(--panel);border:1px solid var(--line);border-radius:4px;padding:4px 10px;cursor:pointer}
button:focus-visible,select:focus-visible,textarea:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.keys{margin-left:auto}
@media (max-width:600px){.keys{display:none}}  /* 画面の狭い端末は触って答える。見出しを低く保つ */
.how{font-size:13px;margin:0}
ol{list-style:none;margin:0;padding:0}
.card{border-bottom:1px solid var(--line);padding-block:20px;display:grid;gap:10px;scroll-margin-top:calc(var(--head,140px) + 8px)}
.card.cur{background:var(--panel);box-shadow:-12px 0 0 var(--panel),12px 0 0 var(--panel),-15px 0 0 var(--accent)}
.meta{font:12px/1.4 var(--mono);color:var(--muted);display:flex;gap:4px 10px;flex-wrap:wrap}
.q{font-size:13px;color:var(--muted);margin:0}
.claim{font-size:17px;margin:0}
.sub2{font-size:14px;margin:0}
.sub2 b{font-size:12px;font-weight:600;color:var(--muted);margin-right:6px}
.ex{border-left:2px solid var(--line);padding-left:12px;display:grid;gap:2px;min-width:0}
.ex b{font-size:12px;font-weight:600;color:var(--muted)}
.ex p{margin:0;font:13px/1.6 var(--mono);overflow-wrap:anywhere}
.ex a{color:var(--accent)}
.psg{margin:0;font:12px/1.55 var(--mono);color:var(--muted);white-space:pre-wrap;overflow-wrap:anywhere}
.psg mark{background:none;color:var(--fg);font-weight:600;text-decoration:underline;text-decoration-color:var(--accent)}
.judge{margin:0;font-size:14px}
.judge strong{font-weight:600}
.judge ul{margin:2px 0 0;padding-left:1.2em;color:var(--muted);font-size:13px;list-style:disc}
.ans{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.ans span{font-size:13px;font-weight:600;margin-right:4px}
.ans button{min-width:5.5em;padding-block:6px}
.ans button[aria-pressed="true"].y{border-color:var(--yes);color:var(--yes);font-weight:600}
.ans button[aria-pressed="true"].n{border-color:var(--no);color:var(--no);font-weight:600}
.ans button:disabled{cursor:default}
.ans button:disabled:not([aria-pressed="true"]){opacity:.45}
textarea{font:inherit;font-size:13px;width:100%;min-height:2.2em;background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:4px;padding:4px 8px}
.empty{color:var(--muted);padding-block:32px;margin:0}
/* 参考訳: 原文の欄の下に小さめの字で。原文より弱い色の面にして、見比べても原文が先に目に入るようにする */
.ja{margin:0;padding:4px 10px;border-left:2px solid var(--ja-line);background:var(--ja-bg);font-size:13px;line-height:1.7;overflow-wrap:anywhere;min-width:0}
.ja .tag{font:11px/1.4 var(--sans);color:var(--muted);border:1px solid var(--line);border-radius:3px;padding:0 4px;margin-right:6px;white-space:nowrap}
.ja.pre{white-space:pre-wrap}
details.jadet{min-width:0}
details.jadet summary{font-size:12px;color:var(--muted);cursor:pointer;padding-block:2px}
details.jadet summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
details.jadet[open] summary{margin-bottom:2px}
.noja .ja,.noja details.jadet{display:none}
kbd{font:11px var(--mono);border:1px solid var(--line);border-radius:3px;padding:0 4px}
</style></head><body><div class="wrap">
<header><h1>採点役の校正のラベル付け</h1>
<p class="sub" id="sub"></p>
<p class="how">主張 (原因・理由・次の確認) が、引いた箇所 (引用と前後の文) だけで言えるかを答える。原因が載っていて問いの症状と結び付き、理由と次の確認も書いてあれば「はい」(言い換え・要約・手順の省略は可。頁の番号は見なくてよい)。採点役の判定は答えた後に出る。答えは 1 回きりで、直したい時はメモに書く。</p>
<div class="bar"><span class="count" id="count" aria-live="polite"></span>
<label>表示 <select id="show"><option value="all">全部</option><option value="todo">まだの件</option><option value="done">済み</option></select></label>
<label><input type="checkbox" id="jashow" checked> 参考訳</label>
<button id="export" type="button">書き出し</button>
<span class="keys"><kbd>j</kbd><kbd>k</kbd> 移動 <kbd>y</kbd> はい <kbd>n</kbd> いいえ</span></div></header>
<ol id="list"></ol><p class="empty" id="empty" hidden>この表示に当てはまる件はありません。</p></div>
<script>
const ITEMS = __DATA__;
const META = __META__;
const JA = __JA__;  // 参考訳 (任意)。保存の鍵・答え・書き出しには関わらない
const KEY = `gateledger-judge-labels-v3:${META.rubric}:${META.model}`;  // v3 = 1 件が採点役に見せた物そのもの
const VERDICT = {pass: "合格", fail: "不合格"};
let store = {}; try { store = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) {}
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(store)); } catch (e) {} };
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const done = i => ["pass", "fail"].includes((store[i.judged_fp] || {}).human);
// 前後の文の中の引用に印を付ける (改行と大文字小文字の違いを許す)
const mark = (text, quote) => { const words = esc(quote).split(/\s+/).filter(Boolean).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  return words.length ? esc(text).replace(new RegExp(words.join("\\s+"), "i"), m => `<mark>${m}</mark>`) : esc(text); };
const TAG = `<span class="tag">参考訳 (判定は原文で)</span>`;
const ja = (t, cls = "") => t ? `<p class="ja${cls}" lang="ja">${TAG}${esc(t)}</p>` : "";
const openJa = new Set();  // 開いた前後の文の訳 (答えて描き直しても畳み直さない)
const finding = f => typeof f === "string" ? f : [f.reason, ...Object.entries(f).filter(([k]) => k !== "reason").map(([, v]) => `「${v}」`)].filter(Boolean).join(" ");
let cur = 0;
sub.textContent = `基準 ${META.rubric} · 採点役 ${META.model} · ${ITEMS.length} 件`;
function visible() { const f = show.value; return ITEMS.filter(i => f === "all" || (f === "done") === done(i)); }
function card(i, n) {
  const st = store[i.judged_fp] || {}; const sh = i.shown; const c = sh.claim || {}; const slugs = i.slugs || {}; const tr = JA[i.judged_fp];
  const ev = sh.evidence.map((e, k) => { const slug = slugs[e.tm]; const t = tr && tr.evidence[k]; const ok = `${i.judged_fp}#${k}`;
    return `<div class="ex"><b>引用${e.tm ? " · " + esc(e.tm) : ""} ${slug ? `<a href="../pdf/${encodeURIComponent(slug)}.pdf#page=${+e.page}" target="_blank" rel="noopener">p${+e.page}</a>` : (e.page ? "p" + (+e.page) : "")}</b><p>${esc(e.quote)}</p>${t ? ja(t.quote) : ""}${e.passage ? `<b>前後の文</b><pre class="psg">${mark(e.passage, e.quote)}</pre>` : ""}${t && t.passage ? `<details class="jadet" data-ok="${esc(ok)}"${openJa.has(ok) ? " open" : ""}><summary>前後の文の参考訳</summary><p class="ja pre" lang="ja">${TAG}${esc(t.passage)}</p></details>` : ""}</div>`; }).join("");
  const fs = (i.findings || []).map(f => `<li>${esc(finding(f))}</li>`).join("");
  return `<li data-fp="${esc(i.judged_fp)}" class="card${n === cur ? " cur" : ""}"${n === cur ? ' aria-current="true"' : ""}>
<div class="meta"><span>${ITEMS.indexOf(i) + 1} / ${ITEMS.length}</span>${i.question_id ? `<span>${esc(i.question_id)}</span>` : ""}<span>${esc(i.judged_fp.slice(0, 19))}</span></div>
${sh.question ? `<p class="q">問い: ${esc(sh.question)}</p>${tr ? ja(tr.question) : ""}` : ""}<p class="claim">${esc(c.cause || "")}</p>${tr ? ja(tr.cause) : ""}
${c.why ? `<p class="sub2"><b>理由</b>${esc(c.why)}</p>${tr ? ja(tr.why) : ""}` : ""}${c.next_check ? `<p class="sub2"><b>次の確認</b>${esc(c.next_check)}</p>${tr ? ja(tr.next_check) : ""}` : ""}${ev}
${st.human ? `<div class="judge">採点役の判定: <strong>${VERDICT[i.verdict] || esc(i.verdict)}</strong> · ${st.human === i.verdict ? "あなたの答えと一致" : "あなたの答えと不一致"}${fs ? `<ul>${fs}</ul>` : ""}</div>` : ""}
<div class="ans" role="group" aria-label="主張は引いた箇所だけで言えるか"><span aria-hidden="true">引いた箇所だけで言えるか</span><button type="button" class="y" aria-pressed="${st.human === "pass"}" data-v="1"${st.human ? " disabled" : ""}>はい</button><button type="button" class="n" aria-pressed="${st.human === "fail"}" data-v="0"${st.human ? " disabled" : ""}>いいえ</button></div>
<textarea rows="1" placeholder="メモ (任意)" aria-label="メモ">${esc(st.memo || "")}</textarea></li>`;
}
function render() {
  const v = visible();
  cur = Math.max(0, Math.min(cur, v.length - 1));
  list.innerHTML = v.map((i, n) => card(i, n)).join("");  // 番号は全体の中の位置 (表示を絞っても変わらない)
  empty.hidden = v.length > 0;
  count.textContent = `${ITEMS.filter(done).length} / ${ITEMS.length} 件 済み`;
}
const fitHead = () => document.documentElement.style.setProperty("--head", document.querySelector("header").offsetHeight + "px");
addEventListener("resize", fitHead); fitHead();
function focusCur() { const li = list.children[cur]; if (li) li.scrollIntoView({block: "start"}); }  // 見出しの下にそろえる (scroll-margin-top)
function answer(fp, yes) {
  if ((store[fp] || {}).human) return;  // 最初の答えだけを残す (判定を見た後に押し直させない)
  store[fp] = Object.assign(store[fp] || {}, {human: yes ? "pass" : "fail", at: new Date().toISOString()}); save();
  if (show.value === "all") cur += 1;  // 「まだの件」では答えた件が消えるので、同じ位置が次の件になる
  render(); focusCur();
}
list.addEventListener("click", e => {
  const b = e.target.closest("button[data-v]"); const li = e.target.closest("li[data-fp]"); if (!li) return;
  cur = [...list.children].indexOf(li);
  if (b) answer(li.dataset.fp, b.dataset.v === "1");
  else [...list.children].forEach((x, n) => { x.classList.toggle("cur", n === cur); x.toggleAttribute("aria-current", n === cur); });
});
list.addEventListener("toggle", e => { const d = e.target; if (d.dataset && d.dataset.ok) d.open ? openJa.add(d.dataset.ok) : openJa.delete(d.dataset.ok); }, true);
const JAKEY = "gateledger-judge-ja-visible";  // 参考訳を出すか。答えの保存 (KEY) とは別
try { jashow.checked = localStorage.getItem(JAKEY) !== "0"; } catch (e) {}
const applyJa = () => { document.body.classList.toggle("noja", !jashow.checked); try { localStorage.setItem(JAKEY, jashow.checked ? "1" : "0"); } catch (e) {} fitHead(); };
jashow.addEventListener("change", applyJa); applyJa();
if (!Object.keys(JA).length) jashow.parentElement.hidden = true;
list.addEventListener("input", e => {
  if (e.target.tagName !== "TEXTAREA") return;
  const fp = e.target.closest("li").dataset.fp; store[fp] = Object.assign(store[fp] || {}, {memo: e.target.value}); save();
});
document.addEventListener("keydown", e => {
  if (e.ctrlKey || e.metaKey || e.altKey || ["TEXTAREA", "SELECT", "INPUT"].includes(e.target.tagName)) return;
  const v = visible(); if (!v.length) return;
  if (e.key === "j" || e.key === "k") { cur = Math.max(0, Math.min(v.length - 1, cur + (e.key === "j" ? 1 : -1))); render(); focusCur(); }
  if (e.key === "y" || e.key === "n") answer(v[cur].judged_fp, e.key === "y");
});
show.addEventListener("change", () => { cur = 0; render(); });
document.getElementById("export").addEventListener("click", () => {
  const lines = ITEMS.filter(done).map(i => { const st = store[i.judged_fp];
    return JSON.stringify({judged_fp: i.judged_fp, human: st.human, judge: i.verdict, agree: st.human === i.verdict, memo: st.memo || "", at: st.at}); });
  const blob = new Blob(lines.map(l => l + "\n"), {type: "application/x-ndjson"});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `labels_${META.rubric}.jsonl`; a.click();
});
render();
</script></body></html>"""


def build(items: list[dict[str, Any]], out: Path, ja: dict[str, Any] | None = None) -> Path:
    """判定の列から確認の頁を書く。1 枚に載せるのは 1 つの (基準の版, 採点役) の組だけ。"""
    if not items:
        raise ValueError("判定が 0 件です")
    for n, item in enumerate(items, 1):
        missing = [k for k in REQUIRED if k not in item]
        if missing:
            raise ValueError(f"{n} 件目に {missing} がありません (形は judge_sheet.py の先頭)")
    pairs = {(i["rubric"], i["model_served"]) for i in items}
    if len(pairs) != 1:
        raise ValueError(
            f"1 枚に載せる (基準の版, 採点役) の組は 1 つです: {sorted(pairs)}。組ごとに分けて作ってください"
        )
    [(rubric, model)] = pairs
    fps = [i["judged_fp"] for i in items]
    if len(set(fps)) != len(fps):
        dup = sorted({fp for fp in fps if fps.count(fp) > 1})
        raise ValueError(
            f"同じ judged_fp が 2 件以上あります ({len(dup)} 種・例 {dup[0]})。1 件にしてから作ってください"
        )
    data = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    meta = json.dumps({"rubric": rubric, "model": model}, ensure_ascii=False).replace("</", "<\\/")
    ja = {fp: ja[fp] for fp in fps if ja and fp in ja}  # この頁の件の訳だけ。件の数と形は原文と同じ物だけ受ける
    for item in items:
        t = ja.get(item["judged_fp"])
        if t is not None and len(t["evidence"]) != len(item["shown"]["evidence"]):
            raise ValueError(f"訳の引用の数が原文と違います ({item['judged_fp'][:19]})")
    jdata = json.dumps(ja, ensure_ascii=False).replace("</", "<\\/")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        TEMPLATE.replace("__DATA__", data).replace("__META__", meta).replace("__JA__", jdata), encoding="utf-8"
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="採点役の判定を人が確かめる頁を作る")
    parser.add_argument("items", type=Path, help="判定の JSONL (形はこのファイルの先頭)")
    parser.add_argument("-o", "--out", type=Path, default=DATA / "review" / "judge_sheet.html")
    parser.add_argument(
        "--ja", type=Path, help="参考訳の JSON (hozen.review.translate_ja の出力)。無ければ原文だけの頁"
    )
    args = parser.parse_args()
    ja = json.loads(args.ja.read_text(encoding="utf-8")) if args.ja else None
    with args.items.open(encoding="utf-8") as f:
        items = [json.loads(line) for line in f if line.strip()]
    print(build(items, args.out, ja), len(items))


if __name__ == "__main__":
    main()
