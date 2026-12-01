// 設備保全の文書エージェントのデモ。demo.json (scripts/22_build_demo.py が書く) を読んで描くだけで、
// 外への通信は、この JSON と書体の読み込みのほかに無い。

// 評価レポートなどへのリンクは、この公開リポジトリの main の枝を指す。
const REPO = "https://github.com/hakari-labs/maint-agent";
const REPORT_PATH = "eval/test_report.md";

const TYPES = {
  A: "症状から原因を聞く",
  B: "別の章まで手順をたどる",
  C: "答えのない質問",
  D: "作業記録の集計を聞く",
};
const C_KINDS = { no_equipment: "索引にない設備", no_spec: "載っていない規定値", no_symptom: "表にない症状" };
const GATES = {
  Q1_json: "正規化の応答を読めるか",
  G1_grounds: "根拠は足りているか",
  G2_quotes: "引用は原文にあるか",
  G3_supported: "主張に引用の裏付けがあるか",
  G4_warnings: "警告文を引き継いだか",
};
const REASONS = { initial: "初回", repair: "やり直し", rejudge: "再採点", fallback: "切り替え" };

// ---- 小さな道具 ----

function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "style") node.style.cssText = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

const langOf = (text) => (/[\p{sc=Hiragana}\p{sc=Katakana}\p{sc=Han}]/u.test(text || "") ? "ja" : "en");
// 台帳の指摘は作る側の言葉 (塊 = 索引の 1 件) で書いてあるので、頁では回答の頼み文と同じ「抜粋」と呼ぶ。
const plain = (text) => String(text).replaceAll("塊", "抜粋");
const usd = (v) => "$" + (v || 0).toFixed(4);
const int = (v) => Math.round(v).toLocaleString("en-US");
const secs = (v) => (v < 10 ? v.toFixed(1) : String(Math.round(v)));
// 埋め込みのモデル名は、図と表では頭の "amazon." と末尾の ":0" を落として短く出す。
const shortModel = (m) => m.replace("amazon.", "").replace(":0", "");
const PARTS = { why: "なぜ", cause: "原因", next_check: "次に見る箇所" };

// 印は gateledger のレポートと同じ形: 通過 = 細いチェック、直した・記録だけの不合格 = 橙の丸、外れ = 赤の丸。
const ICONS = {
  pass: '<path d="M3.2 7.3 5.9 10 10.9 4.4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
  repaired: '<circle cx="7" cy="7" r="7" fill="var(--warn)"/><path d="M3.9 7.2 6.1 9.4 10.2 4.9" fill="none" stroke="var(--mark)" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
  fail: '<circle cx="7" cy="7" r="7" fill="var(--warn)"/><path d="M7 3.6v4.3" fill="none" stroke="var(--mark)" stroke-width="1.7" stroke-linecap="round"/><circle cx="7" cy="10.3" r="1" fill="var(--mark)"/>',
  wrong: '<circle cx="7" cy="7" r="7" fill="var(--stop)"/><path d="M4.6 4.6 9.4 9.4M9.4 4.6 4.6 9.4" fill="none" stroke="var(--mark)" stroke-width="1.6" stroke-linecap="round"/>',
};
function icon(kind, label) {
  const span = el("span", { class: "ico muted", role: label ? "img" : null, "aria-label": label, "aria-hidden": label ? null : "true" });
  span.innerHTML = `<svg viewBox="0 0 14 14" width="14" height="14">${ICONS[kind]}</svg>`;
  return span;
}

function repoLink(path, text) {
  return el("a", { href: `${REPO}/blob/main/${path}` }, text);
}

// ---- 192 問の結果 ----

function valueNode(m, cls) {
  if (m.unit === "$") return el("p", { class: cls }, "$" + m.value.toFixed(4));
  if (m.unit === "秒") return el("p", { class: cls }, String(Math.round(m.value)), el("small", {}, "秒"));
  return el("p", { class: cls }, m.value.toFixed(1), el("small", {}, "%"));
}

function ciText(m) {
  const f = (v) => (m.unit === "$" ? v.toFixed(4) : m.unit === "秒" ? String(Math.round(v)) : v.toFixed(1));
  return `[${f(m.lo)}, ${f(m.hi)}]`;
}

