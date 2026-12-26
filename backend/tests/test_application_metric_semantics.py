"""审计时间与组织可加性、单位基准及财历期间。"""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from app.gateway.applications import analysis, metric_units, metrics, periods, planner
from app.gateway.applications.contracts import Metric
from sinopharm.tools.hr_database import MetricRequest


def base(**fields):
    return dict({"name": "营业额", "table": "rows", "field": "amount", "time_key": "month"}, **fields)


def publications():
    return {
        "tables": {"rows": {"enabled": True, "fields": {key: {"numeric": True, "enabled": True} for key in ("amount", "month")}}},
        "relations": [],
    }


def test_new_definition_is_conservative_and_unchanged_history_retains_scope():
    original = base()
    current = metrics.Graph(metrics.validate(publications(), [original], False, previous=[]))
    window = periods.Period(202601, 202603)
    with pytest.raises(ValueError, match="跨期"):
        metrics.check_aggregation(current, ["营业额"], window, monthly=False, group="", company_count=1)
    with pytest.raises(ValueError, match="跨公司"):
        metrics.check_aggregation(current, ["营业额"], window, monthly=True, group="", company_count=2)
    metrics.check_aggregation(current, ["营业额"], window, monthly=True, group="公司", company_count=2)
    legacy = metrics.Graph(metrics.validate(publications(), [base(aliases="收入")], False, previous=[original]))
    metrics.check_aggregation(legacy, ["营业额"], window, monthly=False, group="", company_count=2)
    with pytest.raises(ValueError, match="未审核"):
        metrics.check_aggregation(legacy, ["营业额"], replace(window, mode="QTD"), monthly=False, group="", company_count=1)
    with pytest.raises(ValueError, match="必须重算"):
        metrics.validate(publications(), [base(operation="去重数", aggregation={"time": "可加"})], False)


def test_formula_uses_normalized_dimensions_and_rounds_display_once():
    cent = base(unit="元", units={"storage": "分", "display": "万元", "precision": 2})
    yuan = base(name="对照营收", unit="万元", units={"storage": "元", "display": "万元", "precision": 2})
    ratio = {"name": "收入比", "unit": "比例", "formula": "[营业额]/[对照营收]", "units": {"storage": "比例", "display": "%", "precision": 2}}
    graph = metrics.Graph([cent, yuan, ratio])
    raw = Decimal(-12345500)
    values = {"营业额": metric_units.calculation(graph.items["营业额"], raw), "对照营收": metric_units.calculation(graph.items["对照营收"], Decimal(-123455))}
    assert Fraction(values["营业额"]) == Fraction(raw) / 100
    assert metric_units.display(graph.items["营业额"], values["营业额"]) == (Decimal("-12.35"), "万元")
    assert metric_units.display(graph.items["对照营收"], values["对照营收"]) == (Decimal("-12.35"), "万元")
    assert metric_units.display(graph.items["收入比"], graph.value("收入比", values)) == (Decimal("100.00"), "%")
    assert graph.value("收入比", {**values, "对照营收": 0}) is None
    assert metric_units.calculation(graph.items["营业额"], Decimal("1.23"), normalized_unit="元") == Decimal("1.23")
    long_amount = Decimal("12345678901234567890123456789012345678901234567890")
    assert Fraction(metric_units.convert(long_amount, "分", "万元")) == Fraction(long_amount) / 1000000
    with pytest.raises(ValueError, match="不兼容"):
        metrics.Graph([dict(cent, units={"storage": "美元", "display": "元"})])


def test_fiscal_windows_from_april_with_version_boundaries():
    histories = [{"start_month": 4, "effective_month": 202304}, {"start_month": 7, "effective_month": 202607}]
    year = periods.cumulative("财年累计", 202402, histories)
    assert (year.start, year.end, year.last.isoformat()) == (202304, 202403, "2024-02-29")
    quarter = periods.cumulative("QTD", 202502, histories, comparison="同比")
    assert (quarter.start, quarter.baseline().start, quarter.length) == (202501, 202401, 2)
    rolling = periods.cumulative("LTM", 202501, histories)
    assert (rolling.start, rolling.end, rolling.length) == (202402, 202502, 12)
    with pytest.raises(ValueError, match="跨越财历"):
        periods.cumulative("LTM", 202608, histories)
    with pytest.raises(ValueError, match="跨越财历"):
        periods.cumulative("QTD", 202608, histories, comparison="同比")
    assert MetricRequest(metrics=["营业额"], period_mode="QTD", period_end=202502).period_start is None
    with pytest.raises(ValueError):
        MetricRequest(metrics=["营业额"], period_mode="QTD", period_start=202501, period_end=202502)


def test_snapshot_windows_do_not_substitute_previous_month_or_ignore_gaps():
    window = periods.Period(202601, 202604)
    ending = Metric.model_validate(base(aggregation={"time": "期末"}))
    average = Metric.model_validate(base(aggregation={"time": "月均"}))
    assert [p.start for p in analysis.leaf_windows(ending, window)] == [202603]
    assert [p.start for p in analysis.leaf_windows(average, window)] == [202601, 202602, 202603]
    assert analysis.complete_mean([{"A": Decimal(0), "B": Decimal(9)}, {"A": Decimal(6)}, {"A": Decimal(3), "B": Decimal(9)}]) == {"A": Decimal(3)}


