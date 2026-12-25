"""模拟集团组织树、存量待绑定账号分页和工资核对，不依赖线上服务。"""

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.organization.accounts import directory, page_users
from app.gateway.organization.controls import advance_many
from sinopharm.persistence.organization.access import department_ids
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.details import department_details
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.user.model import UserRow

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_thousand_companies_page_filter_and_recursive_dedup(hr_data):
    users, org, sessions = await fixtures.setup(hr_data)
    async with sessions.begin() as db:
        legal = await db.scalar(sa.select(Unit.company_id).where(Unit.id == org["61001"]))
        rows = [dict(id=f"org-{i}", code=str(70000 + i), name=f"分公司{i}", parent_id=org["61001"] if i < 20 else f"org-{i % 20}", kind="department", company_id=legal, active=True) for i in range(1000)]
        await db.execute(sa.insert(Unit.__table__), rows)
        await db.execute(department_details.insert(), [dict(unit_id=r["id"]) for r in rows])
        accounts = [dict(id=f"legacy-{i:05d}", email=f"sample{i}@example.invalid") for i in range(5000)]
        await db.execute(sa.insert(UserRow.__table__), accounts)
        await db.execute(grants.insert(), [dict(user_id=u["id"], department_unit_id=f"org-{i % 1000}", include_descendants=False) for i, u in enumerate(accounts)])
        await db.execute(grants.insert().values(user_id=users["admin"], department_unit_id="org-0", include_descendants=True))
        await advance_many(db, ["user/" + u["id"] for u in accounts])
        scope = list(await db.scalars(department_ids(users["admin"])))
        assert len(scope) == len(set(scope))
        assert {r["id"] for r in rows} <= set(scope)
        assert list(await db.scalars(department_ids(users["branch"]))) == [org["61003"]]

        def page(company, offset):
            return page_users(None, company, offset, 50).subquery().select()

        first = await directory(db, managed=page("", 0))
        next_page = await directory(db, managed=page("", 50))
        assert len(first["accounts"]) == len(next_page["accounts"]) == 50
        assert not set(first["accounts"]) & next_page["accounts"].keys()
        scoped = await directory(db, managed=page("org-999", 0))
        assert len(scoped["accounts"]) == 5
        assert all(item["company_id"] == "org-999" and item["revision"] == 1 for item in scoped["accounts"].values())


@pytest.mark.asyncio
async def test_synthetic_payroll_check(tmp_path):
    from scripts.verify_synthetic_payroll import reconcile

    result = await reconcile(tmp_path, 250)
    assert result["单据数"] == 3250
    assert result["十二月单据数"] == 500
    assert result["差额分"] == 0


@pytest.mark.parametrize("size", [0, 1, 50, 51, 52, 1003])
def test_approved_sql_and_api_have_same_totals(size):
    from app.gateway.applications import analysis, api_metrics
    from app.gateway.applications.metrics import Metric
    from app.gateway.applications.periods import Period

    rows = [dict(cid="A", region=f"区{i}", amt=amount) for i in range(size) for amount in (None, 5)]
    rows.append(dict(cid="B", region="不在范围", amt=99))
    fields = {name: dict(numeric=name == "amt", type="INT" if name == "amt" else "TEXT") for name in ("cid", "amt", "region")}
    table = dict(enabled=True, fields=fields, company_key="cid", mode="code")
    sql = dict(config=dict(connection="test"), published=dict(tables=dict(business=table), relations=[]))
    api = dict(kind="api", config=dict(company_field="cid"), published=dict(tables=dict(rows=table)))
    scope = {"local": "A"}
    records = api_metrics.restrict(api, scope, rows)
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE business(cid text, region text, amt integer)")
        db.execute(sa.text("INSERT INTO business VALUES(:cid,:region,:amt)"), rows)
        for operation in ("记录数", "非空数", "去重数", "合计"):
            metric = Metric(name="核对", table="business", field="amt", operation=operation)
            query, _ = analysis.statement(sql, metric, Period(), "", None, scope, None)
            actual = {"": row[0] for row in db.execute(query)}
            expected = api_metrics.aggregate(records, api, metric, Period(), "", None)
            assert actual == expected
        metric = Metric(name="分布", table="business", field="amt", operation="记录数")
        query, _ = analysis.statement(sql, metric, Period(), "区", ("business", "region", None), scope, None)
        actual = dict(db.execute(query).tuples().all())
        assert actual == api_metrics.aggregate(records, api, metric, Period(), "区", ("rows", "region", None))


