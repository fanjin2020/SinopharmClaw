"""仅使用临时库与合成记录核对权限生命周期、指标质量、发布与账务。"""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException, Request
from sqlalchemy.orm import sessionmaker

from app.gateway.applications import catalog, runtime, service
from app.gateway.applications.contracts import Application, Knowledge, Recipients, Source
from app.gateway.applications.targets import check_target
from app.gateway.organization import accounts, billing, releases, result_scope
from app.gateway.organization.controls import revision
from app.gateway.routers import governance, management
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.governance import audit_events, calls, prices, versions
from sinopharm.persistence.organization.administration import usage
from sinopharm.persistence.organization.business import employee_accounts, user_business_roles
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.personnel import personnel_records as people

hr_data = fixtures.hr_data


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [None, False, True])
@pytest.mark.parametrize("change", ["keep", "none", "company", "tree"])
async def test_home_scope_is_explicit(hr_data, state, change):
    users, companies, sf = await fixtures.setup(hr_data)
    uid, cid = users["branch"], companies["61003"]
    g = accounts.grants
    async with sf.begin() as db:
        await db.execute(g.delete().where(g.c.user_id == uid))
        if state is not None:
            await db.execute(g.insert().values(user_id=uid, department_unit_id=cid, include_descendants=state))
        await db.execute(g.insert().values(user_id=uid, department_unit_id=companies["62001"], include_descendants=False))
        rid = await db.scalar(sa.select(employee_accounts.c.record_id).where(employee_accounts.c.user_id == uid))
        assignment = accounts.EmployeeAssignment(record_id=rid, company_id=cid, role_ids=["hr"], app_ids=["hr"], scope_action=change, revision=await revision(db, "user/" + uid))
        await accounts.bind_employee(db, uid, assignment)
        expected = {"keep": state, "none": None, "company": False, "tree": True}[change]
        selected = dict((await db.execute(sa.select(g.c.department_unit_id, g.c.include_descendants).where(g.c.user_id == uid))).all())
        assert selected.get(cid) == expected and selected[companies["62001"]] is False
        assert await db.scalar(sa.select(audit_events.c.id).where(audit_events.c.action == "账号调整"))
        with pytest.raises(HTTPException) as exc:
            await accounts.bind_employee(db, uid, assignment)
        assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_multi_account_migration_preserves_rows_and_refuses_lossy_downgrade(hr_data):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = import_module("sinopharm.persistence.migrations.versions.0064_employee_multi_account")
    users, _, sf = await fixtures.setup(hr_data)

    def exercise(connection):
        def rows():
            return connection.execute(sa.select(employee_accounts).order_by(employee_accounts.c.user_id)).all()

        def schema():
            return sa.inspect(connection)

        before = rows()
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert {tuple(u["column_names"]) for u in schema().get_unique_constraints("employee_accounts")} == {("record_id",), ("psncode",)}
            migration.upgrade()
            assert rows() == before
            assert schema().get_pk_constraint("employee_accounts")["constrained_columns"] == ["user_id"]
            assert {x["referred_table"] for x in schema().get_foreign_keys("employee_accounts")} == {"users", "personnel_records"}
            assert not schema().get_unique_constraints("employee_accounts")
            assert {tuple(x["column_names"]) for x in schema().get_indexes("employee_accounts") if not x["unique"]} >= {("record_id",), ("psncode",)}
            connection.execute(employee_accounts.insert().values(user_id=users["ungranted"], record_id=before[0].record_id, psncode=before[0].psncode))
            shared = rows()
            with pytest.raises(RuntimeError, match="多个账号"):
                migration.downgrade()
            assert rows() == shared

    async with sf.begin() as db:
        await (await db.connection()).run_sync(exercise)


