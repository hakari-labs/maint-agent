from hozen import workorders
from hozen.workorders import WorkOrder

ROW = {"text": "<id> replace fuel filter blocked", "tokens": ["<id>", "replace", "fuel", "filter", "blocked"],
       "entities": [{"start": 1, "end": 2, "type": "Activity/MaintenanceActivity/Replace"},
                    {"start": 2, "end": 4, "type": "PhysicalObject/Other"},
                    {"start": 4, "end": 5, "type": "State/UndesirableState/FailedState"}]}
ORDERS = (workorders._work_order(ROW),
          WorkOrder("fuel filter leaking", ("fuel filter",), ("leaking",), ()),
          WorkOrder("clean fuel filter blocked", ("fuel filter",), ("blocked",), ("clean",)),
          WorkOrder("starter motor dead", ("starter motor",), ("dead",), ("replace",)))


def test_注釈から部品_状態_処置の語を取り出す():
    assert ORDERS[0] == WorkOrder("replace fuel filter blocked", ("fuel filter",), ("blocked",), ("replace",))


def test_部品と状態で絞って件数と多い処置を数える(monkeypatch):
    monkeypatch.setattr(workorders, "load", lambda: ORDERS)
    result = workorders.count_similar("Fuel Filter", "blocked")
    assert result["work_orders"] == 2
    assert {a["action"] for a in result["most_common_actions"]} == {"replace", "clean"}
    assert workorders.count_similar("fuel filter")["work_orders"] == 3


def test_語の重なりの多い順に引き_重ならない記録は返さない(monkeypatch):
    monkeypatch.setattr(workorders, "load", lambda: ORDERS)
    assert workorders.search("blocked fuel filter", k=2) == ["clean fuel filter blocked", "replace fuel filter blocked"]
    assert workorders.search("hydraulic hose") == []
