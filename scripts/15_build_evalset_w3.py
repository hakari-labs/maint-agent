"""評価セットの B の残り半分と D を足す (設計書 §4.5・週 3)。週 2 の 10_build_evalset.py の続き。

B (複数の文書をたどる問い)
1. 週 2 に使った単位 (問いにした物・落とした物・審査で外した物) を除いた残りから選ぶ。分けた問いは動かさない。
2. 正解の手順の頁を、本文の文字で機械で確かめる (hozen.evalset.verify_b_gold)。通らない単位は問いにしない。
3. 開発用とテスト用で同じ症状・同じ手順を持たないように、先に分けを決める: 既存の問いと症状か手順の頁が重なる単位は、
   その問いと同じ側にしか入れない。開発用とテスト用の両方に重なる単位は使わない。
4. 冊を層にして種 SEED で選び (週 2 と同じ層)、下書き (Sonnet 5.5) と点検 (Opus 5.5) を通す。落ちた物は同じ層の控えで補う。

D (作業記録の問い)
MaintIE の人の注釈 (gold_release.json・MIT・1,076 件) から、部位や状態ごとに「どの処置が多いか」を数えて作る。
正解は頁ではなく集計 (gold_agg)。同じ記録を使う集計の組は、開発用とテスト用の片方にまとめる。

review_status は llm_checked (人は見ていない)。LLM は claude CLI だけ。
使い方: CUDA_VISIBLE_DEVICES="" .venv/bin/python -I scripts/15_build_evalset_w3.py
"""

import hashlib
import json
import os
import random
import re
import urllib.request
from collections import Counter, defaultdict

from hozen import DATA, ROOT
from hozen.evalset import (
    SEED,
    STYLES,
    allocate,
    b_units,
    draft_and_check,
    gold_of,
    load_questions,
    make_pool,
    ngrams,
    norm_symptom,
    public_record,
    verify_b_gold,
    write_questions,
)
from hozen.ingest import OUT as INGEST
from hozen.ingest import read_jsonl
from hozen.llm import ClaudeCLIProvider

BUILD = ROOT / "eval" / "evalset_build.json"
OVERLAP = ROOT / "eval" / "test_overlap_with_dev.json"
B_QUOTA = (11, 21)  # 設計書 §4.5 の B 60 問 (開発用 18・テスト用 42) までの残り。週 2 は開発用 7・テスト用 21
D_SHARE_DEV = 0.3
MAINTIE_URL = "https://raw.githubusercontent.com/nlp-tlp/maintie/master/data/gold_release.json"
MAINTIE = DATA / "maintie" / "gold_release.json"
STOP = {
    "a",
    "an",
    "the",
    "of",
    "to",
    "and",
    "or",
    "is",
    "are",
    "was",
    "be",
    "it",
    "on",
    "in",
    "at",
    "for",
    "with",
    "by",
    "from",
    "this",
    "that",
    "what",
    "which",
    "how",
    "do",
    "does",
    "did",
    "can",
    "could",
    "should",
    "i",
    "my",
    "we",
    "our",
    "you",
    "your",
    "if",
    "when",
    "why",
    "there",
    "any",
    "some",
    "not",
    "no",
    "but",
    "as",
    "so",
    "up",
    "out",
    "its",
    "into",
}

DRY = bool(os.environ.get("DRY"))
provider = ClaudeCLIProvider(raw_dir=DATA / "evalset_raw")
build = json.loads(BUILD.read_text())
if "week3" in build:
    raise SystemExit(
        "週 3 の分は作成済みです (eval/evalset_build.json の week3)。やり直すなら questions.jsonl と build の week3 を戻してから回す。"
    )
existing = load_questions()
week3: dict = {"seed": SEED, "b_quota": B_QUOTA}

# ---- 症状・手順の重なりの印 (開発用とテスト用で同じ症状・同じ手順を持たない) ----


def tokens(slug, symptom, sym_pages, proc_pages=None):
    sym = re.sub(r"\bcont\b", "", norm_symptom(symptom)).strip()
    out = {("sym", slug, sym), ("pages", slug, tuple(sorted(sym_pages)))}
    if proc_pages:
        out.add(("proc", slug, tuple(sorted(proc_pages))))
    return out