@pytest.mark.asyncio
async def test_same_company_rebind_and_multiple_accounts_are_independent(hr_data):
    from sinopharm.persistence.agents.access_model import agent_account_grants
    from sinopharm.persistence.applications import app_users
    from sinopharm.persistence.user.model import UserRow

    users, org, sf = await fixtures.setup(hr_data)
    first, second = users["branch"], users["ungranted"]
    company = org["61003"]
    async with sf.begin() as db:
        # 复制一条有效主职作为同公司的另一名员工，不改变原员工及任职历史。
        original = (await db.execute(sa.select(people).where(people.c.psncode == "A"))).mappings().one()
        candidate = dict(original, psncode="FIX", psnname="张新")
        del candidate["record_id"]
        record = (await db.execute(people.insert().values(**candidate))).inserted_primary_key[0]
        agent_id = uuid4().hex
        db.add(AgentRow(id=agent_id, user_id=users["admin"], name="shared", config={}))
        await db.flush()
        await db.execute(agent_account_grants.insert().values(agent_id=agent_id, user_id=first))
        await accounts.bind_employee(db, second, accounts.EmployeeAssignment(company_id=company, record_id=record, role_ids=[], app_ids=[], scope_action="none"))
        before = dict((await db.execute(sa.select(UserRow.id, UserRow.token_version))).all())
        rev = await revision(db, "user/" + first)
        change = accounts.EmployeeAssignment(company_id=company, record_id=record, role_ids=["hr"], app_ids=["hr"], revision=rev)
        await accounts.bind_employee(db, first, change)
        assert set(await db.scalars(sa.select(employee_accounts.c.user_id).where(employee_accounts.c.psncode == "FIX"))) == {first, second}
        assert await db.scalar(sa.select(sa.func.count()).select_from(employee_accounts).where(employee_accounts.c.user_id == first)) == 1
        after = dict((await db.execute(sa.select(UserRow.id, UserRow.token_version))).all())
        assert after == {**before, first: before[first] + 1}
        for table in (accounts.grants, app_users, user_business_roles, agent_account_grants):
            assert set(await db.scalars(sa.select(table.c.user_id).where(table.c.user_id.in_([first, second])))) == {first}
        assert await db.scalar(sa.select(employment_ok(first))) and await db.scalar(sa.select(employment_ok(second)))
        event = await db.scalar(sa.select(audit_events.c.changes).where(audit_events.c.action == "员工换绑", audit_events.c.target == first))
        assert event["原任职记录"] == original["record_id"] and event["现任职记录"] == record
        # 旧表单不能覆盖刚完成的纠正。
        with pytest.raises(HTTPException) as conflict:
            await accounts.bind_employee(db, first, change.model_copy(update={"record_id": original["record_id"]}))
        assert conflict.value.status_code == 409


@pytest.mark.asyncio
async def test_cross_company_rebind_resets_grants_and_requires_review(hr_data):
    from sinopharm.persistence.agents.access_model import agent_account_grants
    from sinopharm.persistence.applications import app_users

    users, org, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    async with sf.begin() as db:
        other = await db.scalar(sa.select(people.c.record_id).where(people.c.psncode == "C"))
        aid = uuid4().hex
        db.add(AgentRow(id=aid, name="prior", user_id=users["admin"], config={}))
        await db.flush()
        await db.execute(agent_account_grants.insert().values(agent_id=aid, user_id=uid))
        await db.execute(accounts.grants.insert().values(user_id=uid, department_unit_id=org["61004"], include_descendants=False))
        change = accounts.EmployeeAssignment(company_id=org["62001"], record_id=other, role_ids=[], revision=await revision(db, "user/" + uid))
        with pytest.raises(ValueError, match="重新确认"):
            await accounts.bind_employee(db, uid, change)
        change.scope_action = "company"
        with pytest.raises(ValueError, match="应用"):
            async with db.begin_nested():
                await accounts.bind_employee(db, uid, change)
        change.app_ids = []
        await accounts.bind_employee(db, uid, change)
        assert list(await db.scalars(sa.select(accounts.grants.c.department_unit_id).where(accounts.grants.c.user_id == uid))) == [org["62001"]]
        for table in (app_users, user_business_roles, agent_account_grants):
            assert not await db.scalar(sa.select(table.c.user_id).where(table.c.user_id == uid))