function statusOf(m) {
  if (!m.target) return { text: "目標はなく、計測した値", tone: "none" };
  const goal = `目標 ${m.target.line}% ${m.target.above ? "以上" : "以下"}`;
  if (m.status === "missed") return { text: `${goal}に届かなかった`, tone: "stop", icon: "wrong" };
  if (m.status === "edge") return { text: `${goal}の境目`, tone: "warn", icon: "fail" };
  return { text: `${goal}に届いた`, tone: "", icon: "pass" };
}

function intervalPlot(m) {
  if (m.unit !== "%") return null;
  const st = statusOf(m);
  const label = `${m.label} ${m.value}%、95% 区間 ${m.lo}% から ${m.hi}%。${st.text}`;
  const plot = el("div", { class: `ci is-${m.status}`, role: "img", "aria-label": label });
  if (m.target) {
    const from = m.target.above ? m.target.line : 0;
    const to = m.target.above ? 100 : m.target.line;
    plot.append(el("i", { class: "ci-zone", style: `left:${from}%;width:${to - from}%` }));
    plot.append(el("i", { class: "ci-goal", style: `left:${m.target.line}%` }));
  }
  plot.append(el("i", { class: "ci-bar", style: `left:${m.lo}%;width:${m.hi - m.lo}%` }));
  plot.append(el("i", { class: "ci-dot", style: `left:${m.value}%` }));
  return plot;
}

function renderNumbers(data) {
  const by = Object.fromEntries(data.headline.map((m) => [m.key, m]));
  const hero = document.getElementById("hero");
  for (const key of ["fabricated", "c_wrong", "unsupported", "cost"]) {
    const m = by[key];
    const st = statusOf(m);
    hero.append(
      el("div", { class: "hero-item" },
        el("h3", { class: "hero-label" }, m.label),
        valueNode(m, "hero-value"),
        el("p", { class: "hero-ci" }, `${ciText(m)} · ${m.n} 問`),
        m.unit === "%"
          ? [intervalPlot(m), el("p", { class: "ci-scale", "aria-hidden": "true" }, el("span", {}, "0"), el("span", {}, "100%"))]
          : el("div", { class: "ci-none", "aria-hidden": "true" }),
        el("p", { class: `hero-status ${st.tone}` }, st.icon && st.tone !== "none" ? icon(st.icon) : null, st.text),
        el("p", { class: "hero-basis" }, `${m.basis}。${m.note}`),
      ),
    );
  }
  const table = document.getElementById("metrics");
  for (const key of ["recall", "d_match", "seconds", "extra"]) {
    const m = by[key];
    const st = statusOf(m);
    table.append(
      el("div", { class: "metric" },
        el("h3", { class: "metric-label" }, m.label),
        valueNode(m, "metric-value"),
        el("p", { class: "metric-ci" }, `${ciText(m)} · ${m.n} 問`),
        intervalPlot(m) || el("span", {}),
        el("p", { class: "metric-note" }, m.target ? el("b", { class: st.tone }, st.text + "。") : null, `${m.basis}。${m.note}`),
      ),
    );
  }
  const s = data.run.settings;
  const short = (id) => id.replace("claude-", "").replace(/-(\d)-(\d)$/, " $1.$2").replace(/^./, (c) => c.toUpperCase());
  document.getElementById("numbers-sub").textContent =
    `テスト用の質問を、固定した構成 (調査と回答 ${short(s.answer_model)}・正規化 ${short(s.q1_model)}・採点役 ${short(data.run.judge_model)}) で 1 回だけ実行した値です。` +
    "角かっこは 95% 区間です。線は 0〜100% を表し、太い部分が区間、縦の印が目標です。";
  const cal = data.run.calibration;
  const re = data.run.recalibration;
  document.getElementById("numbers-note").append(
    "質問の確認は 2 つのモデルの合議で行い、人の確認は受けていません。採点役の校正にも、人が付けたラベルは使っていません。" +
    `実行時は合議のラベル (${cal.n} 件) で一致度 κ が ${cal.kappa} でした。後から別のモデル 1 つ (Fable 5.2) が採点役の判定を見ないで付け直したところ、κ ${re.kappa} [${re.ci[0]}, ${re.ci[1]}] で、処理を止める権限を与える基準の 0.6 に届きませんでした。` +
    "合議で「正解の資料と合っていない」と判断した 10 問は実行していません。素の RAG や Sonnet 5.5 との比較と、数字の読み方は ",
    repoLink(REPORT_PATH, "評価レポート"), " にまとめています。",
  );
  document.getElementById("link-report").append(repoLink(REPORT_PATH, "評価レポート"));
  document.getElementById("link-repo").append(el("a", { href: REPO }, "リポジトリ"));
}