def q_tokens(q):
    if q["type"] not in ("A", "B"):
        return set()
    sym_pages = [g["page"] for g in q["gold"][0]]
    proc = [g["page"] for g in q["gold"][1]] if q["type"] == "B" else None
    return tokens(q["slug"], q["source"].get("symptom", ""), sym_pages, proc)


# ================= B =================
pool = make_pool(b_units(), "B")
by_id = {u["id"]: u for u in pool}
dropped_w2 = {d["id"] for d in build["dropped"]["B"]} | {
    d["id"] for d in build.get("dropped_after_review", []) if d["id"].startswith("B")
}
used = {q["id"] for q in existing if q["type"] == "B"} | dropped_w2
for q in existing:  # 週 2 の問いと単位の対応が崩れていないか (id は key の順の通し番号)
    if q["type"] == "B":
        assert by_id[q["id"]]["ref"] == q["source"]["ref"], q["id"]

# 構成選びで見た問い = いま開発用にある問い + 審査で外した開発用の B (B112・B038。検索の比べでは見ていた)
seen_dev = [q_tokens(q) for q in existing if q["split"] == "dev"] + [
    tokens(by_id[i]["slug"], by_id[i]["symptom"], by_id[i]["gold_pages"], by_id[i]["proc_pages"])
    for i in ("B112", "B038")
]
status: dict[tuple, set] = defaultdict(set)
for q in existing:
    for t in q_tokens(q):
        status[t].add(q["split"])
for toks in seen_dev:
    for t in toks:
        status[t].add("dev")

remaining = [u for u in pool if u["id"] not in used]
gate_fail = {u["id"]: verify_b_gold(u) for u in remaining}
cands = [u for u in remaining if not gate_fail[u["id"]]]
# 週 2 に使った B のうち、この確かめを通らない物 (人の確認で先に見る)
w2_gate = {q["id"]: verify_b_gold(by_id[q["id"]]) for q in existing if q["type"] == "B"}
w2_gate_labeled = {i: verify_b_gold(by_id[i]) for i in sorted(dropped_w2)}

# 症状や手順を共有する単位は同じ側にまとめる (union-find)
parent: dict[str, str] = {}


def find(x):
    parent.setdefault(x, x)
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


tok_of = {u["id"]: tokens(u["slug"], u["symptom"], u["gold_pages"], u["proc_pages"]) for u in cands}
first_by_tok: dict[tuple, str] = {}
for u in cands:
    find(u["id"])
    for t in tok_of[u["id"]]:
        if t in first_by_tok:
            parent[find(u["id"])] = find(first_by_tok[t])
        first_by_tok.setdefault(t, u["id"])
comp_status: dict[str, set] = defaultdict(set)
for u in cands:
    for t in tok_of[u["id"]]:
        comp_status[find(u["id"])] |= status.get(t, set())
conflict = [u for u in cands if comp_status[find(u["id"])] >= {"dev", "test"}]
cands = [u for u in cands if comp_status[find(u["id"])] < {"dev", "test"}]
for u in cands:
    st = comp_status[find(u["id"])]
    u["comp"] = find(u["id"])
    u["forced"] = next(iter(st)) if st else None

rng = random.Random(SEED + 3)  # 週 3 の流れ (週 2 の流れ SEED は動かさない)
strata: dict[str, list] = defaultdict(list)
for u in sorted(cands, key=lambda u: u["key"]):
    strata[u["book"]].append(u)
for k in sorted(strata):
    rng.shuffle(strata[k])
take = allocate({k: len(v) for k, v in strata.items()}, sum(B_QUOTA))
n_dev = allocate({k: v for k, v in take.items() if v}, B_QUOTA[0])
assigned: dict[str, str] = {}  # 単位のまとまり -> 側
picked: list[dict] = []
picked_ids: set[str] = set()


def can_place(u, split):
    return u["forced"] in (None, split) and assigned.get(u["comp"], split) == split and u["id"] not in picked_ids


def place(u, split):
    assigned[u["comp"]] = split
    picked_ids.add(u["id"])
    picked.append(dict(u, split=split))


for k in sorted(strata):  # 開発用 (入れられる単位が少ない側) を先に
    for split, n in (("dev", n_dev.get(k, 0)), ("test", take[k] - n_dev.get(k, 0))):
        got = 0
        for u in strata[k]:
            if got >= n:
                break
            if can_place(u, split):
                place(u, split)
                got += 1