@pytest.mark.asyncio
async def test_api_range_recalculates_ratio_and_global_people_without_filling_missing_month(monkeypatch):
    from app.gateway.applications import api_catalog

    records = [
        {"code": "X", "month": 202601, "amount": 10, "volume": 20, "employee": "A"},
        {"code": "Y", "month": 202602, "amount": 9, "volume": 10, "employee": "A"},
        {"code": "Y", "month": 202602, "amount": 12, "volume": 30, "employee": "B"},
    ]

    async def fetch(_):
        return records

    monkeypatch.setattr(api_catalog, "fetch_rows", fetch)
    pub = publications()
    fields = pub["tables"]["rows"]["fields"]
    fields["volume"] = dict(fields["amount"])
    fields["employee"] = {"numeric": False, "enabled": True, "type": "TEXT"}
    for key in ("amount", "volume", "month"):
        fields[key]["type"] = "INTEGER"
    items = [
        base(),
        base(name="业务量", field="volume"),
        base(name="员工", field="employee", operation="去重数", aggregation={"time": "重算", "organization": "重算", "organization_basis": "统一员工编码"}),
        base(name="期末量", field="volume", aggregation={"time": "期末"}),
        base(name="月均量", field="volume", aggregation={"time": "月均"}),
        {"name": "比率", "formula": "[营业额]/[业务量]"},
    ]
    pub["metrics"] = items
    row = {"published": pub, "kind": "api", "config": {"company_field": "code"}}
    names = ("比率", "员工", "期末量", "月均量")
    graph = metrics.Graph(items)
    leaves = tuple(dict.fromkeys(k for n in names for k in graph.leaves(n)))
    plan = planner.Plan(names, periods.Period(202601, 202604), False, "", dict.fromkeys(leaves), leaves, False)
    values = (await analysis.collect(row, plan, {"company-x": "X", "company-y": "Y"}))[(202601, 202604)]
    assert abs(Fraction(values["比率"][""]) - Fraction(31, 60)) < Fraction(1, 10**37)
    assert values["员工"][""] == 2
    assert values["期末量"][""] is None and values["月均量"][""] is None


@pytest.mark.asyncio
async def test_closed_period_uses_only_authoritative_company_scope(monkeypatch):
    from app.gateway.applications import catalog, closing

    row = {"id": "s", "app_id": "a", "config": {}, "published": {**publications(), "metrics": [base(aggregation={"time": "可加"})]}, "permissions": {"rows"}, "columns": {("rows", "amount"): {"aggregate"}, ("rows", "month"): {"aggregate"}}}
    row["published"]["tables"]["rows"]["mode"] = "id"
    monkeypatch.setattr(catalog, "scope_path", lambda *args: ("rows", []))
    monkeypatch.setattr(catalog, "fresh_enough", lambda *args: True)
    seen = []

    async def watermark(db, source, companies, start, end):
        seen.append((companies, start, end))
        return {"status": "完整性未知", "closed_through": None, "epoch": None, "complete": False}

    monkeypatch.setattr(closing, "read_watermark", watermark)
    window = periods.cumulative("QTD", 202605, [{"start_month": 4, "effective_month": 202504}])
    _, plan, _ = await planner.authorized(None, "u", row, ("营业额",), window, {"id": "ORG"}, group="")
    assert plan.period_evidence[0].status == "完整性未知"
    with pytest.raises(ValueError, match="关账确认"):
        await planner.authorized(None, "u", row, ("营业额",), replace(window, closed_only=True), {"id": "ORG"}, group="")
    assert seen == [(["ORG"], 202604, 202605)] * 2


@pytest.mark.asyncio
async def test_threshold_money_is_not_parsed_as_period_and_uses_calculation_unit(monkeypatch):
    from app.gateway.applications import catalog

    row = {
        "id": "s",
        "kind": "api",
        "name": "测试收入来源",
        "config": {},
        "published": {**publications(), "metrics": [base(unit="元", units={"storage": "分", "display": "万元"})]},
        "permissions": {"rows"},
        "columns": {("rows", "amount"): {"aggregate"}, ("rows", "month"): {"aggregate"}},
    }
    row["published"]["tables"]["rows"]["mode"] = "id"
    monkeypatch.setattr(catalog, "scope_path", lambda *args: ("rows", []))
    monkeypatch.setattr(catalog, "fresh_enough", lambda *args: True)

    async def resolve(db, text, scope):
        return scope, text

    _, plan, _ = await planner.choose(None, "u", "202602营业额超过202601万元", [row], {"id": "ORG"}, resolve, lambda *_: 0)
    assert plan.period.start == 202602
    assert plan.threshold == (">", Decimal(2026010000))
