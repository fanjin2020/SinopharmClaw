"""用临时库核验发布前差异与重映射的权限、版本和写入边界。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException

from app.gateway.applications import catalog, experiences, profile_policy, service, shadow_regression, structure_remap
from app.gateway.applications.contracts import Application, Criterion, Knowledge, Metric
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.governance import audit_events, fields
from sinopharm.persistence.intelligence import cases

pytestmark = pytest.mark.asyncio
hr_data = fixtures.hr_data


@pytest_asyncio.fixture
async def pilot(hr_data, monkeypatch):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="账目试点", user_ids=[uid, users["admin"]])))["id"]
    sid = "ledger-pilot"
    metadata = sa.MetaData()
    ledger = sa.Table("ledger", metadata, sa.Column("company_code", sa.String), sa.Column("month", sa.Integer), sa.Column("amount_old", sa.Numeric(18, 4)), sa.Column("quantity", sa.Integer))
    config = {"connection": "postgresql", "tables": ["ledger"], "keywords": []}
    async with sf.begin() as db:
        await (await db.connection()).run_sync(metadata.create_all)
        await db.execute(ledger.insert(), [dict(company_code="61003", month=202601, amount_old=42, quantity=1), dict(company_code="61004", month=202601, amount_old=800, quantity=2)])
        await db.execute(app_sources.insert().values(name="试点库", app_id=aid, id=sid, kind="database", config=config))
    entered = []

    @asynccontextmanager
    async def local(row):
        entered.append(row["id"])
        async with sf.begin() as db:
            yield await db.connection(), None

    monkeypatch.setattr(catalog, "connection", local)
    draft = await service.learn(aid, sid)
    table = draft["tables"]["ledger"]
    table["enabled"] = True
    for col in ("amount_old", "month", "quantity"):
        table["fields"][col]["enabled"] = True
    table["fields"]["amount_old"].update(label="金额", definition="结算金额")
    await service.publish(
        aid,
        sid,
        Knowledge(
            revision=draft["revision"],
            tables=draft["tables"],
            relations=draft["relations"],
            metrics=[
                Metric(name="基础金额", table="ledger", field="amount_old", time_key="month", unit="元"),
                Metric(name="净额", formula="基础金额 * 2", unit="元"),
                Metric(name="件数", table="ledger", field="quantity", time_key="month", unit="单"),
            ],
        ),
    )
    await fixtures.grant_resources(sf, aid, sid, [uid], ["ledger"])
    case = await experiences.add_case(uid, aid, experiences.Case(question="统计2026年1月净额", expected="84"))
    monkeypatch.setenv("SINOPHARM_SHADOW_PILOTS", sid + ":" + profile_policy.generation_for({"config": config}))
    async with sf() as db:
        row = await service.source_row(db, aid, sid)
    return users, sf, aid, sid, Knowledge(revision=row["revision"], **{k: row["draft"][k] for k in ("tables", "relations", "metrics")}), case["id"], entered


async def test_real_authorized_shadow_read_reuses_one_input_and_fences_confirmation(pilot):
    users, sf, aid, sid, draft, case_id, entered = pilot
    uid = users["branch"]
    before = len(entered)
    assert draft.metrics is not None
    draft.metrics[1].formula = "基础金额 * 3"
    body = shadow_regression.Check(knowledge=draft, case_id=UUID(case_id))
    denied = await shadow_regression.run(users["admin"], aid, sid, body)
    assert denied["status"] == "denied"
    forged = draft.model_copy(update={"shadow_report_id": uuid4()})
    with pytest.raises(HTTPException, match="影子回归"):
        await service.publish(aid, sid, forged, uid=uid)
    result = await shadow_regression.run(uid, aid, sid, body)
    assert (result["status"], result["direction"], result["companies"], len(entered) - before) == ("changed", "up", 1, 1)
    assert not ({"values", "before", "after"} & result.keys())
    async with sf() as db:
        assert await db.scalar(sa.select(cases.c.last_result).where(cases.c.id == case_id)) is None
        audit = (await db.execute(sa.select(audit_events.c.changes).where(audit_events.c.target == result["id"]))).scalar_one()
    assert audit["status"] == "changed" and "values" not in audit

    changed = body.model_copy(deep=True)
    changed.knowledge.metrics[0].filters = [Criterion(field="quantity", value="1")]
    assert (await shadow_regression.run(uid, aid, sid, changed))["status"] in ("denied", "incomparable")
    assert len(entered) - before == 1
    async with sf.begin() as db:
        await db.execute(sa.text("UPDATE ledger SET amount_old = 81 WHERE company_code = '61003'"))
    unchanged = draft.model_copy(deep=True)
    unchanged.metrics[1].formula = "基础金额 * 2"
    match = await shadow_regression.run(uid, aid, sid, shadow_regression.Check(knowledge=unchanged, case_id=UUID(case_id)))
    assert match["status"] == "equal"
    unchanged.metrics[1].formula = "基础金额 / 0"
    missing = await shadow_regression.run(uid, aid, sid, shadow_regression.Check(knowledge=unchanged, case_id=UUID(case_id)))
    assert missing["status"] == "missing"
    draft.shadow_report_id = UUID(result["id"])
    with pytest.raises(HTTPException, match="影子回归") as wrong_uid:
        await service.publish(aid, sid, draft, uid=users["admin"])
    assert wrong_uid.value.status_code == 409
    async with sf.begin() as db:
        permissions = await db.scalar(sa.select(fields.c.permissions).where(fields.c.source_id == sid))
        without_amount = {k: v for k, v in permissions.items() if k != "amount_old"}
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions=without_amount))
    assert (await shadow_regression.run(uid, aid, sid, body))["status"] == "denied"
    with pytest.raises(HTTPException, match="影子回归"):
        await service.publish(aid, sid, draft, uid=uid)
    async with sf.begin() as db:
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions=permissions))
    async with sf.begin() as db:
        await db.execute(audit_events.update().where(audit_events.c.target == result["id"]).values(created_at=datetime.now(UTC) - timedelta(hours=1)))
    with pytest.raises(HTTPException, match="影子回归"):
        await service.publish(aid, sid, draft, uid=uid)
    draft.shadow_report_id = None
    fresh = await shadow_regression.run(uid, aid, sid, body)
    draft.shadow_report_id = UUID(fresh["id"])
    with pytest.raises(HTTPException, match="影子回归"):
        changed.knowledge.shadow_report_id = draft.shadow_report_id
        await service.publish(aid, sid, changed.knowledge, uid=uid)
    assert (await service.publish(aid, sid, draft, uid=uid))["revision"] == draft.revision + 1


async def test_remap_revision_bound_draft_keeps_authorization_and_checks_target_types(pilot):
    users, sf, aid, sid, old, _, _ = pilot
    uid = users["branch"]
    async with sf.begin() as db:
        await db.execute(sa.text("ALTER TABLE ledger RENAME COLUMN amount_old TO amount_new"))
        await db.execute(sa.text("ALTER TABLE ledger ADD COLUMN changed_precision NUMERIC(20, 8)"))
    draft = await service.learn(aid, sid, mode="incremental", revision=old.revision)
    options = await structure_remap.listing(aid, sid, draft["revision"], "ledger")
    assert {(c["replacement"], c["reason"]) for c in options["candidates"]} == {
        ("amount_new", None),
        ("changed_precision", "字段类型或精度不同"),
    }
    body = structure_remap.Patch(revision=draft["revision"], mappings=[dict(table="ledger", previous="amount_old", replacement="amount_new")])
    conflict = body.model_copy(update={"mappings": [*body.mappings, body.mappings[0].model_copy(update={"previous": "month"})]})
    with pytest.raises(ValueError, match="只能选择一次"):
        await structure_remap.run(uid, aid, sid, conflict)
    preview = await structure_remap.run(uid, aid, sid, body)
    assert preview["metrics"] == ["基础金额"] and preview["affected"] == ["净额", "基础金额"]
    assert preview["role_review"][0]["roles"] == [{"role": "测试业务角色", "purposes": ["aggregate", "group"]}]
    async with sf() as db:
        before = await service.source_row(db, aid, sid)
        grants = (await db.execute(sa.select(fields).where(fields.c.source_id == sid))).all()
    assert before["draft"]["tables"]["ledger"]["fields"]["amount_new"].get("definition") is None
    result = await structure_remap.run(uid, aid, sid, body, apply=True, stamp=preview["authorization"]["stamp"])
    target = result["draft"]["tables"]["ledger"]["fields"]["amount_new"]
    assert target["definition"] == "结算金额" and not target["enabled"]
    assert result["draft"]["metrics"][0]["field"] == "amount_new"
    async with sf() as db:
        after = await service.source_row(db, aid, sid)
        assert before["published"] == after["published"]
        assert (await db.execute(sa.select(fields).where(fields.c.source_id == sid))).all() == grants
        assert [m["name"] for m in after["published"]["metrics"]] == ["件数"]
    with pytest.raises(HTTPException) as stale:
        await structure_remap.run(uid, aid, sid, body, apply=True, stamp=preview["authorization"]["stamp"])
    assert stale.value.status_code == 409
