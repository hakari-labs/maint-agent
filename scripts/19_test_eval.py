"""テスト用の評価を 1 回だけ回す台本 (設計書 §4.5〜§4.8)。二度目を止める決まりは hozen/testeval.py の先頭。

    .venv/bin/python -I scripts/19_test_eval.py sample --n 60 --seed 20261127  # 比べの問いを層別に無作為に選ぶ (1 回だけ)
    .venv/bin/python -I scripts/19_test_eval.py freeze              # 開発用で決めた構成 (eval/test_config.toml) を凍結
    .venv/bin/python -I scripts/19_test_eval.py run                 # 全構成を順に (見出しの数字の main から)
    .venv/bin/python -I scripts/19_test_eval.py run --config main   # 1 構成だけ。落ちたら同じ命令で続きから
    .venv/bin/python -I scripts/19_test_eval.py report              # eval/test_report.md を作り直す (LLM なし)
    .venv/bin/python -I scripts/19_test_eval.py template            # 数字の欄が空の雛形 eval/test_report_template.md

台本の確かめ (開発用の問いをテスト用の代わりに流す。data/test_standin/ に書き、本番の記録には触らない):
    .venv/bin/python -I scripts/19_test_eval.py run --config main --stand-in A020,C039 --max-calls 20
    .venv/bin/python -I scripts/19_test_eval.py report --stand-in
"""

import argparse
import json
import os
import sys

from gateledger import Ledger, Rubric

from hozen import ROOT
from hozen.evalset import load_questions
from hozen.llm import CallBudget, ClaudeCLIProvider
from hozen.search import Index
from hozen.testeval import (
    LEDGER,
    REPORT,
    RUNS,
    STAND_IN,
    TEMPLATE,
    check_frozen,
    freeze,
    load_config,
    load_runs,
    make_sample,
    order_by,
    readiness_problems,
    render_report,
    run_config,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="テスト用の評価を 1 回だけ回す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("freeze", help="構成と、答えを変えうるファイルの指紋を eval/test_freeze.json に記録する")
    run = sub.add_parser("run", help="テスト用を構成ごとに 1 回だけ流す")
    smp = sub.add_parser("sample", help="比べの構成に流す問いを、種類で層別に無作為に選んで記録する (選び直せない)")
    smp.add_argument("--n", type=int, required=True)
    smp.add_argument("--seed", type=int, required=True)
    run.add_argument("--config", nargs="*", help="構成の名前 (省くと全部・main から)")
    run.add_argument("--max-calls", type=int, help="claude -p の呼び出しの上限 (この命令の中の合計)")
    run.add_argument("--stand-in", help="テスト用の代わりに流す開発用の問いの id (コンマ区切り)。台本の確かめ用")
    rep = sub.add_parser("report", help="回した結果からレポートを作り直す")
    rep.add_argument("--stand-in", action="store_true", help="確かめの結果 (data/test_standin/) から作る")
    sub.add_parser("template", help="数字の欄が空の雛形を書く")
    args = ap.parse_args()
    cfg = load_config()

    if args.cmd == "sample":
        path = ROOT / cfg["compare_sample"]
        if path.exists():
            raise SystemExit(f"比べの問いはもう選んであります ({path})。選び直さない")
        record = make_sample(_test_questions(cfg), args.n, args.seed)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in record.items() if k != "main_order"}, ensure_ascii=False))
    elif args.cmd == "freeze":
        record = freeze()
        print(json.dumps(record, ensure_ascii=False, indent=1))
    elif args.cmd == "template":
        TEMPLATE.write_text(render_report(cfg, dict.fromkeys(cfg["configs"]), title="テスト用の評価レポート (雛形)"))
        print(f"雛形: {TEMPLATE}")
    elif args.cmd == "report":
        out_dir, path = (STAND_IN, STAND_IN / "report.md") if args.stand_in else (RUNS, REPORT)
        path.write_text(render_report(cfg, load_runs(cfg, out_dir), title=_title(args.stand_in), **_extras(cfg)))
        print(f"レポート: {path}")
    else:
        config_fp = check_frozen()
        names = args.config or [cfg["main"]] + [n for n in cfg["configs"] if n != cfg["main"]]
        if unknown := [n for n in names if n not in cfg["configs"]]:
            ap.error(f"構成がありません: {unknown} (あるのは {list(cfg['configs'])})")
        ledger = Ledger(LEDGER)
        if args.stand_in:
            dev = {q["id"]: q for q in load_questions("dev", ROOT / cfg["questions"])}
            ids = args.stand_in.split(",")
            if missing := [i for i in ids if i not in dev]:
                ap.error(f"開発用に無い id です: {missing}")
            questions, out_dir = [dev[i] for i in ids], STAND_IN
            per_config = dict.fromkeys(names, questions)
        else:
            questions, out_dir = _test_questions(cfg), RUNS
            rubric_id = Rubric.load(ROOT / cfg["rubric"]).id
            if problems := readiness_problems(questions, ledger, rubric_id, cfg["judge_model"]):
                raise SystemExit("テスト用はまだ回せません:\n- " + "\n- ".join(problems))
            sample = _sample(cfg)
            if sample is None:
                raise SystemExit(f"比べの問いを選んでいません ({cfg['compare_sample']})。先に sample")
            per_config = {
                n: order_by(questions, sample["main_order"] if n == cfg["main"] else sample["ids"]) for n in names
            }
        overlap = set(json.loads((ROOT / cfg["overlap"]).read_text())["test_ids"])
        provider = ClaudeCLIProvider(raw_dir=out_dir / "raw")
        budget = CallBudget(provider, args.max_calls) if args.max_calls else provider
        index = Index.open(cfg["embedder"])
        for name in names:
            run_config(
                name,
                cfg,
                per_config[name],
                out_dir,
                budget,
                config_fp=config_fp,
                ledger=ledger,
                index=index,
                overlap=overlap,
            )
        path = STAND_IN / "report.md" if args.stand_in else REPORT
        extras = {} if args.stand_in else _extras(cfg)
        path.write_text(render_report(cfg, load_runs(cfg, out_dir), title=_title(bool(args.stand_in)), **extras))
        print(f"レポート: {path}" + (f"  claude -p {budget.used} 回" if isinstance(budget, CallBudget) else ""))
    return 0


def _test_questions(cfg: dict) -> list[dict]:
    """本番に流すテスト用の問い。drop_panel_ng なら、合議が「正解の資料と合っていない」とした問いを除く。"""
    return load_questions("test", ROOT / cfg["questions"], drop_panel_ng=cfg.get("drop_panel_ng", False))


def _sample(cfg: dict) -> dict | None:
    path = ROOT / cfg["compare_sample"]
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _extras(cfg: dict) -> dict:
    """レポートに書く、流さなかった問いと比べの問いの一覧。"""
    excluded = [
        {"id": q["id"], "type": q["type"]}
        for q in load_questions("test", ROOT / cfg["questions"])
        if cfg.get("drop_panel_ng") and (q.get("panel_check") or {}).get("final") == "ng"
    ]
    return {"excluded": excluded, "sample": _sample(cfg)}


def _title(stand_in: bool) -> str:
    return (
        "テスト用の評価レポート (確かめ: 開発用の問いを代わりに流した・数字は使わない)"
        if stand_in
        else "テスト用の評価レポート"
    )


if __name__ == "__main__":
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    sys.exit(main())
