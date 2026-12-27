"""复核已发布联合指标的实算月序列与部门权限。"""

from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
import test_intelligence_suite as intelligence
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.applications import catalog, closing, federation, joint_preview, service
from app.gateway.applications.contracts import Application, Knowledge, Source
from app.gateway.data_sources.grants import AccountGrants, CompanyGrant, save_account_grants
from app.gateway.organization.role_policy import BusinessRole, save_role
from sinopharm.persistence.applications import app_users
from sinopharm.persistence.organization.access import organization_user_grants
from sinopharm.persistence.organization.business import user_business_roles
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.role_scope import assigned_roles
from sinopharm.persistence.user.model import UserRow

hr_data = fixtures.hr_data


@pytest.fixture(autouse=True)
def tolerate_shared_runner_contention(monkeypatch):
    monkeypatch.setattr(joint_preview, "QUERY_TIMEOUT_SECONDS", 90)


@pytest.mark.asyncio
async def test_preview_preserves_months_zero_and_missing_and_rechecks_other_application(hr_data, monkeypatch):
    uid, _, other, api_id, sf, rule, records = await intelligence.prepare(hr_data, monkeypatch)
    # 单独的发布应用没有物理来源，两份输入分别属于两个其他应用。
    aid = (await service.save_app(Application(name="联合发布", user_ids=[uid])))["id"]
    role = str(uuid4())
    async with sf.begin() as db:
        await save_role(db, role, BusinessRole(name="联合试算角色", app_id=aid), create=True)
        await db.execute(user_business_roles.insert().values(user_id=uid, role_id=role))
    rule.roles = [role]
    item = await federation.save(aid, rule)
    with pytest.raises(PermissionError):
        await joint_preview.describe(uid, aid, item["id"])
    await federation.publish(aid, item["id"], item["revision"])
    options = await joint_preview.describe(uid, aid, item["id"])
    assert [company["code"] for company in options["companies"]] == ["61003"]
    query = joint_preview.Preview(company_code="61003", start=202601, end=202612)
    with pytest.raises(PermissionError):
        await joint_preview.read(uid, aid, item["id"], query, require_admin=True)
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == uid).values(system_role="admin"))
    result = await joint_preview.read(uid, aid, item["id"], query, require_admin=True)
    assert [point["month"] for point in result["points"]] == list(range(202601, 202613))
    assert result["points"][0]["month"] == 202601 and result["points"][0]["value"] == "20"
    comparison = query.model_copy(update={"end": 202601, "mode": "同比"})
    compared = (await joint_preview.read(uid, aid, item["id"], comparison))["points"][0]
    assert compared["baseline_month"] == 202501 and compared["baseline_value"] is None and compared["change_pct"] is None
    assert all(point["value"] is None for point in result["points"][1:])
    assert len(result["evidence"]) == 2 and not result["export_allowed"]
    intelligence.assert_orders_hidden(result)
    records[0]["orders"] = 0
    assert (await joint_preview.read(uid, aid, item["id"], query))["points"][0]["value"] is None
    records[0]["orders"] = 4
    async with sf.begin() as db:
        await db.execute(sa.text("update personnel_records set sales = 0 where psncode = 'A'"))
    assert (await joint_preview.read(uid, aid, item["id"], query))["points"][0]["value"] == "0"

    async def epochs(db, sources):
        assert api_id in sources
        return {api_id: (1, 1, True)}

    async def watermark(db, row, companies, start, end):
        assert row["id"] == api_id and companies == ["61003"] and start == end
        return {"complete": start != 202601, "status": "到数", "epoch": "v1"}

    with monkeypatch.context() as late_source:
        late_source.setattr(closing, "studio_epochs", epochs)
        late_source.setattr(closing, "read_watermark", watermark)
        result = await joint_preview.read(uid, aid, item["id"], query)
        assert result["points"][0]["value"] == "0" and result["points"][0]["provisional"]
        assert not result["points"][1].get("provisional")

    collect = federation.collect_joint

    async def revoke(*args, **kwargs):
        answer = await collect(*args, **kwargs)
        async with sf.begin() as db:
            await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
        return answer

    monkeypatch.setattr(federation, "collect_joint", revoke)
    with pytest.raises(PermissionError, match="结果已丢弃"):
        await joint_preview.read(uid, aid, item["id"], query)


@pytest.mark.parametrize(
    "start,end,mode",
    [
        (202600, 202601, "普通"),
        (202612, 202613, "普通"),
        (202605, 202604, "普通"),
        (202601, 202701, "普通"),
        (190001, 190002, "同比"),
    ],
)
def test_month_bounds(start, end, mode):
    with pytest.raises(ValueError, match="年月"):
        joint_preview.Preview(company_code="61003", start=start, end=end, mode=mode)


