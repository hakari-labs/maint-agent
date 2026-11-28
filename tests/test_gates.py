from hozen.gates import (
    MIN_TOP_SIM,
    add_warnings,
    drop_unquoted,
    grounds_findings,
    missing_warnings,
    quote_findings,
    warnings_for,
)

PROC = {
    "id": "m:12:0",
    "page_start": 12,
    "page_end": 13,
    "text": "3-12. Fuel filter.\nWARNING\nDiesel fuel is flammable. Do not smoke\nwithin 50 feet.\n(a) Drain the "
    "water from the\nfuel filter bowl.\nNOTE\nUse a clean container.",
}
TABLE = {
    "id": "m:40:t0",
    "page_start": 40,
    "page_end": 40,
    "text": "Troubleshooting: ENGINE CRANKS BUT FAILS TO START\nWarning: Keep hands away from the fan.\n"
    "Cause: Fuel filter clogged.\nAction: Replace the fuel filter.",
}
CHUNKS = [PROC, TABLE]


def cause(name, *evidence, warnings=()):
    return {
        "cause": name,
        "warnings": list(warnings),
        "evidence": [{"source_id": s, "page": p, "quote": q} for s, p, q in evidence],
    }


def test_G1は類似度が低い時と_名指しの設備が索引に無い時に止める():
    assert grounds_findings(MIN_TOP_SIM + 0.1, None, []) == []
    assert grounds_findings(MIN_TOP_SIM + 0.1, "MEP-805B", ["TM 9-6115-671-14"]) == []
    assert "類似度" in grounds_findings(MIN_TOP_SIM - 0.01, None, [])[0]
    assert "forklift" in grounds_findings(0.9, "forklift", [])[0]
    # 作業記録を聞く問い (D) は、マニュアルとの類似度と設備の判定を当てない
    assert grounds_findings(MIN_TOP_SIM - 0.01, "heavy mining machines", [], asks_work_orders=True) == []


def test_G2は改行と大文字小文字の違いを許し_無い文と頁の外を指す():
    ok = cause("詰まり", ("m:12:0", 13, "drain the water from the fuel filter"))
    assert quote_findings({"causes": [ok]}, CHUNKS) == []
    bad = [
        cause("a", ("m:12:0", 12, "replace the injection pump")),
        cause("b", ("m:99:0", 12, "drain the water from")),
        cause("c", ("m:12:0", 14, "drain the water from")),
        cause("d", ("m:12:0", 12, "fuel filter")),
        {"cause": "e", "evidence": []},
    ]
    reasons = [f["reason"] for f in quote_findings({"causes": bad}, CHUNKS)]
    assert reasons == [
        "引用の文が、指した塊に無い",
        "渡していない塊の id を指している",
        "頁 14 が塊の頁 (12〜13) に入らない",
        "引用が 3 語より短い",
        "引用が 1 つも無い",
    ]


def test_G2は読めない回答も指す():
    assert quote_findings({"parse_error": "Sorry"}, CHUNKS)[0]["reason"] == "回答が JSON として読めない"


def test_合わない引用だけを外し_引用が残らない原因は落とす():
    mixed = cause("詰まり", ("m:40:t0", 40, "Fuel filter clogged"), ("m:40:t0", 40, "the fuel pump is worn"))
    made_up = cause("ポンプ", ("m:40:t0", 40, "the fuel pump is worn"))
    kept, dropped = drop_unquoted({"causes": [mixed, made_up]}, CHUNKS)
    assert [c["cause"] for c in kept] == ["詰まり"] and len(kept[0]["evidence"]) == 1
    assert [c["cause"] for c in dropped] == ["ポンプ"]


def test_警告文は引用より前で_同じ段落の物だけが効く():
    assert warnings_for(PROC, "drain the water from") == [
        "WARNING: Diesel fuel is flammable. Do not smoke within 50 feet."
    ]
    assert warnings_for(PROC, "3-12. Fuel filter") == []  # 警告より前
    assert warnings_for(TABLE, "Fuel filter clogged") == ["WARNING: Keep hands away from the fan."]
    later = {
        "id": "x",
        "page_start": 1,
        "page_end": 1,
        "text": "CAUTION\nUse the ENGINE OFF side.\n(1) Check the oil.\n3.3.8\nLubrication.\n(1) Start up the set.",
    }
    assert warnings_for(later, "Check the oil") == ["CAUTION: Use the ENGINE OFF side."]
    assert warnings_for(later, "Start up the set") == []  # 次の段落の番号で切れる
    assert warnings_for(later, "not in the excerpt") == []
    wrapped = {
        "id": "y",
        "page_start": 1,
        "page_end": 1,  # 参照の折り返しの番号では切らない (開発用 A061 の取りこぼし)
        "text": "CAUTION\nCap fuel line openings.\n(2) Remove the line, refer to paragraph\n3.12.4.\n(3) Pull the nozzle.",
    }
    assert warnings_for(wrapped, "Pull the nozzle") == ["CAUTION: Cap fuel line openings."]


def test_G4は引いた塊の警告文が無ければ指し_元の文のまま足す():
    carried = cause(
        "詰まり",
        ("m:12:0", 12, "drain the water from"),
        warnings=["WARNING: Diesel fuel is flammable. Do not smoke within 50 feet."],
    )
    assert missing_warnings({"causes": [carried]}, CHUNKS) == []
    lost = cause(
        "詰まり",
        ("m:12:0", 12, "drain the water from"),
        ("m:40:t0", 40, "Fuel filter clogged"),
        warnings=["WARNING: diesel fuel is flammable. do not smoke"],
    )
    missing = missing_warnings({"causes": [lost]}, CHUNKS)
    assert [m["warning"] for m in missing] == ["WARNING: Keep hands away from the fan."]
    assert add_warnings([lost], missing)[0]["warnings"][-1] == "WARNING: Keep hands away from the fan."