for split, quota in zip(("dev", "test"), B_QUOTA):  # 層の中で足りなかった分は、ほかの層から
    short = quota - sum(p["split"] == split for p in picked)
    for k in sorted(strata):
        for u in strata[k]:
            if short > 0 and can_place(u, split):
                place(u, split)
                short -= 1
reserve = [u for k in sorted(strata) for u in strata[k] if u["id"] not in picked_ids]
for split in ("dev", "test"):
    group = [p for p in picked if p["split"] == split]
    off = rng.randrange(len(STYLES))
    for i, u in enumerate(group):
        u["style"] = STYLES[(i + off) % len(STYLES)]
print(
    "B 候補",
    len(remaining),
    "確かめで落ちた",
    sum(bool(v) for v in gate_fail.values()),
    "重なりで使えない",
    len(conflict),
    "選んだ",
    dict(Counter(p["split"] for p in picked)),
    flush=True,
)


def fill_b(todo, rounds=5):
    kept, dropped = [], []
    for r in range(rounds):
        if not todo:
            break
        done = draft_and_check(todo, provider, f"B3_r{r}")
        bad = [u for u in done if u["check"]["verdict"] == "drop"]
        kept += [u for u in done if u not in bad]
        dropped += [{"id": u["id"], "split": u["split"], "reason": u["check"]["reason"][:200]} for u in bad]
        todo = []
        for u in bad:
            rep = next((x for x in reserve if x["book"] == u["book"] and can_place(x, u["split"])), None) or next(
                (x for x in reserve if can_place(x, u["split"])), None
            )
            if rep is not None:
                reserve.remove(rep)
                place(rep, u["split"])
                todo.append(dict(picked[-1], style=u["style"]))
    return kept, dropped


if DRY:
    for p in sorted(picked, key=lambda p: (p["split"], p["id"])):
        print(p["id"], p["split"], p["style"], p["book"], p["ref"], p["symptom"][:50])
    print("gate_fail", {i: v for i, v in gate_fail.items() if v})
b_kept, b_dropped = ([], []) if DRY else fill_b([dict(p) for p in picked])
week3["b"] = {
    "remaining_units": len(remaining),
    "gate_failed": {i: v for i, v in gate_fail.items() if v},
    "conflict_units": [u["id"] for u in conflict],
    "candidates": len(cands),
    "picked": dict(Counter(p["split"] for p in picked[: sum(B_QUOTA)])),
    "dropped": b_dropped,
    "unfilled": {s: q - sum(u["split"] == s for u in b_kept) for s, q in zip(("dev", "test"), B_QUOTA)},
    "week2_b_gate": {
        "passed_questions": sorted(i for i, v in w2_gate.items() if not v),
        "failed_questions": {i: v for i, v in w2_gate.items() if v},
        "failed_dropped_in_w2": {i: bool(v) for i, v in w2_gate_labeled.items()},
    },
}

PAGES: dict = {}


def page_text(slug, page):
    if slug not in PAGES:
        PAGES[slug] = {p["page"]: p["text"] for p in read_jsonl(INGEST / slug / "pages.jsonl")}
    return PAGES[slug].get(page, "")


def leak(u):
    """10_build_evalset.py の leak と同じ測り方 (問いの英語の内容語のうち正解の頁にある割合・正解の頁と共通の最長の語の並び)。"""
    words = [w for w in re.findall(r"[a-z0-9]+", u["en_gloss"].lower()) if w not in STOP]
    gold_text = " ".join(page_text(g["slug"], g["page"]) for grp in u["gold"] for g in grp).lower()
    vocab = set(re.findall(r"[a-z0-9]+", gold_text))
    longest = max((n for n in range(1, 30) if ngrams(u["en_gloss"], n) & ngrams(gold_text, n)), default=0)
    return {
        "content_overlap": round(sum(w in vocab for w in words) / max(1, len(words)), 3),
        "longest_common_run": longest,
    }


new_rows = []
for u in b_kept:
    u["gold"] = gold_of(u)
    rec = public_record(u)
    rec["leak"] = leak(rec)
    rec["machine_gate"] = "passed"
    new_rows.append(rec)