def test_protected_sql_and_api_publish_only_groups_with_enough_company_samples():
    from app.gateway.applications import analysis, api_metrics
    from app.gateway.applications.metrics import Metric
    from app.gateway.applications.periods import Period

    # 只发布完整法人单月结果。二月 b 有三条记录但仅一位员工，不能按行数放行。
    fixtures = (("a", "公开类别", 202601, 3), ("b", "公开类别", 202601, 3), ("a", None, 202601, 3), ("b", None, 202601, 1), ("a", "公开类别", 202602, 3), ("b", "公开类别", 202602, 3))
    rows = [dict(cid=company, bucket=bucket, amount=1, month=month, person=str(0 if (company, month) == ("b", 202602) else i)) for company, bucket, month, size in fixtures for i in range(size)]
    fields = {name: dict(numeric=name in {"amount", "month"}, type="INT" if name in {"amount", "month"} else "TEXT") for name in ("cid", "bucket", "amount", "month")}
    fields["amount"].update(sensitive=True, minimum=3)
    table = dict(enabled=True, fields=fields, company_key="cid", mode="code")
    sql = dict(config=dict(connection="test"), published=dict(tables=dict(business=table), relations=[]))
    api = dict(kind="api", config=dict(company_field="cid"), published=dict(tables=dict(rows=table)))
    scope = {"one": "a", "two": "b"}
    records = api_metrics.restrict(api, scope, rows)
    metric = Metric(name="分类合计", table="business", field="amount", operation="合计", time_key="month", time_mode="年月")
    period = Period(202601, 202602)

    fields["person"] = dict(numeric=False, type="TEXT")
    with pytest.raises(ValueError, match="人员去重键"):
        analysis.statement(sql, metric, period, "公司", None, scope, None)
    with pytest.raises(ValueError, match="人员去重键"):
        api_metrics.aggregate(records, api, metric, period, "公司", None)
    sql["studio_person_key"] = api["studio_person_key"] = "person"
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE business(cid text, bucket text, amount integer, month integer, person text)")
        db.execute(sa.text("INSERT INTO business VALUES(:cid,:bucket,:amount,:month,:person)"), rows)
        for group in ("类别", ""):
            with pytest.raises(PermissionError, match="完整法人单元"):
                analysis.statement(sql, metric, period, group, ("business", "bucket", None) if group else None, scope, None)
            with pytest.raises(PermissionError, match="完整法人单元"):
                api_metrics.aggregate(records, api, metric, period, group, ("rows", "bucket", None) if group else None, scope=scope)
        query, _ = analysis.statement(sql, metric, period, "公司", None, scope, None)
        assert dict(db.execute(query).tuples().all()) == api_metrics.aggregate(records, api, metric, period, "公司", None) == {"a": 6, "b": 4}
        later = Period(202602, 202603)
        single = {"two": "b"}
        total, _ = analysis.statement(sql, metric, later, "", None, single, None)
        assert db.execute(total).first() is None
        assert api_metrics.aggregate(api_metrics.restrict(api, single, rows), api, metric, later, "", None, scope=single) == {}
        grouped, _ = analysis.statement(sql, metric, later, "公司", None, scope, None)
        assert dict(db.execute(grouped).tuples().all()) == api_metrics.aggregate(records, api, metric, later, "公司", None) == {"a": 3}
        for invalid, reason in ((Period(), "需要独立的统计月份"), (Period(202601, 202603), "受保护指标请指定月份")):
            with pytest.raises(ValueError, match=reason):
                analysis.statement(sql, metric, invalid, "公司", None, scope, None)
            with pytest.raises(ValueError, match=reason):
                api_metrics.aggregate(records, api, metric, invalid, "公司", None)