@pytest.mark.asyncio
async def test_change_person_and_expired_job(hr_data):
    users, org, sf = await fixtures.setup(hr_data)
    async with sf.begin() as db:
        uid = users["branch"]
        rid = await db.scalar(sa.select(people.c.record_id).where(people.c.psncode == "C"))
        with pytest.raises(ValueError, match="重新确认"):
            await accounts.bind_employee(db, uid, accounts.EmployeeAssignment(company_id=org["62001"], record_id=rid, role_ids=[]))
        assert await db.scalar(sa.select(employment_ok(uid)))
        await db.execute(people.update().where(people.c.psncode == "A").values(effstatus="无效"))
        assert not await db.scalar(sa.select(employment_ok(uid)))
        assert not await runtime.hr_sources(uid, "hr")


@pytest.mark.asyncio
async def test_detach_discards_all_old_recipients(hr_data, tmp_path):
    users, companies, sf = await fixtures.setup(hr_data)
    owner, uid = users["admin"], users["branch"]
    key = uuid4().hex
    async with sf.begin() as db:
        db.add(AgentRow(id=key, name="team", user_id=owner, config={}))
    body = Application(name="共享系统", agents={key: False}, user_ids=[uid], selections={key: Recipients(user_ids=[uid], company_ids=[companies["61003"]])})
    aid = (await service.save_app(body))["id"]
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'hr.db'}")
    try:
        store = AgentGrantStore(sessionmaker(engine))
        assert store.definition(key, uid)
        await service.save_app(Application(name="共享系统", revision=1), aid)
        assert store.definition(key, uid) is None
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_recheck_report_and_role_removal(hr_data, monkeypatch):
    from app.gateway import services

    users, companies, sf = await fixtures.setup(hr_data)
    uid = users["branch"]

    async def resolve(**kwargs):
        return SimpleNamespace(_application_id="hr", database_capabilities=SimpleNamespace(data_query=True))

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    await result_scope.freeze("run1", "thread", uid, "test", "hr")
    await result_scope.authorize_history("thread", uid, run_id="run1", required=True)
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("thread", uid, run_id="old", required=True)
    async with sf.begin() as db:
        await db.execute(user_business_roles.delete().where(user_business_roles.c.user_id == uid))
    for check in ({}, {"run_id": "run1", "export": True}):
        with pytest.raises(HTTPException) as e:
            await result_scope.authorize_history("thread", uid, **check)
        assert e.value.status_code == 403


@pytest.mark.asyncio
async def test_approval_version_and_effective_permissions(hr_data, monkeypatch):
    users, org, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    key = uuid4().hex
    req = Request({"type": "http", "headers": []})
    req.state.user = SimpleNamespace(id=users["admin"], system_role="admin", disabled=False)
    async with sf.begin() as db:
        row = AgentRow(id=key, user_id=uid, name="sample", config={"skills": ["keep"]}, soul="原指令")
        db.add(row)
        await db.flush()
    async with sf.begin() as db:
        row = await db.get(AgentRow, key)
        await releases.publish(db, row, {"settings": {"description": "测试发布"}, "soul": "新指令"}, draft=True)
        assert row.soul == "原指令"
        version = await db.scalar(sa.select(versions.c.id).where(versions.c.agent_id == key))
        await releases.apply_version(db, row, version)
        assert row.soul == "新指令"
        old = await db.scalar(sa.select(versions.c.id).where(versions.c.status == "历史版本"))
        await releases.apply_version(db, row, old)
        assert row.soul == "原指令" and row.config["skills"] == ["keep"]
    repo = SimpleNamespace(session_factory=sf)
    access = await governance.effective(uid, req, repo)
    assert [v["code"] for v in access["companies"]] == ["HR"]
    assert access["applications"][0]["roles"] == ["人事"]
    monkeypatch.setattr(management, "_require_agents_api_enabled", lambda: None)
    assert all("soul" not in item for item in await management.list_managed_agents(req, repo))