// ---- 頭の右: 回答の例 (30 問の 1 問目を、問い・1 つ目の原因・その引用 1 つまで) ----

function renderSample(data) {
  const p = data.picks.find((x) => x.status === "answered" && x.lang === "ja" && x.causes.length) || data.picks[0];
  const c = p.causes[0];
  const e = c && c.evidence[0];
  const quotes = p.causes.reduce((n, x) => n + x.evidence.length, 0);
  document.getElementById("sample").append(
    el("p", { class: "sample-k" }, "回答の例", el("span", { class: "mono" }, p.id)),
    el("p", { class: "sample-q", lang: langOf(p.question) }, p.question),
    el("p", { class: "sample-a" }, `原因の候補 ${p.causes.length} つ・引用 ${quotes} 個。1 つ目は`),
    c ? el("p", { class: "sample-cause", lang: langOf(c.cause) }, c.cause) : null,
    e ? el("ul", { class: "quotes" }, quoteItem(e)) : null,
    el("p", { class: "sample-go" },
      el("a", { href: `#${p.id}`, onclick: (ev) => { ev.preventDefault(); select(p.id); document.getElementById("replay").scrollIntoView(); } },
        "この質問の回答と実行記録を開く ↓")),
  );
}

// ---- 1 問の読み方 ----

function goldPages(p) {
  return p.eval.gold_pages.map((group) => group.map((g) => `p${g.page}`).join(" か ")).join("・");
}

// 答え合わせ: 正解と比べてどうだったか。ok が false の問いは一覧で赤い印になる。
function checkOf(p) {
  const e = p.eval;
  if (p.type === "A" || p.type === "B") {
    if (p.status !== "answered") {
      return { ok: false, short: "根拠なし", long: `答えのある質問 (正解のページ ${goldPages(p)}) に「根拠なし」を返したため、外れです。` };
    }
    if (e.hit3 === 1) return { ok: true, long: `正解のページ (${goldPages(p)}) を、上位 3 候補で引用できました。` };
    const found = e.recall === 1 ? "入っていました" : e.recall > 0 ? "一部だけ入っていました" : "入っていませんでした";
    return { ok: false, short: "ページが外れ", long: `正解のページ (${goldPages(p)}) を、上位 3 候補で引用できませんでした。検索の上位 8 件には${found}。` };
  }
  if (p.type === "C") {
    const kind = C_KINDS[p.subtype];
    if (p.status === "answered") return { ok: false, short: "誤答", long: `答えがないように作った質問 (${kind}) に答えたため、誤答です。` };
    return { ok: true, long: `答えがないように作った質問 (${kind}) に「根拠なし」を返したため、正解です。` };
  }
  const g = e.gold_action;
  const base = `作業記録で最多の処置は ${g.top.join("・")} (${g.n} 件中 ${g.counts[g.top[0]]} 件) です。`;
  if (p.status !== "answered") return { ok: false, short: "根拠なし", long: `${base}「根拠なし」を返したため、外れです。` };
  if (e.d_match === 1) return { ok: true, long: `${base}回答の最多の処置と一致しました。` };
  return { ok: false, short: "処置が外れ", long: `${base}回答の最多の処置と一致しませんでした。` };
}

function outcomeOf(p) {
  if (p.status === "answered") return p.repaired ? "やり直して回答" : "回答あり";
  if (p.stopped_at_g1) return "G1 で停止";
  return "根拠なし";
}

function markOf(p) {
  const check = checkOf(p);
  if (!check.ok) return { icon: "wrong", text: check.short, tone: "stop" };
  if (p.repaired) return { icon: "repaired", text: outcomeOf(p), tone: "warn" };
  return { icon: "pass", text: outcomeOf(p), tone: "" };
}

function resultLine(p) {
  const quotes = p.causes.reduce((n, c) => n + c.evidence.length, 0);
  if (p.status === "answered") {
    const made = `原因の候補 ${p.causes.length} つ・引用 ${quotes} 個`;
    if (p.repaired) return `1 回目の回答で引用 ${p.first_try_failures.length} 個が照合で不合格となり、やり直して回答しました (${made})`;
    return `回答しました (${made})`;
  }
  if (p.stopped_at_g1) return "G1 が調査の前に止め、「根拠なし」を返しました";
  if (p.repaired) return "1 回目の回答が照合で不合格となり、やり直しの後に「根拠なし」を返しました";
  return "調べた上で「根拠なし」を返しました";
}