# ================= D =================
if not MAINTIE.exists():
    MAINTIE.parent.mkdir(parents=True, exist_ok=True)
    MAINTIE.write_bytes(urllib.request.urlopen(MAINTIE_URL, timeout=60).read())
maintie_sha = hashlib.sha256(MAINTIE.read_bytes()).hexdigest()
records = json.loads(MAINTIE.read_text())


def sing(w):
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith(("ss", "us")):
        return w
    if w.endswith("es") and w[:-2].endswith(("x", "ch", "sh", "s")):
        return w[:-2]
    return w[:-1] if w.endswith("s") and len(w) > 3 else w


def surf(x, e):
    return " ".join(sing(t.lower()) for t in x["tokens"][e["start"] : e["end"]])


MAINT = "Activity/MaintenanceActivity/"
cells = defaultdict(lambda: defaultdict(set))  # (種類, 値) -> 処置 -> 記録の番号
members = defaultdict(Counter)
for i, x in enumerate(records):
    E = x["entities"]
    acts: dict[int, set] = defaultdict(set)
    for r in x["relations"]:
        h, t = E[r["head"]], E[r["tail"]]
        if (
            r["type"] == "hasParticipant/hasPatient"
            and t["type"].startswith("PhysicalObject")
            and h["type"].startswith(MAINT)
        ):
            acts[r["tail"]].add(h["type"].split("/")[-1])
    for po, al in acts.items():
        cls = "/".join(E[po]["type"].split("/")[:3])
        for a in al:
            cells[("part_word", surf(x, E[po]))][a].add(i)
            cells[("part_class", cls)][a].add(i)
        members[cls][surf(x, E[po])] += 1
    kinds = {e["type"].split("/")[-1] for e in E if e["type"].startswith(MAINT)}
    for e in E:
        if e["type"].startswith("State"):
            for a in kinds:
                cells[("symptom_word", surf(x, e))][a].add(i)

NOT_A_SYMPTOM = {"need", "require", "required"}  # 「交換が要る」は処置の言い換えで、症状ではない
NOT_A_PART = {"machine"}  # 設備全体で、部位ではない
MIN_RECORDS = {"part_word": 4, "symptom_word": 4, "part_class": 6}
accepted, d_skipped = [], Counter()
for fam in ("part_word", "symptom_word", "part_class"):
    for (f, value), by_action in sorted(cells.items(), key=lambda kv: (-len(set().union(*kv[1].values())), kv[0])):
        if f != fam:
            continue
        texts = set().union(*by_action.values())
        if (fam == "symptom_word" and value in NOT_A_SYMPTOM) or (fam == "part_word" and value in NOT_A_PART):
            d_skipped["not_a_part_or_symptom"] += 1
        elif len(texts) < MIN_RECORDS[fam]:
            d_skipped["too_few_records"] += 1
        elif (
            max(len(t) for t in by_action.values()) < 3
            or sum(len(t) == max(len(x) for x in by_action.values()) for t in by_action.values()) > 2
        ):
            d_skipped["no_clear_top"] += 1  # 最多が 2 件以下か、3 つ以上が同数 (「多い処置」を言えない)
        elif any(len(texts & a["texts"]) / min(len(texts), len(a["texts"])) > 0.5 for a in accepted):
            d_skipped["same_records_as_another_cell"] += 1
        else:
            counts = {a: len(t) for a, t in by_action.items()}
            top = sorted(a for a, n in counts.items() if n == max(counts.values()))
            accepted.append(
                {
                    "key": f"D:{fam}:{value}",
                    "family": fam,
                    "value": value,
                    "texts": texts,
                    "n": len(texts),
                    "counts": dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))),
                    "top": top,
                    "members": [w for w, _ in members[value].most_common(6)] if fam == "part_class" else [],
                }
            )
print("D 集計の組", len(accepted), dict(d_skipped), flush=True)

# 記録を 2 件以上共有する組は同じ側へ (union-find)。その後、組の数が全体の 3 割になるまで開発用へ
parent = {}
for i, c in enumerate(accepted):  # 記録を 2 件以上共有する組は同じ側へ (1 件だけの共有は、別々の問いと見てよい)
    find(c["key"])
    for o in accepted[:i]:
        if len(c["texts"] & o["texts"]) >= 2:
            parent[find(c["key"])] = find(o["key"])