def test_scope_integrity_and_distribution():
    from app.gateway.applications import api_catalog, api_metrics
    from app.gateway.applications.metrics import Metric
    from app.gateway.applications.periods import Period

    fields = {"cat": dict(type="TEXT", numeric=False), "amt": dict(type="INT", numeric=True)}
    row = {"kind": "api", "config": {"company_field": "code", "path": "rows"}, "published": {"tables": {"rows": {"fields": fields}}}}
    records = [dict(code="A", cat="东", amt=1), dict(code="A", cat="东", amt=None), dict(code="A", cat="西", amt=3), dict(code="B", cat="北", amt=100)]
    allowed = api_metrics.restrict(row, {"local": "A"}, records)
    metric = Metric(name="笔数", table="rows", field="amt", operation="记录数")
    assert api_metrics.aggregate(allowed, row, metric, Period(), "分类", ("rows", "cat", None)) == {"东": 2, "西": 1}
    fields["cat"]["minimum"] = 2
    with pytest.raises(PermissionError):
        api_metrics.aggregate(allowed, row, metric, Period(), "分类", ("rows", "cat", None))
    row["_partial_companies"] = {"local"}
    with pytest.raises(ValueError, match="部门授权"):
        api_catalog.translate(row, {"local": "A"})


def test_distinct_null_groups_and_suppression():
    from app.gateway.applications.analysis import statement
    from app.gateway.applications.metrics import Metric
    from app.gateway.applications.periods import Period

    fields = {k: dict(numeric=k in ("v", "ym"), type="INT" if k in ("v", "ym") else "TEXT") for k in ("cid", "v", "category", "person", "ym")}
    pub = {"tables": {"measure": {"enabled": True, "mode": "code", "company_key": "cid", "fields": fields}}, "relations": []}
    row = {"config": {"connection": "test"}, "published": pub}
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("create table measure(cid text,v integer,category text,person text,ym integer)")
        db.exec_driver_sql("insert into measure values ('A',3,'北','p1',202601),('A',null,'南','p2',202601),('A',3,'北','p3',202601),('B',9,'西','p4',202601)")

        def query(op, *, grouped=False, monthly=False):
            m = Metric(name="核对指标", table="measure", field="v", operation=op, time_key="ym" if monthly else "")
            period = Period(202601, 202602) if monthly else Period()
            stmt, _ = statement(row, m, period, "类目" if grouped else "", ("measure", "category", None) if grouped else None, {"org": "A"}, None)
            return db.execute(stmt).all()

        assert query("记录数") == [(3,)] and query("非空数") == [(2,)] and query("去重数") == [(1,)]
        fields["v"]["minimum"] = 3
        row["studio_person_key"] = "person"
        with pytest.raises(ValueError, match="月份"):
            query("合计")
        assert query("合计", monthly=True) == []
        fields["v"]["minimum"] = 2
        assert query("合计", monthly=True) == [(6,)]
        with pytest.raises(PermissionError):
            query("合计", monthly=True, grouped=True)
        del row["studio_person_key"]
        fields["v"]["minimum"] = 1
        db.execute(sa.text("insert into measure values ('A',1,:label,'p1',202601)"), [dict(label=f"公司{i}") for i in range(1001)])
        assert len(query("记录数", grouped=True)) == 1003
    assert not catalog.compatible({"tables": {}, "relations": [dict(left="a", right="b", column="id", target="ref", enabled=True)]}, {"tables": {}, "relations": []})