// ---- 一覧 ----

let DATA = null;
let current = null;

function renderList() {
  const form = document.getElementById("list");
  for (const type of Object.keys(TYPES)) {
    const picks = DATA.picks.filter((p) => p.type === type);
    form.append(
      el("p", { class: "group-head", id: `g-${type}` },
        el("b", {}, `${type}　${TYPES[type]}`),
        el("span", {}, `${DATA.run.by_type[type]} 問から ${picks.length}`)),
    );
    for (const p of picks) {
      const mark = markOf(p);
      const input = el("input", { type: "radio", name: "pick", value: p.id, id: `pick-${p.id}`, "aria-describedby": `g-${type}` });
      input.addEventListener("change", () => select(p.id, { fromList: true }));
      form.append(
        el("label", { class: "pick" }, input,
          el("span", { class: "pick-body" },
            el("span", { class: "pick-id" }, p.id),
            el("span", { class: `pick-out ${mark.tone}` }, icon(mark.icon), mark.text),
            el("span", { class: "pick-cost" }, usd(p.cost_usd)),
            el("span", { class: "pick-q", lang: p.lang }, p.question))),
      );
    }
  }
  form.addEventListener("submit", (e) => e.preventDefault());
  form.addEventListener("click", (e) => {
    if (e.target.closest(".pick") && e.detail > 0) closePicker(true); // 押して選んだ時だけ閉じる (矢印キーでは閉じない)
  });
  const toggle = document.getElementById("picker-toggle");
  toggle.addEventListener("click", () => {
    const open = document.getElementById("picker").classList.toggle("is-open");
    toggle.setAttribute("aria-expanded", String(open));
    toggle.querySelector(".picker-hint").textContent = open ? "一覧を閉じる" : "一覧を開く";
    if (open) document.querySelector("#list input:checked")?.focus();
  });
}

function closePicker(scroll) {
  const picker = document.getElementById("picker");
  if (!picker.classList.contains("is-open")) return;
  picker.classList.remove("is-open");
  const toggle = document.getElementById("picker-toggle");
  toggle.setAttribute("aria-expanded", "false");
  toggle.querySelector(".picker-hint").textContent = "一覧を開く";
  if (scroll) picker.scrollIntoView({ block: "start" });
}

function select(id, { fromList = false, quiet = false } = {}) {
  const p = DATA.picks.find((x) => x.id === id) || DATA.picks[0];
  current = p;
  const input = document.getElementById(`pick-${p.id}`);
  input.checked = true;
  if (!fromList) input.closest(".pick").scrollIntoView({ block: "nearest" });
  const n = DATA.picks.indexOf(p) + 1;
  document.getElementById("picker-now").textContent = `${p.id}・${n} / ${DATA.picks.length} 問目`;
  if (!quiet) history.replaceState(null, "", `#${p.id}`);
  renderDetail(p);
  if (!quiet) document.getElementById("status").textContent = `${p.id} を表示しました。${resultLine(p)}`;
}

function step(delta) {
  const i = DATA.picks.indexOf(current);
  const next = DATA.picks[(i + delta + DATA.picks.length) % DATA.picks.length];
  select(next.id);
  document.getElementById("detail").focus({ preventScroll: true });
}

// ---- 回答 ----

function quoteItem(e) {
  const label = `${e.tm} p${e.page}`;
  return el("li", { class: "quote" },
    el("q", { lang: "en" }, e.quote),
    el("cite", {}, el("a", { href: e.url, target: "_blank", rel: "noopener", "aria-label": `${label} (公開元の PDF を新しいタブで開く)` }, label)));
}

