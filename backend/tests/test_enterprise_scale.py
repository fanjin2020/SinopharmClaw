"""模拟集团组织树、存量待绑定账号分页和工资核对，不依赖线上服务。"""

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.organization.accounts import directory, page_users
from app.gateway.organization.controls import advance_many
from deerflow.persistence.organization.access import department_ids
from deerflow.persistence.organization.access import organization_user_grants as grants
from deerflow.persistence.organization.details import department_details
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.user.model import UserRow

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
    """数据库与完整接口使用同一合成样本。每组含一条空值，另加一条范围外记录。"""
    import json

    from app.gateway.applications import execute

    cfg = dict(company_field="cid", value_field="amt", group_field="region", path="items", total_field="total")
    api = dict(name="经营汇总", kind="api", config=cfg)
    rows = [dict(cid="A", region=f"区{i}", amt=amount) for i in range(size) for amount in (None, 5)]
    rows.append(dict(cid="B", region="不在范围", amt=99))
    payload = execute.api_rows(cfg, json.dumps(dict(items=rows, total=len(rows))))
    scope = {"local": "A"}

    def reply(question):
        return execute.project_api(api, payload, scope, question)

    attrs = {name: dict(numeric=name == "amt") for name in ("cid", "amt", "region")}
    meta = dict(enabled=True, fields=attrs, company_key="cid", mode="code")
    source = dict(config=dict(connection="test"), published=dict(tables=dict(business=meta), relations=[]))
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE business(cid text, region text, amt integer)")
        db.execute(sa.text("INSERT INTO business VALUES(:cid,:region,:amt)"), rows)

        def query(question, column="amt"):
            stmt, *_ = execute.aggregate((source, "business", column, None), question, scope, None)
            return db.execute(stmt).all()

        assert query("记录数") == [(2 * size,)] and f"共 {size * 2} 条" in reply("记录数")
        assert query("非空数") == [(size,)] and f"非空数为 {size}" in reply("非空数")
        assert query("去重数") == [(int(size > 0),)] and f"去重数为 {int(size > 0)}" in reply("去重数")
        expected = {f"区{i}": 2 for i in range(size)}
        assert dict(query("分布", "region")) == expected
        text = reply("分布")
        assert "不在范围" not in text and {k: int(v) for k, v in (line.strip("| ").split(" | ") for line in text.splitlines()[4:])} == expected
        if size:
            assert query("合计") == [(5 * size,)] and f"合计为 {5 * size:,.2f}" in reply("合计")
        else:
            assert query("合计") == [(None,)] and "无有效数值" in reply("合计")
