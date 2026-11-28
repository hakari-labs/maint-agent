"""人が問いを確かめる一覧 (HTML 1 枚・1 問 30 秒)。設計書 §4.5「テスト用の 210 問は人が確かめる」の道具。

1 問ごとに: 問い・正解の頁 (PDF のその頁へのリンク)・正解の頁の抜粋 (40 語まで)・点検役の判定・はい / いいえ・メモ。
答えはブラウザに残り (localStorage)、「書き出し」で human_review.json を保存する。取り込むのは週 4 (review_status を human_checked に)。
出力は data/review/review_sheet.html (data/ は git に入れない。PDF へのリンクは ../pdf/ を指す)。
使い方: .venv/bin/python -I scripts/13_review_sheet.py
"""

import json

from hozen import DATA
from hozen.evalset import a_units, b_units, load_questions, make_pool
from hozen.ingest import OUT as INGEST
from hozen.ingest import read_jsonl

WORDS = 40


def clip(text, n=WORDS):
    w = " ".join(text.split()).split(" ")
    return " ".join(w[:n]) + (" …" if len(w) > n else "")


SECTIONS = {}


def chunk_label(cid):
    slug = cid.split(":")[0]
    cache = SECTIONS
    if slug not in cache:
        cache[slug] = {c["id"]: c["section"] for c in read_jsonl(INGEST / slug / "chunks.jsonl")}
    return f"{cid} {cache[slug].get(cid, '')[:60]}"


