import pytest

from app.gateway.applications import disclosure, periods
from app.gateway.applications.contracts import Metric


def metric(**kwargs):
    return Metric(name="测试指标", table="rows", field="amount", time_key="month", **kwargs)


@pytest.mark.parametrize("group,companies,partial", [("类别", 1, False), ("", 2, False), ("公司", 1, True)])
def test_protected_cells_use_full_companies_only(group, companies, partial):
    with pytest.raises(PermissionError):
        disclosure.check_publication(5, metric(), periods.Period(202601, 202602), group, companies, partial=partial)


def test_company_month_is_one_publication_cut_and_unprotected_shape_unchanged():
    month = periods.Period(202601, 202602)
    disclosure.check_publication(5, metric(), month, "", 1)
    disclosure.check_publication(5, metric(), month, "公司", 4)
    disclosure.check_publication(1, metric(), periods.Period(), "类别", 4, partial=True)
    with pytest.raises(ValueError):
        disclosure.check_publication(5, metric(), periods.Period(202601, 202603), "公司", 4)
    with pytest.raises(ValueError):
        disclosure.check_publication(5, metric(), periods.Period(), "公司", 4)


def test_protected_publication_excludes_unreviewed_filters_and_individual_extremes():
    month = periods.Period(202601, 202602)
    with pytest.raises(PermissionError):
        disclosure.check_publication(5, metric(operation="最大值"), month, "公司", 1)
    with pytest.raises(PermissionError):
        disclosure.check_publication(5, metric(filters=[{"field": "kind", "value": "a"}]), month, "公司", 1)


@pytest.mark.asyncio
async def test_legacy_history_preserves_known_ordinary_sources():
    from app.gateway.organization.result_scope import uses_protected_source

    class HistorySources:
        async def execute(self, query):
            sensitive = {"tables": {"t": {"enabled": True, "fields": {"amount": {"enabled": True, "minimum": 3}}}}}
            rows = [("app", "ordinary", {}, {}), ("app", "sensitive", {}, sensitive)]
            allowed = next(iter(query.compile().params.values()))
            return [row for row in rows if row[1] in allowed]

    db = HistorySources()
    assert not await uses_protected_source(db, "app", [("app", "ordinary")], ())
    assert await uses_protected_source(db, "app", [("app", "sensitive")], ())
    assert await uses_protected_source(db, "app", [("app", "missing")], ())