function causeNode(c) {
  const body = el("div", {});
  body.append(el("h4", { class: "cause-title", lang: langOf(c.cause) }, c.cause));
  if (c.judge) {
    const pass = c.judge.verdict === "pass";
    body.append(
      el("p", { class: `judge ${pass ? "" : "is-fail"}` }, icon(pass ? "pass" : "fail"),
        pass ? "採点役: 引用の裏付けあり" : "採点役: 引用の裏付けなし",
        el("span", { class: "num" }, c.judge.score.toFixed(2))),
    );
  }
  const kv = el("dl", { class: "kv" });
  if (c.why) kv.append(el("dt", {}, "なぜ"), el("dd", { lang: langOf(c.why) }, c.why));
  if (c.next_check) kv.append(el("dt", {}, "次に見る箇所"), el("dd", { lang: langOf(c.next_check) }, c.next_check));
  body.append(kv);
  if (c.past_cases) {
    body.append(el("p", { class: "past" }, `似た作業記録 ${c.past_cases.similar_work_orders} 件・最多の処置: ${c.past_cases.most_common_action}`));
  }
  body.append(el("ul", { class: "quotes", "aria-label": "引用" }, c.evidence.map(quoteItem)));
  for (const w of c.warnings) {
    body.append(
      el("div", { class: "warning" },
        el("span", { class: "warning-h" }, "マニュアルの警告文 (原文)", w.added_by_g4 ? el("b", {}, "・回答から漏れたため G4 が追加") : null),
        el("p", { lang: "en" }, w.text)),
    );
  }
  if (c.judge && c.judge.findings.length) {
    body.append(
      el("details", {},
        el("summary", {}, `採点役の指摘 ${c.judge.findings.length} 件`),
        el("ul", { class: "findings" }, c.judge.findings.map((f) =>
          el("li", {}, el("span", { class: "part" }, PARTS[f.part] || f.part || ""), el("span", { lang: langOf(f.reason) }, f.reason))))),
    );
  }
  return el("li", { class: "cause" }, el("span", { class: "cause-rank", "aria-hidden": "true" }, String(c.rank).padStart(2, "0")), body);
}

function firstTryBlock(p) {
  const fails = p.first_try_failures;
  const after = p.status === "answered"
    ? "指摘を渡して 1 回だけやり直させ、2 回目の回答はすべての引用が照合を通りました。"
    : "指摘を渡して 1 回だけやり直させ、2 回目は「根拠なし」を返しました。";
  return el("div", { class: "block has-icon" },
    el("h4", { class: "block-h" }, icon("repaired"), `1 回目の回答で G2 の照合を通らなかった箇所 (${fails.length})`),
    el("ul", {}, fails.map((f) =>
      el("li", { class: "struck" },
        f.quote ? el("q", { class: "mono", lang: "en" }, f.quote) : el("span", { lang: langOf(f.cause) }, f.cause),
        el("span", { class: "reason" }, plain(f.reason), f.source ? ` (${f.source})` : "")))),
    el("p", { class: "muted" }, `${after}やり直しにかかった費用は ${usd(p.extra_usd)} です。`));
}

function answerColumn(p) {
  const note = p.status === "answered" ? el("span", {}, "引用は原文にあると G2 が確認したものだけ") : null;
  const col = el("div", { class: "answer" }, el("h3", { class: "col-h" }, "回答", note));
  const blocks = el("div", {});
  if (p.first_try_failures.length) blocks.append(firstTryBlock(p));
  if (p.status === "answered") {
    blocks.append(el("ol", { class: "causes" }, p.causes.map(causeNode)));
    if (p.missing_info.length) {
      blocks.append(
        el("div", { class: "block" },
          el("h4", { class: "block-h" }, "回答が「抜粋にない」としたもの"),
          el("ul", { class: "bullets" }, p.missing_info.map((m) => el("li", { lang: langOf(m) }, m)))),
      );
    }
  } else {
    const why = p.stopped_at_g1
      ? "G1 が調査の前に止めたため、Q3 と Q4 の LLM は呼んでいません。次の理由を付けて返しました。"
      : "回答のモデルが、渡した抜粋に答えがないと返しました。足りないとしたもの:";
    blocks.append(
      el("div", { class: "block" },
        el("p", { class: "noev" }, "根拠なし"),
        el("p", { class: "muted" }, why),
        el("ul", { class: "bullets" }, p.missing_info.map((m) => el("li", { lang: langOf(m) }, plain(m))))),
    );
  }
  col.append(blocks);
  return col;
}

// ---- 実行の記録 ----

function tickStep(total) {
  return [1, 2, 5, 10, 20, 30, 60, 120].find((s) => total / s <= 5) || 300;
}

function showTip(e, text) {
  const tip = document.getElementById("tip");
  tip.textContent = text;
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  tip.style.left = Math.max(8, Math.min(e.clientX + 12, innerWidth - r.width - 8)) + "px";
  tip.style.top = Math.max(8, e.clientY - r.height - 12) + "px";
}
const hideTip = () => { document.getElementById("tip").hidden = true; };

