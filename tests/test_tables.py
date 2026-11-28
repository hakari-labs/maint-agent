from hozen.tables import PageText, cause_remedy, columns, layout, missing_cells, stepped


def L(y, x, t):
    return {"y": y, "x0": x, "x1": x + 6 * len(t), "t": t}


def test_段付きの表は手順ごとに1行で警告は次の手順に付く():
    lines = [
        L(90, 40, "MALFUNCTION"),
        L(100, 90, "TEST OR INSPECTION"),
        L(110, 140, "CORRECTIVE ACTION"),
        L(130, 40, "1. ENGINE FAILS TO START."),
        L(150, 90, "Step 1. Check fuel level."),
        L(170, 140, "Fill fuel tank."),
        L(190, 200, "WARNING"),
        L(205, 110, "Diesel fuel is flammable."),
        L(225, 90, "Step 2. Check fuel filter."),
        L(245, 140, "Replace fuel filter."),
        L(265, 140, "Bleed air."),
    ]
    assert layout(lines) == "stepped"
    rows = stepped(lines)
    assert [(r["test"], r["action"], r["warning"]) for r in rows] == [
        ("Step 1. Check fuel level.", "Fill fuel tank.", ""),
        ("Step 2. Check fuel filter.", "Replace fuel filter. Bleed air.", "WARNING Diesel fuel is flammable."),
    ]
    assert {r["symptom"] for r in rows} == {"1. ENGINE FAILS TO START."}


def test_3列の表は見出しのxで列に割る():
    lines = [
        L(100, 80, "MALFUNCTION"),
        L(100, 240, "TEST OR INSPECTION"),
        L(100, 400, "CORRECTIVE ACTION"),
        L(120, 80, "Lights inoperative"),
        L(120, 231, "1. Check circuit breaker."),
        L(120, 390, "1. Reset breaker."),
        L(150, 231, "2. Check bulbs."),
        L(150, 390, "2. Replace bulbs."),
        L(700, 300, "0008 00-2"),
    ]
    assert layout(lines) == "columns"
    assert [(r["symptom"], r["test"], r["action"]) for r in columns(lines)] == [
        ("Lights inoperative", "1. Check circuit breaker.", "1. Reset breaker."),
        ("Lights inoperative", "2. Check bulbs.", "2. Replace bulbs."),
    ]


def test_原因と処置の2列は見出しの側の段だけを読む():
    lines = [
        L(60, 80, "Cause"),
        L(60, 200, "Remedy"),
        L(80, 100, "VOLTAGE HUNTING"),
        L(100, 20, "External field resistance"),
        L(100, 150, "Adjust resistance"),
        L(111, 20, "in out position"),
        L(130, 20, "Regulator contacts dirty"),
        L(130, 150, "Clean contacts"),
        L(100, 340, "right column prose that is not part of the table"),
    ]
    rows = cause_remedy(lines, width=612)
    assert [(r["symptom"], r["cause"], r["action"]) for r in rows] == [
        ("VOLTAGE HUNTING", "External field resistance in out position", "Adjust resistance"),
        ("VOLTAGE HUNTING", "Regulator contacts dirty", "Clean contacts"),
    ]


def test_照合は頁に無い文字のセルを指す():
    page = PageText("1. ENGINE FAILS\nStep 1. Check fuel level.\nOK\nFill fuel tank.")
    rows = [
        {
            "group": "",
            "symptom": "1. ENGINE FAILS",
            "test": "Step 1. Check fuel level.",
            "cause": "",
            "action": "Replace the injection pump.",
            "warning": "",
        }
    ]
    assert missing_cells(rows, page) == [{"row": 0, "field": "action", "text": "Replace the injection pump."}]


def test_実在の照合は間に挟まる語の数を見る():
    page = PageText("Check the I/O module\nOK\nNot OK\nfor 24VDC at connector")
    assert page.has("Check the I/O module for 24VDC", max_gap=3)
    assert not page.has("Check the I/O module for 24VDC", max_gap=2)
    split = PageText("a pe-\nriod b")
    assert split.has("pe riod", 0) and split.has("period", 0)  # 行末のハイフンで割れた語は両方の形で引ける