@pytest.mark.asyncio
async def test_column_acl_and_company_clarification(hr_data):
    users, org, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="统计系统", user_ids=[uid])))["id"]
    sid = (await service.save_source(aid, Source(name="统计库", kind="database", connection="system-hr")))["id"]
    draft = await service.learn(aid, sid)
    table = draft["tables"]["personnel_records"]
    table["enabled"] = True
    table["fields"]["education"].update(enabled=True, label="学历")
    table["fields"]["major"].update(enabled=True, label="专业", sensitive=True)
    await service.publish(
        aid,
        sid,
        Knowledge(
            **{k: draft[k] for k in ("tables", "relations", "revision")},
            metrics=[
                dict(name="学历统计", table="personnel_records", field="education", operation="记录数"),
                dict(name="专业统计", table="personnel_records", field="major", operation="记录数"),
            ],
        ),
    )
    await fixtures.grant_resources(sf, aid, sid, [uid], ["personnel_records"])
    from app.gateway.applications import metric_read
    from sinopharm.tools.hr_database import MetricRequest

    with pytest.raises(PermissionError):
        await metric_read.read(uid, aid, MetricRequest(metrics=["专业统计"]))
    answer = await metric_read.read(uid, aid, MetricRequest(metrics=["学历统计"], group="学历"))
    assert answer["values"][0]["group"] == "研究生" and answer["export_allowed"] is False
    with pytest.raises(PermissionError):
        await metric_read.read(uid, aid, MetricRequest(metrics=["学历统计"], company_code="61004"))
    req = Request({"type": "http", "headers": []})
    req.state.user = SimpleNamespace(id=users["admin"], system_role="admin", disabled=False)
    access = await governance.effective(uid, req, SimpleNamespace(session_factory=sf))
    assert [x["name"] for app in access["applications"] for x in app["metrics"]] == ["学历"]


@pytest.mark.asyncio
async def test_billing_with_call_dedup_and_unknown(hr_data, monkeypatch):
    from sinopharm.persistence import engine
    from sinopharm.persistence import governance as ledger

    users, companies, sf = await fixtures.setup(hr_data)
    monkeypatch.setattr(engine, "get_session_factory", lambda: sf)
    async with sf.begin() as db:
        await db.run_sync(lambda session: usage.create(session.connection(), checkfirst=True))
        await db.execute(prices.insert().values(model="x", month="2025-03", input_rate=10, output_rate=20, cache_rate=1))
        await db.execute(
            usage.insert().values(
                run_id="r",
                user_id=users["branch"],
                company_id=companies["61003"],
                created_at=datetime(2025, 3, 1, tzinfo=UTC),
                model_name="x",
                status="success",
                total_input_tokens=100,
                total_output_tokens=20,
                total_tokens=120,
                llm_call_count=1,
            )
        )
    call = dict(id="key", model="x", run_id="r", input_tokens=100, output_tokens=20, cache_tokens=25)
    await ledger.store_calls([call])
    await ledger.store_calls([call])
    async with sf.begin() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(calls)) == 1
        report = await billing.statement(db, "2025-03")
        assert Decimal(report["total"]) == Decimal("0.001175")
        assert (await billing.close_month(db, "2025-03", "manager"))["closed"]
        await db.execute(usage.insert().values(run_id="unassigned", created_at=datetime(2025, 4, 1, tzinfo=UTC), status="success"))
        assert (await billing.statement(db, "2025-04"))["pending"] == 1
        with pytest.raises(HTTPException):
            await billing.close_month(db, "2025-04", "manager")


def test_production_egress(monkeypatch):
    monkeypatch.setenv("SC_PRODUCTION", "1")
    monkeypatch.setenv("SC_DATA_TARGETS", '{"hr":["example.org:443"]}')
    check_target("hr", dict(url="https://example.org/data"))
    with pytest.raises(ValueError):
        check_target("finance", dict(url="https://example.org/data"))