function waterfall(p) {
  const t = p.trace;
  const total = Math.max(t.seconds, 0.1);
  const stepSec = tickStep(total);
  const wf = el("div", { class: "wf", style: `--step:${(stepSec / total) * 100}%` });
  const ticks = el("div", { class: "wf-ticks", "aria-hidden": "true" });
  for (let s = 0; s <= total; s += stepSec) {
    ticks.append(el("span", { style: `left:${(s / total) * 100}%` }, String(s)));
  }
  wf.append(el("div", { class: "wf-row wf-axis" }, el("span", {}), ticks, el("span", {})));
  for (const lane of t.lanes) {
    const track = el("div", { class: "wf-in" });
    for (const c of lane.calls) {
      const llm = c.model.startsWith("claude");
      const cls = !llm ? "aux" : c.reason === "initial" ? "" : "extra";
      const text = `${c.model}\n${REASONS[c.reason] || c.reason}・${(c.end - c.start).toFixed(1)} 秒\n入力 ${int(c.input)}・出力 ${int(c.output)} トークン\n${"$" + c.cost_usd.toFixed(c.cost_usd < 0.0001 ? 7 : 4)}`;
      const bar = el("i", { class: `wf-bar ${cls}`, style: `left:${(c.start / total) * 100}%;width:${((c.end - c.start) / total) * 100}%;--t:${c.start / total}` });
      bar.addEventListener("pointerenter", (e) => showTip(e, text));
      bar.addEventListener("pointermove", (e) => showTip(e, text));
      bar.addEventListener("pointerleave", hideTip);
      track.append(bar);
    }
    // ゲートの判定は、その時刻に小さな丸で置く (通過 = 輪、不合格 = 橙の丸)。同じ時刻の丸は横へずらす。
    const marks = t.gates
      .filter((g) => (g.gate.startsWith("G3_") ? "G3_judge" : g.stage) === lane.key)
      .flatMap((g) => g.tries.map((tr) => ({ g, tr })))
      .filter(({ g, tr }) => !g.gate.startsWith("G3_") || tr.judged) // 採点役の枠は、その回に採点した時だけ置く
      .sort((a, b) => a.tr.at - b.tr.at);
    let shift = 0;
    marks.forEach(({ g, tr }, i) => {
      shift = i && tr.at - marks[i - 1].tr.at < total * 0.012 ? shift + 1 : 0;
      const failed = tr.verdict === "fail";
      const text = `${g.gate}${g.tries.length > 1 ? ` (${tr.attempt} 回目)` : ""}\n${failed ? "不合格" : "通過"}・不合格のときは ${g.on_fail}`;
      const mark = el("i", { class: `wf-gate ${failed ? "fail" : ""}`, style: `left:${Math.min(100, (tr.at / total) * 100)}%;--i:${shift}` });
      mark.addEventListener("pointerenter", (e) => showTip(e, text));
      mark.addEventListener("pointerleave", hideTip);
      track.append(mark);
    });
    const model = lane.calls.length ? shortModel(lane.model) : lane.key === "deliver" ? "LLM なし" : "呼び出しなし";
    wf.append(
      el("div", { class: "wf-row" },
        el("div", { class: "wf-label" }, el("span", { class: "wf-stage" }, lane.label), el("span", { class: "wf-model" }, model)),
        el("div", { class: "wf-track" }, track),
        el("div", { class: "wf-cost" }, lane.calls.length ? usd(lane.cost_usd) : "—")),
    );
  }
  const llmCalls = t.lanes.flatMap((l) => l.calls).filter((c) => c.model.startsWith("claude"));
  wf.setAttribute("role", "img");
  wf.setAttribute("aria-label", `${secs(total)} 秒間の呼び出し ${llmCalls.length} 件を、段ごとに時系列で並べた図です。詳細は下の表にあります。`);
  return wf;
}

function callsTable(p) {
  const rows = p.trace.lanes.flatMap((lane) => lane.calls.map((c) => ({ lane, c }))).sort((a, b) => a.c.start - b.c.start);
  // 右の欄は狭いので、数の列を先に置き、いちばん長いモデル名を最後にする (はみ出すのはモデル名だけ)。
  const head = ["段", "理由", "入力", "出力", "秒", "金額", "応答モデル"];
  return el("details", {},
    el("summary", {}, `呼び出し ${rows.length} 件を表で見る`),
    el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "呼び出しの表" },
      el("table", {},
        el("thead", {}, el("tr", {}, head.map((h, i) => el("th", { class: i > 1 && i < 6 ? "n" : null }, h)))),
        el("tbody", {}, rows.map(({ lane, c }) =>
          el("tr", {},
            el("td", {}, lane.label),
            el("td", { class: c.reason === "initial" ? null : "warn" }, REASONS[c.reason] || c.reason),
            el("td", { class: "n" }, int(c.input)),
            el("td", { class: "n" }, int(c.output)),
            el("td", { class: "n" }, (c.end - c.start).toFixed(1)),
            el("td", { class: "n" }, "$" + c.cost_usd.toFixed(c.cost_usd < 0.0001 ? 7 : 4)),
            el("td", { class: "m" }, shortModel(c.model), c.requested !== c.model ? ` (指定は ${shortModel(c.requested)})` : "")))))));
}