@pytest.mark.asyncio
async def test_published_department_alignment_uses_canonical_ids_and_current_grants(hr_data, monkeypatch):
    users, departments, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    own, sibling = departments["61003"], str(uuid4())
    async with sf.begin() as db:
        company_id = await db.scalar(sa.select(Unit.company_id).where(Unit.id == own))
        # 两个部门显示名称、编码完全相同，来源使用互不相同的真实业务编码。
        await db.execute(
            sa.insert(Unit).values(
                id=sibling,
                kind="department",
                code="HR",
                name="人力部",
                company_id=company_id,
                parent_id=company_id,
                active=True,
            )
        )
    aid = (await service.save_app(Application(name="部门联合", user_ids=[uid])))["id"]
    sources = {}

    @asynccontextmanager
    async def connection(row):
        async with sources[row["id"]].connect() as db:
            yield db, None

    monkeypatch.setattr(catalog, "connection", connection)
    try:
        source_ids = []
        for index, value in enumerate((30, 3)):
            company_code, own_code, peer_code = f"C{index}", f"OUR{index}", f"PEER{index}"
            sid = (
                await service.save_source(
                    aid,
                    Source(
                        kind="database",
                        name=f"部门台账{index}",
                        connection="mysql",
                        username="reader",
                        secret="test",
                        host="example.invalid",
                        database="ledger",
                        tables=["ledger"],
                        company_map={"61003": company_code},
                    ),
                )
            )["id"]
            source_ids.append(sid)
            engine = sources[sid] = create_async_engine("sqlite+aiosqlite://")
            async with engine.begin() as db:
                await db.exec_driver_sql("create table ledger(company_code text, dept_code text, ym integer, amount integer)")
                await db.exec_driver_sql("insert into ledger values (?, ?, ?, ?)", [(company_code, own_code, 202600 + month, value * month if index == 0 else value) for month in range(1, 13)] + [(company_code, peer_code, 202601, 9000)])
            draft = await service.learn(aid, sid)
            table = draft["tables"]["ledger"]
            table.update(enabled=True, dept_key="dept_code", dept_map={own: own_code, sibling: peer_code})
            for field in table["fields"].values():
                field["enabled"] = True
            await service.publish(
                aid,
                sid,
                Knowledge(
                    **{key: draft[key] for key in ("tables", "relations", "revision")},
                    metrics=[dict(name=f"金额{index}", table="ledger", field="amount", time_key="ym")],
                ),
            )
            await fixtures.grant_resources(sf, aid, sid, [uid], ["ledger"], role_name=f"台账角色{index}")
        async with sf() as db:
            role = (await db.scalars(assigned_roles(uid, aid))).first()
        body = federation.Definition(
            name="部门比值",
            formula="[A]/[B]",
            roles=[role],
            parts=[dict(label=label, app_id=aid, source_id=sid, metric=f"金额{i}") for i, (label, sid) in enumerate(zip("AB", source_ids))],
            department_alignment=dict(company_id=company_id, start=202601, end=202612),
        )
        item = await federation.save(aid, body)
        await federation.publish(aid, item["id"], item["revision"])
        from app.gateway.applications import joint_department
        from sinopharm.persistence.intelligence import joint_rules

        async with sf() as db:
            published = await db.scalar(sa.select(joint_rules.c.published).where(joint_rules.c.id == item["id"]))
            _, _, roster_stamp = await joint_department.directory(db, company_id)
        assert published["department_approval"] == {"roster": roster_stamp, "sources": published["snapshots"]}
        options = await joint_preview.describe(uid, aid, item["id"])
        assert [dep["id"] for dep in options["companies"][0]["departments"]] == [own]
        assert not options["companies"][0]["company_allowed"]
        query = joint_preview.Preview(company_code="61003", department_id=own, start=202601, end=202612)
        result = await joint_preview.read(uid, aid, item["id"], query)
        # 独立核算两份物理台账的逐月汇总和比值，验证完整十二期。
        counts = []
        for engine in sources.values():
            async with engine.connect() as db:
                rows = await db.exec_driver_sql("select ym, sum(amount) from ledger where dept_code like 'OUR%' group by ym order by ym")
                counts.append(dict(rows.all()))
        assert [Decimal(point["value"]) for point in result["points"]] == [Decimal(counts[0][month]) / Decimal(counts[1][month]) for month in range(202601, 202613)]
        assert "9000" not in str(result)
        comparison = query.model_copy(update={"start": 202602, "end": 202602, "mode": "环比"})
        assert (await joint_preview.read(uid, aid, item["id"], comparison))["points"] == [{"month": 202602, "value": "20", "baseline_month": 202601, "baseline_value": "10", "change_pct": "100"}]
        with pytest.raises(PermissionError, match="部门"):
            await joint_preview.read(uid, aid, item["id"], query.model_copy(update={"department_id": sibling}))
        with pytest.raises(ValueError, match="有效期"):
            await joint_preview.read(uid, aid, item["id"], query.model_copy(update={"mode": "同比"}))

        collect = federation.collect_joint

        async def revoke(*args, **kwargs):
            answer = await collect(*args, **kwargs)
            async with sf.begin() as db:
                await db.execute(organization_user_grants.delete().where(organization_user_grants.c.user_id == uid))
            return answer

        monkeypatch.setattr(federation, "collect_joint", revoke)
        with pytest.raises(PermissionError, match="结果已丢弃"):
            await joint_preview.read(uid, aid, item["id"], query)
        monkeypatch.setattr(federation, "collect_joint", collect)
        async with sf.begin() as db:
            await db.execute(sa.update(Unit).where(Unit.id == sibling).values(active=False))
        # 重新授予所选部门后，仅目录变化仍会使曾审核的快照失效。
        await save_account_grants(uid, AccountGrants(grants=[CompanyGrant(company_unit_id=own)]))
        with pytest.raises(ValueError, match="目录"):
            await joint_preview.read(uid, aid, item["id"], query)
    finally:
        for engine in sources.values():
            await engine.dispose()