groups: dict[str, list] = defaultdict(list)
for c in accepted:
    groups[find(c["key"])].append(c)
if DRY:
    print("D 組:", sorted((len(g), [c["value"] for c in g][:6]) for g in groups.values())[-4:])
rng2 = random.Random(SEED + 5)
fam_total = Counter(c["family"] for c in accepted)
for fam in (
    "symptom_word",
    "part_class",
    "part_word",
):  # 種類ごとに約 3 割を開発用へ (組をまとめた側に引きずられる分は許す)
    target = max(1, round(D_SHARE_DEV * fam_total[fam]))
    have = sum(c.get("split") == "dev" and c["family"] == fam for c in accepted)
    order = sorted(g for g in groups if any(c["family"] == fam and "split" not in c for c in groups[g]))
    rng2.shuffle(order)
    for g in order:
        if any("split" in c for c in groups[g]):
            continue
        add = sum(c["family"] == fam for c in groups[g])
        if have + add <= target:
            have += add
            for c in groups[g]:
                c["split"] = "dev"
for c in accepted:
    c.setdefault("split", "test")
cross_shared = sum(
    len(c["texts"] & o["texts"]) >= 1 for i, c in enumerate(accepted) for o in accepted[:i] if c["split"] != o["split"]
)
for split in ("dev", "test"):
    group = sorted((c for c in accepted if c["split"] == split), key=lambda c: c["key"])
    off = rng2.randrange(len(STYLES))
    for i, c in enumerate(group):
        c["style"] = STYLES[(i + off) % len(STYLES)]

JA_ACTION = {
    "Replace": "交換",
    "Repair": "修理",
    "Inspect": "点検",
    "Service": "整備 (給油・清掃など)",
    "Diagnose": "診断",
    "Calibrate": "校正",
    "Adjust": "調整",
}