units = {u["id"]: u for u in make_pool(a_units(), "A") + make_pool(b_units(), "B")}
MAINTIE = DATA / "maintie" / "gold_release.json"
maintie = json.loads(MAINTIE.read_text()) if MAINTIE.exists() else []
items = []
for q in sorted(load_questions(), key=lambda r: (r["split"] != "test", r["type"], r["id"])):
    u = units.get(q["id"], {})
    if q["type"] == "A":
        ex = [
            {
                "label": "故障探求の項",
                "pages": [g["page"] for g in q["gold"][0]],
                "text": clip(u["symptom"] + " — " + " / ".join(u["evidence"])),
            }
        ]
        ask = "問いは、この項 (症状と原因) で答えられるか。問いに答えが書かれていないか。"
    elif q["type"] == "B":
        ex = [
            {
                "label": "故障探求の項",
                "pages": [g["page"] for g in q["gold"][0]],
                "text": clip(u["symptom"] + " — " + u["step"], 30),
            },
            {
                "label": f"手順 (節 {u['ref']})",
                "pages": [g["page"] for g in q["gold"][1]],
                "text": clip(u["proc_excerpt"], 30),
            },
        ]
        ask = "問いは、この項と手順の両方で答えられるか。手順の頁は正しい節か。"
    elif q["type"] == "D":
        g = q["gold_agg"]
        counts = " / ".join(f"{a} {n}" for a, n in g["counts"].items())
        samples = (
            " | ".join(maintie[i]["text"] for i in g["record_ids"][:: max(1, len(g["record_ids"]) // 6)][:6])
            if maintie
            else "(MaintIE の写しが無い)"
        )
        ex = [
            {
                "label": f"集計 ({g['cell']['kind']}: {g['cell']['value']} · {g['n_records']} 件)",
                "pages": [],
                "text": counts + " → 最多: " + " と ".join(g["top"]),
            },
            {"label": "元の作業記録 (抜き)", "pages": [], "text": samples},
        ]
        ask = "問いの範囲 (部位・状態) は、この集計の範囲と合うか。問いに処置の名前が入っていないか。"
    else:
        chk = q["no_answer_check"]
        ex = [
            {
                "label": "索引で引いた上位 (答えは無いと判定)",
                "pages": [],
                "text": clip(" / ".join(chunk_label(c) for c in chk["hit_ids"][:4])),
            }
        ]
        ask = "この問いの答えは、どのマニュアルにも無いと言えるか。"
    items.append(
        {
            "id": q["id"],
            "type": q["type"],
            "subtype": q.get("subtype"),
            "split": q["split"],
            "style": q["style"],
            "question": q["question"],
            "en": q["en_gloss"] if q["lang"] == "ja" else "",
            "tm": q["tm"] or "",
            "slug": q["slug"] or "",
            "excerpts": ex,
            "ask": ask,
            "note": q.get("answer_note", ""),
            "check": q["check"]["verdict"],
        }
    )

TEMPLATE = r"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>評価セットの確認</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans+JP:wght@400;600&family=IBM+Plex+Mono:wght@400&display=swap">
<style>
/* 1 列の作業票。上に進み具合と絞り込み、下に 1 問ずつ。色は合否だけに使う */
:root{--bg:#f6f7f8;--panel:#ffffff;--fg:#1d2329;--muted:#5d6872;--line:#d9dee3;--accent:#24588f;--yes:#1f7a4d;--no:#b2332b;
--sans:"IBM Plex Sans JP","Hiragino Sans","Noto Sans JP",system-ui,sans-serif;--mono:"IBM Plex Mono",ui-monospace,Menlo,monospace;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#14181c;--panel:#1b2026;--fg:#e4e8ec;--muted:#9aa5ae;--line:#2e353d;--accent:#7fb0e0;--yes:#5cc28f;--no:#ef7d74;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#14181c;--panel:#1b2026;--fg:#e4e8ec;--muted:#9aa5ae;--line:#2e353d;--accent:#7fb0e0;--yes:#5cc28f;--no:#ef7d74;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 var(--sans)}
.wrap{max-width:760px;margin:0 auto;padding-block:24px 80px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
header{position:sticky;top:0;background:var(--bg);padding-block:12px;border-bottom:1px solid var(--line);z-index:2;display:grid;gap:8px}
h1{font-size:18px;margin:0;font-weight:600}
.bar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;font-size:13px;color:var(--muted)}
.count{font-variant-numeric:tabular-nums;color:var(--fg)}
select,button{font:inherit;font-size:13px;color:var(--fg);background:var(--panel);border:1px solid var(--line);border-radius:4px;padding:4px 10px;cursor:pointer}
button:focus-visible,select:focus-visible,textarea:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
ol{list-style:none;margin:0;padding:0}
li{border-bottom:1px solid var(--line);padding-block:20px;display:grid;gap:10px}
li.cur{background:linear-gradient(var(--panel),var(--panel)) padding-box;box-shadow:-12px 0 0 var(--panel),12px 0 0 var(--panel)}
.meta{font:12px/1.4 var(--mono);color:var(--muted);display:flex;gap:10px;flex-wrap:wrap}
.q{font-size:17px;margin:0}
.en{font-size:13px;color:var(--muted);margin:0}
.ex{border-left:2px solid var(--line);padding-left:12px;display:grid;gap:2px;min-width:0}
.ex b{font-size:12px;font-weight:600;color:var(--muted)}
.ex p{margin:0;font:13px/1.6 var(--mono);overflow-wrap:anywhere}
.ex a{color:var(--accent)}
.ask{font-size:13px;margin:0}
.ans{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.ans button[aria-pressed="true"].y{border-color:var(--yes);color:var(--yes);font-weight:600}
.ans button[aria-pressed="true"].n{border-color:var(--no);color:var(--no);font-weight:600}
textarea{font:inherit;font-size:13px;width:100%;min-height:2.2em;background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:4px;padding:4px 8px}
.note{font-size:12px;color:var(--muted);margin:0}
kbd{font:11px var(--mono);border:1px solid var(--line);border-radius:3px;padding:0 4px}
</style></head><body><div class="wrap">
<header><h1>評価セットの確認</h1>
<div class="bar"><span class="count" id="count"></span>
<label>分け <select id="split"><option value="test">テスト用</option><option value="dev">開発用</option><option value="">全部</option></select></label>
<label>種類 <select id="type"><option value="">全部</option><option>A</option><option>B</option><option>C</option><option>D</option></select></label>
<button id="export" type="button">書き出し</button>
<span><kbd>j</kbd><kbd>k</kbd> 移動 <kbd>y</kbd> はい <kbd>n</kbd> いいえ</span></div></header>
<ol id="list"></ol></div>
<script>
const ITEMS = __DATA__;
const KEY = "hozen-review-v1";
let store = {}; try { store = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) {}
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(store)); } catch (e) {} };
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
let cur = 0;
function visible() { const s = split.value, t = type.value; return ITEMS.filter(i => (!s || i.split === s) && (!t || i.type === t)); }
function render() {
  const v = visible();
  list.innerHTML = v.map((i, n) => {
    const st = store[i.id] || {};
    const ex = i.excerpts.map(e => `<div class="ex"><b>${esc(e.label)}${i.tm ? " · " + esc(i.tm) : ""} ${e.pages.map(p => `<a href="../pdf/${i.slug}.pdf#page=${p}" target="_blank" rel="noopener">p${p}</a>`).join(" ")}</b><p>${esc(e.text)}</p></div>`).join("");
    return `<li data-id="${i.id}" class="${n === cur ? "cur" : ""}"><div class="meta"><span>${i.id}</span><span>${i.type}${i.subtype ? " / " + i.subtype : ""}</span><span>${i.split}</span><span>${i.style}</span><span>点検役: ${i.check}</span></div>
<p class="q">${esc(i.question)}</p>${i.en ? `<p class="en">${esc(i.en)}</p>` : ""}${ex}
${i.note ? `<p class="note">想定の答え (下書き): ${esc(i.note)}</p>` : ""}<p class="ask">${esc(i.ask)}</p>
<div class="ans"><button type="button" class="y" aria-pressed="${st.ok === true}" data-v="1">はい</button><button type="button" class="n" aria-pressed="${st.ok === false}" data-v="0">いいえ</button></div>
<textarea id="m-${i.id}" placeholder="いいえの理由 (任意)" aria-label="メモ">${esc(st.memo || "")}</textarea></li>`;
  }).join("");
  const done = v.filter(i => store[i.id] && store[i.id].ok !== undefined).length;
  count.textContent = `${done} / ${v.length} 問 済み`;
}
function answer(id, ok) { store[id] = Object.assign(store[id] || {}, {ok, at: new Date().toISOString()}); save(); render(); }
list.addEventListener("click", e => { const b = e.target.closest("button[data-v]"); if (!b) return; const li = b.closest("li"); cur = [...list.children].indexOf(li); answer(li.dataset.id, b.dataset.v === "1"); });
list.addEventListener("input", e => { if (e.target.tagName !== "TEXTAREA") return; const id = e.target.closest("li").dataset.id; store[id] = Object.assign(store[id] || {}, {memo: e.target.value}); save(); });
document.addEventListener("keydown", e => {
  if (e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT") return;
  const v = visible(); if (!v.length) return;
  if (e.key === "j" || e.key === "k") { cur = Math.max(0, Math.min(v.length - 1, cur + (e.key === "j" ? 1 : -1))); render(); list.children[cur].scrollIntoView({block: "center"}); }
  if (e.key === "y" || e.key === "n") { answer(v[cur].id, e.key === "y"); }
});
[split, type].forEach(s => s.addEventListener("change", () => { cur = 0; render(); }));
document.getElementById("export").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify({reviewer: "", exported: new Date().toISOString(), answers: store}, null, 1)], {type: "application/json"});
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "human_review.json"; a.click();
});
render();
</script></body></html>"""

out = DATA / "review" / "review_sheet.html"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(TEMPLATE.replace("__DATA__", json.dumps(items, ensure_ascii=False).replace("</", "<\\/")))
print(out, len(items))
