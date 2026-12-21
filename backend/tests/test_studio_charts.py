"""管理图表逐点引用已披露的证据格。"""

from io import BytesIO
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook

from app.gateway.skill_studio.charts import excel, specs
from app.gateway.skill_studio.contracts import Step


def evidence(key, group, kind, value, component=None, unit="元"):
    return dict(
        id=key,
        asset_id="money",
        period="2026-01",
        dimension="公司",
        group=group,
        label="收入",
        kind=kind,
        component=component,
        value=value,
        unit=unit,
        state="value" if value is not None else "unavailable",
    )


def charts(cells, **params):
    return specs(SimpleNamespace(steps=[Step(asset_id="money", version=1, chart="bar", group="公司", **params)]), cells)


def test_pareto_uses_authorized_eligible_cells():
    cells = [
        evidence("total", "", "total", "100"),
        evidence("money-a", "A", "base", "70"),
        evidence("share-a", "A", "share", "70", "cumulative", "%"),
        evidence("money-b", "B", "base", "30"),
        evidence("share-b", "B", "share", "100", "cumulative", "%"),
    ]
    plot = charts(cells, distribution=True)[1]
    assert plot["kind"] == "pareto"
    assert plot["labels"] == ["A", "B"]
    assert plot["series"] == [
        dict(name="收入", values=["70", "30"], ids=["money-a", "money-b"]),
        dict(name="累计占比", values=["70", "100"], ids=["share-a", "share-b"]),
    ]
    assert len(charts(cells, distribution=True, ranking="top", limit=1)) == 1
    assert len(charts(cells[:-1], distribution=True)) == 1
    assert not charts(cells + [evidence("hidden", "C", "base", None)], distribution=True)
    assert len(charts(cells, distribution=False)) == 1


def test_waterfall_excel_uses_signed_evidence_and_handles_crossing_zero():
    cells = [
        evidence("close", "A", "base", "7"),
        evidence("open", "A", "baseline", "10"),
        evidence("qty", "A", "factor", "-15", "quantity"),
        evidence("rate", "A", "factor", "12", "unit"),
    ]
    plot = charts(cells, factor_asset="volume")[1]
    assert plot["kind"] == "waterfall"
    assert plot["offsets"] == ["0", "10", "-5", "0"]
    assert plot["series"][0]["ids"] == ["open", "qty", "rate", "close"]
    raw = BytesIO()
    Workbook().save(raw)
    sheet = load_workbook(BytesIO(excel(raw.getvalue(), [plot])))["图表 1"]
    assert [sheet.cell(row, 2).value for row in range(2, 6)] == [10, -15, 12, 7]
    assert [sheet.cell(row, 8).value for row in range(2, 6)] == ["open", "qty", "rate", "close"]
    assert [sheet.cell(3, col).value for col in range(4, 8)] == [0, 0, 10, -5]
    assert len(sheet._charts) == 1
    assert not sheet._charts[0].visible_cells_only
    cells[3] = evidence("rate", "A", "factor", "11", "unit")
    assert len(charts(cells, factor_asset="volume")) == 1
