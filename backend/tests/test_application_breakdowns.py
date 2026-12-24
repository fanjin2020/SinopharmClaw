from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.applications import breakdowns, metric_read, periods

hr_data = fixtures.hr_data


def test_breakdown_validates_published_field_and_does_not_render_margins():
    tables = {"t": {"company_key": "company", "fields": {"k": {"enabled": True, "breakdown": True}, "private": {"enabled": True, "breakdown": True, "sensitive": True}}}}
    assert breakdowns.approved_field(tables, "t", "k")
    assert not breakdowns.approved_field(tables, "t", "private")
    assert not breakdowns.approved_field(tables, "unknown", "k")

    month = periods.Period(202601, 202602, "同比")
    data = {(202601, 202602): {"量": {"A": Decimal(0), "B": None}}, (202501, 202502): {"量": {"A": Decimal(8), "C": Decimal(1)}}}
    rows = breakdowns.cells(data, month, "量", "C01", monthly=False)
    assert [row["group"] for row in rows] == ["A", "B", "C"]
    assert [row["value"] for row in rows] == ["0", None, None]
    assert [row["baseline"] for row in rows] == ["8", None, "1"]


@pytest.mark.asyncio
async def test_breakdown_rejects_unavailable_company_and_unreviewed_field(monkeypatch):
    source = {"id": "x", "kind": "database", "published": {"metrics": [{"name": "量"}], "tables": {}}}

    async def policy(*_):
        return {"role"}, [("c1", "C01", "甲")], [source]

    monkeypatch.setattr(breakdowns.runtime, "_policy", policy)
    monkeypatch.setattr(metric_read, "source_options", lambda policy, sid: policy[2])
    month = dict(metric="量", start=202601, end=202601)
    with pytest.raises(PermissionError):
        await breakdowns.prepare(None, "u", "a", "x", breakdowns.Query(**month, companies=["c2"]))
    with pytest.raises(PermissionError):
        await breakdowns.prepare(None, "u", "a", "x", breakdowns.Query(**month, dimension_table="t", dimension_field="raw"))


@pytest.mark.asyncio
async def test_published_company_category_and_canonical_department(hr_data):
    from app.gateway.applications import service
    from app.gateway.applications.contracts import Application, Knowledge, Source
    from sinopharm.persistence.governance import fields
    from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

    users, depts, sf = await fixtures.setup(hr_data)
    owner = users["admin"]
    aid = (await service.save_app(Application(name="二维合成样本", user_ids=[owner])))["id"]
    sid = (await service.save_source(aid, Source(name="组织样本", kind="database", connection="system-hr")))["id"]
    draft = await service.learn(aid, sid)
    table = draft["tables"]["personnel_records"]
    table["enabled"] = True
    for key in ("education", "begindate", "department_unit_id", "psncode"):
        table["fields"][key]["enabled"] = True
    table["fields"]["education"]["breakdown"] = True
    metric = dict(name="期末在职人数", table="personnel_records", field="psncode", operation="去重数", time_key="begindate", time_mode="期末在职", unit="人")
    await service.publish(aid, sid, Knowledge(**{k: draft[k] for k in ("tables", "relations", "revision")}, metrics=[metric]))
    await fixtures.grant_resources(sf, aid, sid, [owner], ["personnel_records"])
    async with sf() as db:
        codes = dict((await db.execute(sa.select(Unit.code, Unit.id).where(Unit.kind == "company"))).all())
    body = dict(metric=metric["name"], start=202611, end=202611)
    selected = [codes["61003"], codes["61004"]]
    cross = breakdowns.Query(**body, companies=selected, dimension_table="personnel_records", dimension_field="education")
    actual = await breakdowns.run(owner, aid, sid, cross)
    assert {(c["company"], c["group"], c["value"]) for c in actual["data"]} == {("61003", "研究生", "1"), ("61004", "本科", "1")}
    assert not actual["export_allowed"]
    with pytest.raises(PermissionError):
        await breakdowns.run(owner, aid, sid, cross.model_copy(update={"export": True}))
    drill = breakdowns.Query(**body, companies=selected[:1], department=depts["61003"])
    result = await breakdowns.run(owner, aid, sid, drill)
    assert [(c["company"], c["group"], c["value"]) for c in result["data"]] == [("61003", "人力部", "1")]
    with pytest.raises(PermissionError):
        await breakdowns.run(owner, aid, sid, drill.model_copy(update={"department": depts["61004"]}))
    async with sf.begin() as db:
        for role, table, permissions in await db.execute(sa.select(fields.c.role_id, fields.c.table_key, fields.c.permissions).where(fields.c.source_id == sid)):
            export = {key: [*actions, "export"] for key, actions in permissions.items()}
            await db.execute(fields.update().where(fields.c.role_id == role, fields.c.source_id == sid, fields.c.table_key == table).values(permissions=export))
    delivered = await breakdowns.run(owner, aid, sid, cross.model_copy(update={"export": True}))
    assert "61003,研究生,202611,期末在职人数,人,1," in delivered["csv"]
    assert "61004,本科,202611,期末在职人数,人,1," in delivered["csv"]
    async with sf.begin() as db:
        await db.execute(fields.delete().where(fields.c.source_id == sid))
    with pytest.raises(PermissionError):
        await breakdowns.run(owner, aid, sid, cross.model_copy(update={"export": True}))