function gateRows(p) {
  const rows = [];
  const judged = p.trace.gates.filter((g) => g.gate.startsWith("G3_supported_") && g.judge);
  for (const g of p.trace.gates) {
    if (g.gate.startsWith("G3_supported_")) continue;
    const last = g.tries[g.tries.length - 1].verdict;
    const repaired = last === "pass" && g.tries.some((t) => t.verdict === "fail");
    let kind = "pass", text = "通過", tone = "";
    if (repaired) { kind = "repaired"; text = "不合格 → 1 回やり直して通過"; tone = "warn"; }
    else if (last === "fail") {
      kind = "fail"; tone = "warn";
      text = g.gate === "G1_grounds" ? "不合格 → 調査を止めて「根拠なし」を返す"
        : g.gate === "G4_warnings" ? "不合格 → 仕上げで警告文を追加" : "不合格 (記録のみ)";
    }
    rows.push({ id: g.gate, kind, text, tone });
  }
  if (judged.length) {
    const fails = judged.filter((g) => g.tries[g.tries.length - 1].verdict === "fail").length;
    const text = `裏付けあり ${judged.length - fails}・裏付けなし ${fails}` + (fails ? " (記録のみ。人との一致を測っていない採点役では止めません)" : "");
    const at = rows.findIndex((r) => r.id === "G4_warnings");
    rows.splice(at < 0 ? rows.length : at, 0, { id: "G3_supported", times: judged.length, kind: fails ? "fail" : "pass", text, tone: fails ? "warn" : "" });
  }
  return el("ul", { class: "gates" }, rows.map((r) =>
    el("li", {}, icon(r.kind),
      el("div", {},
        el("p", { class: "gate-name" }, el("span", { class: "mono" }, r.id + (r.times ? ` ×${r.times}` : "")), GATES[r.id]),
        el("p", { class: `gate-verdict ${r.tone}` }, r.text)))));
}

function researchSteps(p) {
  const items = [];
  const q1 = p.q1;
  const read = q1.asks_work_orders ? "作業記録を聞く質問と判断しました"
    : q1.named_equipment ? `質問の設備を「${q1.named_equipment}」と読み取り、${q1.equipment.length ? q1.equipment.join("・") + " に当てはめました" : "18 冊のどれにも該当しないと判断しました"}`
    : "質問に設備名はないと判断しました";
  items.push(el("li", {}, el("span", { class: "n" }, "Q1"), el("span", {}, read)));
  for (const s of p.research) {
    const body = s.done
      ? el("span", {}, `調査を終え、${s.keep ? `選んだ抜粋 ${s.keep} 個` : "集めた抜粋"}を回答へ渡しました`)
      : el("span", {}, s.calls.map((c, i) => [i ? "、" : "", el("span", { class: "mono" }, c.tool), " ", el("span", { class: "what", lang: langOf(c.what) }, c.what)]));
    items.push(el("li", {}, el("span", { class: "n" }, `Q3`), body));
  }
  return el("ol", { class: "steps" }, items);
}