@pytest.mark.asyncio
async def test_expired_scope_binding_and_impact(hr_data):
    from datetime import date

    from app.gateway.organization.impact import preview
    from sinopharm.persistence.organization.access import department_ids
    from sinopharm.persistence.organization.details import company_details
    from sinopharm.persistence.organization.employment import verified_employee

    users, org, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    async with sf.begin() as db:
        assert await verified_employee(db, uid)
        assert not await verified_employee(db, str(uuid4()))
        result = await preview(db, org["61003"], "", False)
        assert result["accounts"] >= 1 and result["direct"] >= 1
        with pytest.raises(HTTPException):
            await preview(db, org["61003"], "HR", True)
        from sinopharm.persistence.organization.model import OrganizationUnitRow

        org = {node.code: node.id for node in await db.scalars(sa.select(OrganizationUnitRow).where(OrganizationUnitRow.kind == "company"))}
        await db.execute(company_details.update().where(company_details.c.unit_id == org["61003"]).values(descrshort="北区药业", sp_ifc_field02="801234567890ABCDE"))
        scope = [(org["61003"], "61003", "示例公司")]
        for label in ("北区药业", "801234567890ABCDE", "61003"):
            assert (await runtime.resolve_companies(db, label + "合计", scope))[0] == {org["61003"]: "61003"}
        await db.execute(company_details.update().where(company_details.c.unit_id == org["62001"]).values(descrshort="北区药业"))
        assert "不唯一" in (await runtime.resolve_companies(db, "北区药业合计", scope))["answer"]
        grant = accounts.grants
        await db.execute(grant.update().where(grant.c.user_id == uid).values(valid_until=date(2000, 1, 1)))
        assert not list(await db.scalars(department_ids(uid)))
        assert not (await runtime._policy(db, uid, "hr"))[1]


@pytest.mark.asyncio
async def test_source_rotation_preserves_only_compatible_metadata(hr_data, monkeypatch):
    users, org, sf = await fixtures.setup(hr_data)
    aid = (await service.save_app(Application(name="财务系统")))["id"]
    monkeypatch.setattr(service, "get_credentials_cipher", lambda: SimpleNamespace(encrypt_text=lambda value: "密文" + value))
    source = Source(kind="database", name="月度汇总", connection="postgresql", host="db.test", database="test", username="reader", tables=["totals"], secret="first")
    sid = (await service.save_source(aid, source))["id"]
    published = dict(tables={"totals": dict(enabled=True, mode="code", company_key="cid", fields={})}, relations=[], scanned_at=datetime.now(UTC).isoformat())
    async with sf.begin() as db:
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(published=published, draft=published))

    async def discover(row):
        return published if row["secret"] == "密文second" else {"tables": {}}

    monkeypatch.setattr(catalog, "discover", discover)
    source.revision = 1
    source.secret = Source.model_validate({**source.model_dump(), "secret": "second"}).secret
    await service.save_source(aid, source, sid)
    with pytest.raises(ValueError, match="未切换"):
        await service.save_source(aid, Source.model_validate({**source.model_dump(), "secret": "third", "revision": 2}), sid)
    async with sf() as db:
        row = await service.source_row(db, aid, sid)
        assert row["secret"] == "密文second" and row["published"] == published and row["revision"] == 2
        assert catalog.fresh_enough(row)
        assert not catalog.fresh_enough({**row, "published": {**published, "scanned_at": "2000-01-01T00:00:00+00:00"}})


def test_production_registration_and_validation(monkeypatch):
    from app.gateway.routers.auth import _local_registration_enabled

    monkeypatch.setenv("SC_PRODUCTION", "1")
    assert not _local_registration_enabled()
    monkeypatch.setenv("SC_DATA_TARGETS", '{"hr":["db.test:5432"]}')
    with pytest.raises(ValueError, match="加密"):
        check_target("hr", dict(host="db.test", port=5432, tls=False))