def d_unit(c):
    n = c["n"]
    sample_ids = sorted(c["texts"])[:: max(1, len(c["texts"]) // 5)][:5]
    desc = {
        "part_word": f"work orders that record a maintenance job on this part: {c['value']}",
        "symptom_word": f"work orders that mention the condition '{c['value']}' together with a maintenance job",
        "part_class": "work orders that record a maintenance job on a part of this kind (member words: "
        + ", ".join(c["members"])
        + ")",
    }[c["family"]]
    ev = [f"{a}: {k} of {n} work orders" for a, k in c["counts"].items()]
    ev.append(
        "most frequent: "
        + (
            c["top"][0]
            if len(c["top"]) == 1
            else " and ".join(c["top"]) + " (a tie: ask for the most frequent kinds of work, plural)"
        )
    )
    ev.append("sample work orders: " + " | ".join(records[i]["text"] for i in sample_ids))
    return dict(
        c,
        type="D",
        subtype=c["family"],
        symptom=desc,
        group="",
        equipment="heavy mining machines (work-order records)",
        evidence=ev,
        source="maintie_gold",
        gold_pages=[],
        ref=None,
        slug=None,
        book=None,
        tm=None,
    )


d_pool = make_pool([d_unit(c) for c in accepted], "D")
d_by_key = {u["key"]: u for u in d_pool}
if DRY:
    for u in d_pool:
        print(u["id"], u["split"], u["style"], u["key"], u["n"], u["counts"], u["top"])
    raise SystemExit("DRY: LLM は呼ばない")
d_done = draft_and_check([dict(u) for u in d_pool], provider, "D_r0")  # 集計の組はこれで全部で、控えは無い
d_kept = [u for u in d_done if u["check"]["verdict"] != "drop"]
d_dropped = [
    {"id": u["id"], "split": u["split"], "reason": u["check"]["reason"][:200]}
    for u in d_done
    if u["check"]["verdict"] == "drop"
]
for u in d_kept:
    n = u["n"]
    top = u["top"]
    u["gold"] = []
    u["gold_agg"] = {
        "corpus": "maintie_gold",
        "corpus_sha256": maintie_sha,
        "cell": {"kind": u["family"], "value": u["value"]},
        "members": u["members"],
        "n_records": n,
        "counts": u["counts"],
        "top": top,
        "top_share": round(u["counts"][top[0]] / n, 3),
        "record_ids": sorted(u["texts"]),
    }
    u["answer_note"] = (
        "最も多いのは "
        + (JA_ACTION[top[0]] if len(top) == 1 else "と".join(JA_ACTION[a] for a in top) + " (同数)")
        + f" ({u['counts'][top[0]]}/{n} 件)"
    )
    u["symptom"] = f"{u['family']}: {u['value']}"
    rec = public_record(u)
    rec["leak"] = {
        "action_words_in_question": len(
            re.findall(r"(?i)replac|repair|inspect|servic|diagnos|calibrat|adjust", u["en_gloss"] + u["question"])
        )
    }
    new_rows.append(rec)
week3["d"] = {
    "source": {"url": MAINTIE_URL, "sha256": maintie_sha, "records": len(records), "license": "MIT"},
    "cells": len(accepted),
    "skipped": dict(d_skipped),
    "min_records": MIN_RECORDS,
    "dropped": d_dropped,
    "counts": dict(Counter(f"D_{u['split']}" for u in d_kept)),
    "families": dict(Counter(u["family"] for u in d_kept)),
    "tie_cells": sum(len(u["top"]) > 1 for u in d_kept),
    "records_per_cell": sorted(c["n"] for c in accepted),
    "cross_split_pairs_sharing_one_record": cross_shared,
}

# ================= 書き出し =================
all_rows = existing + new_rows
write_questions(all_rows)
build["week3"] = week3
counts = Counter((r["type"], r["split"]) for r in all_rows)
build["counts"] = {f"{t}_{s}": n for (t, s), n in sorted(counts.items())}
build["review_status"] = Counter(r["review_status"] for r in all_rows)
build["check_verdicts"] = Counter(f"{r['type']}_{r['check']['verdict']}" for r in all_rows)
BUILD.write_text(json.dumps(build, ensure_ascii=False, indent=1, default=dict))


# 開発用と同じ症状・同じ手順を正解に持つテスト用の問い (A・B)
def overlap_tokens(q):
    """重なりの見出しは週 2 と同じ「同じ症状」に、同じ手順の頁を足した物 (症状の頁の組だけが同じ別の症状は数えない)。"""
    return {t for t in q_tokens(q) if t[0] != "pages"}


dev_tok: dict[tuple, list] = defaultdict(list)
for q in all_rows:
    if q["split"] == "dev" and q["type"] in ("A", "B"):
        for t in overlap_tokens(q):
            dev_tok[t].append(q["id"])
for i in ("B112", "B038"):  # 審査で外したが、構成選びの時には見ていた開発用の B
    for t in tokens(by_id[i]["slug"], by_id[i]["symptom"], by_id[i]["gold_pages"], by_id[i]["proc_pages"]):
        if t[0] != "pages":
            dev_tok[t].append(i)
found: dict[str, dict] = {}
for q in all_rows:
    if q["split"] == "test" and q["type"] in ("A", "B"):
        for t in overlap_tokens(q):
            if t in dev_tok:
                f = found.setdefault(q["id"], {"partners": set(), "basis": set()})
                f["partners"] |= set(dev_tok[t])
                f["basis"].add({"sym": "症状", "proc": "手順の頁"}[t[0]])
old = json.loads(OVERLAP.read_text())
week2 = old.setdefault("test_ids_week2", old["test_ids"])  # 回し直しても週 2 の一覧を上書きしない
new_ids = sorted(set(found) - set(week2))
old["test_ids"] = sorted(set(old["test_ids"]) | set(found))
old["n"] = len(old["test_ids"])
old["dev_partners"] = {
    **old["dev_partners"],
    **{i: sorted(found[i]["partners"] | set(old["dev_partners"].get(i, []))) for i in found},
}
old["week3"] = {
    "rule": "週 2 の規則 (同じ冊で同じ症状) に、同じ手順の頁を足して測り直した。週 3 の B は、既存の問いと症状や手順が重なる単位を反対側へ入れないように選んだので、新しく重なったテスト用の問いは 0。",
    "added_ids": new_ids,
    "basis": {i: sorted(found[i]["basis"]) for i in new_ids},
}
OVERLAP.write_text(json.dumps(old, ensure_ascii=False, indent=1))
print(json.dumps(build["counts"]), "week3 追加", len(new_rows), "重なり (追記)", new_ids, flush=True)