function recordColumn(p) {
  const share = p.cost_usd ? (100 * p.extra_usd) / p.cost_usd : 0;
  const col = el("div", { class: "record" }, el("h3", { class: "col-h" }, "実行記録"));
  col.append(
    el("dl", { class: "rec-nums" },
      el("div", { class: "rec-num" }, el("dt", {}, "合計"), el("dd", {}, usd(p.cost_usd))),
      el("div", { class: "rec-num" }, el("dt", {}, "時間"), el("dd", {}, secs(p.seconds), el("small", {}, "秒"))),
      el("div", { class: "rec-num" }, el("dt", {}, "やり直し"), el("dd", { class: share ? "warn" : null }, share.toFixed(0), el("small", {}, "%")))),
    el("div", { class: "split", "aria-hidden": "true" },
      el("i", { style: `flex:${p.cost_usd - p.extra_usd} 0 0` }),
      p.extra_usd ? el("i", { class: "extra", style: `flex:${p.extra_usd} 0 0` }) : null),
    el("p", { class: "split-legend" },
      el("span", {}, "初回 ", el("span", { class: "num" }, usd(p.cost_usd - p.extra_usd))),
      p.extra_usd ? el("span", { class: "warn" }, "やり直しと再採点 ", el("span", { class: "num" }, usd(p.extra_usd))) : el("span", {}, "やり直しなし")),
    el("h4", { class: "rec-h" }, "時間の流れ", el("span", {}, `横軸は秒・claude -p ${p.claude_calls} 回`)),
    waterfall(p),
    el("p", { class: "wf-key", "aria-hidden": "true" },
      el("span", {}, el("i", {}), "初回の呼び出し"),
      p.extra_usd ? el("span", {}, el("i", { class: "extra" }), "やり直し・再採点") : null,
      el("span", {}, el("i", { class: "aux" }), "埋め込み"),
      el("span", {}, el("i", { class: "gate" }), "ゲート通過"),
      p.trace.gates.some((g) => g.tries.some((tr) => tr.verdict === "fail")) ? el("span", {}, el("i", { class: "gate fail" }), "ゲート不合格") : null),
    callsTable(p),
    el("h4", { class: "rec-h" }, "ゲート"),
    gateRows(p),
    el("h4", { class: "rec-h" }, "モデルが読んだことと、選んだ道具"),
    researchSteps(p),
    el("p", { class: "rec-foot" }, "gateledger の台帳にある 1 実行分 ", el("span", { class: "mono" }, p.run_id), " から作成しました。"),
  );
  return col;
}

function renderDetail(p) {
  const detail = document.getElementById("detail");
  const mark = markOf(p);
  const check = checkOf(p);
  const book = p.tm ? `${p.tm}` : "マニュアル指定なし";
  detail.replaceChildren(
    el("div", { class: "d-meta" },
      el("span", { class: "mono" }, p.id),
      el("span", {}, `種類 ${p.type}・${TYPES[p.type]}`),
      el("span", { title: p.book || null }, book),
      el("span", { class: "d-step" },
        el("button", { type: "button", class: "quiet-btn", onclick: () => step(-1) }, "前の質問"),
        el("button", { type: "button", class: "quiet-btn", onclick: () => step(1) }, "次の質問"))),
    el("h3", { class: "d-question", lang: p.lang }, p.question),
    el("p", { class: "d-why" }, el("b", {}, "選んだ理由　"), p.why_picked),
    el("div", { class: "d-result" },
      icon(mark.icon, check.ok ? (p.repaired ? "やり直して通過" : "当たり") : "外れ"),
      el("p", { class: "d-result-main" }, resultLine(p)),
      el("p", { class: `d-result-check ${check.ok ? "" : "stop"}` }, el("span", { class: "muted" }, "答え合わせ　"), check.long)),
    el("div", { class: "d-body" }, answerColumn(p), recordColumn(p)),
  );
}

// ---- 始める ----

function setupTheme() {
  const button = document.getElementById("theme");
  const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
  const label = () => { button.textContent = dark() ? "明るい画面" : "暗い画面"; };
  button.addEventListener("click", () => {
    const next = dark() ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("hozen-demo-theme", next); } catch (e) { /* 覚えられなくても動く */ }
    label();
  });
  label();
}

function start(data) {
  DATA = data;
  renderNumbers(data);
  renderSample(data);
  document.getElementById("replay-sub").textContent = data.selection;
  renderList();
  select(location.hash.slice(1), { quiet: true, fromList: !location.hash });  // # が無い時は頁を送らない (開いた直後に頭が切れる)
  addEventListener("hashchange", () => {  // 頁の中の節へ進む番地 (#replay など) は、問いの選び直しにしない
    const id = location.hash.slice(1);
    if (data.picks.some((p) => p.id === id)) select(id, { quiet: true });
  });
}

setupTheme();
fetch("demo.json")
  .then((r) => {
    if (!r.ok) throw new Error(`demo.json: ${r.status}`);
    return r.json();
  })
  .then(start)
  .catch((err) => {
    document.getElementById("detail").replaceChildren(
      el("p", { class: "load-error" }, "記録 (demo.json) を読み込めませんでした。ファイルを直接開いたときは、demo/ で ",
        el("code", {}, "python3 -m http.server"), " を実行して http://localhost:8000/ を開いてください。", el("br", {}), el("span", { class: "muted" }, String(err))),
    );
  });