def test_release_gate():
    from pathlib import Path
    from runpy import run_path

    verify = run_path(str(Path(__file__).resolve().parents[2] / "deploy" / "verify_release.py"))["verify"]
    services = {name: dict(image=name + "@sha256:" + "1" * 64) for name in ["gateway", "frontend", "nginx", "redis"]}
    services["gateway"]["environment"] = dict(SC_PRODUCTION="1", SC_DATA_TARGETS='{"hr":["db.test:443"]}')
    project = {"services": services, "secrets": {"sc_redis_password": {"file": "/run/example"}}}
    for name in ("gateway", "redis"):
        services[name]["secrets"] = [{"source": "sc_redis_password"}]
    services["gateway"]["entrypoint"] = ["DEER_FLOW_STREAM_BRIDGE_REDIS_URL /run/secrets/sc_redis_password"]
    services["gateway"]["environment"]["DEER_FLOW_STREAM_BRIDGE_REDIS_URL"] = "redis://redis:6379/0"
    services["redis"].update(command=["--aclfile /run/secrets/sc_redis_password"], healthcheck={"test": ["REDISCLI_AUTH redis-cli ping PONG"]})
    services["nginx"]["volumes"] = [{"type": "bind", "target": "/etc/nginx/sc-boundary/production.conf", "read_only": True}]
    for name in services:
        services[name].update(user="1000:1000", cap_drop=["ALL"], security_opt=["no-new-privileges:true"])
    assert not verify(project)
    services["gateway"]["deploy"] = {"replicas": 2}
    assert any("副本" in s for s in verify(project))
    services["gateway"]["environment"]["DEER_FLOW_MULTI_INSTANCE"] = "1"
    assert any("AUTH_JWT_SECRET" in error for error in verify(project))
    services["gateway"]["environment"]["AUTH_JWT_SECRET"] = "synthetic-release-fixture"
    assert not verify(project)
    services["frontend"]["user"] = "0:0"
    services["gateway"]["environment"]["GATEWAY_ENABLE_DOCS"] = "true"
    assert len(verify(project)) == 2
    services["frontend"]["user"] = "1000:1000"
    services["gateway"]["environment"]["GATEWAY_ENABLE_DOCS"] = "false"
    services["gateway"]["image"] = "gateway:latest"
    services["redis"]["privileged"] = True
    services["gateway"]["environment"]["SC_DATA_TARGETS"] = "invalid"
    assert len(verify(project)) == 3


def test_legacy_business_history_migrates_once():
    from importlib import import_module

    from sinopharm.persistence.governance import results

    mark = import_module("sinopharm.persistence.migrations.versions.0061_enterprise_controls").mark_legacy
    with sa.create_engine("sqlite://").begin() as db:
        results.create(db)
        db.exec_driver_sql("create table runs(run_id text, thread_id text, user_id text, assistant_id text, created_at datetime)")
        db.exec_driver_sql("create table agents(id text, name text, user_id text, config text)")
        db.exec_driver_sql("create table application_agents(agent_id text)")
        db.exec_driver_sql("insert into agents values('1','app','owner','{}'), ('2','plain','owner','{}')")
        db.exec_driver_sql("insert into application_agents values('1')")
        for key in ("plain", "app", "assigned-agent-1"):
            db.exec_driver_sql("insert into runs values(?, 't','owner', ?,CURRENT_TIMESTAMP)", (key, key))
        mark(db)
        mark(db)
        assert set(db.scalars(sa.select(results.c.run_id))) == {"app", "assigned-agent-1"}


@pytest.mark.asyncio
async def test_bulk_membership_invalidates_account_form(hr_data):
    users, org, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    async with sf() as db:
        before = await revision(db, "user/" + uid)
    aid = (await service.save_app(Application(name="经营统计", user_ids=[uid])))["id"]
    async with sf() as db:
        assert await revision(db, "user/" + uid) == before + 1
    await service.save_app(Application(name="经营统计", revision=1), aid)
    async with sf() as db:
        assert await revision(db, "user/" + uid) == before + 2
