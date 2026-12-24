"""组织导入、树查询及历史数据库升级的回归测试。"""

from __future__ import annotations

import asyncio
from datetime import date
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.gateway.auth.models import User
from app.gateway.auth_disabled import AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.routers import organization
from sinopharm.persistence import bootstrap
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.organization.access import organization_user_grants
from sinopharm.persistence.organization.catalog import OrganizationCatalogRepository
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.organization.personnel import personnel_records
from sinopharm.persistence.organization.sql import OrganizationRepository
from sinopharm.persistence.thread_meta.model import ThreadMetaRow
from sinopharm.persistence.user.model import UserRow

PREFIX = "/api/v1/admin/organization"


def _company(code: str, name: str, *, parent: str | None = None, short_code: str | None = None) -> dict:
    return {"spg_org_num": code, "descr": name, "spg_org_parent": parent, "company": short_code, "eff_status": "A"}


def _department(company: str, code: str, name: str, *, parent: str | None = None, status: str = "A", set_id: str = "S01") -> dict:
    return {"spg_org_num": company, "deptid": code, "descr": name, "parent_node_name": parent, "setid": set_id, "eff_status": status}


def _batch() -> dict:
    return {
        "companies": [
            _company("00002", "甲公司", parent="00001", short_code="AAA"),
            _company("00003", "乙公司", parent="00001"),
            _company("00001", "集团示例", parent=" "),
        ],
        "departments": [
            _department("00002", "002", "薪酬组", parent="001"),
            _department("00003", "001", "人事部"),
            _department("00002", "001", "人事部"),
        ],
    }


def _app(repository: OrganizationRepository, *, role: str | None = "admin", auth_source: str = AUTH_SOURCE_SESSION) -> FastAPI:
    app = FastAPI()
    app.include_router(organization.router)
    app.dependency_overrides[organization.get_organization_repository] = lambda: repository
    if role is not None:
        user = User(id=uuid4(), email="test@example.com", system_role=role)

        @app.middleware("http")
        async def set_test_user(request: Request, call_next):
            request.state.user = user
            request.state.auth_source = auth_source
            return await call_next(request)

    return app


@pytest_asyncio.fixture
async def org_repository(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'organization.db'}")

    @sa.event.listens_for(engine.sync_engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        yield OrganizationCatalogRepository(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


async def _units(client: AsyncClient, parent: str | None = None, **page) -> dict:
    if parent is not None:
        page["parent_id"] = parent
    page.setdefault("departments_only", False)
    response = await client.get(f"{PREFIX}/units", params=page)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


@pytest.mark.asyncio
async def test_import_retry_paging_reparent_and_status(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        assert await _units(client) == {"items": [], "next_offset": None}
        batch = _batch()
        responses = await asyncio.gather(*(client.post(f"{PREFIX}/import", json=batch) for _ in range(2)))
        for response in responses:
            assert response.status_code == 200, response.text
            assert response.json() == {"companies": 3, "departments": 3}

        (root,) = (await _units(client))["items"]
        assert root["code"] == "00001"
        assert root["has_children"] is True
        first = await _units(client, root["id"], limit=1)
        assert first["next_offset"] == 1
        second = await _units(client, root["id"], limit=1, offset=first["next_offset"])
        assert second["next_offset"] is None
        by_code = {row["code"]: row for row in first["items"] + second["items"]}
        company_a = by_code["00002"]["id"]
        company_b = by_code["00003"]["id"]
        (dept_a,) = (await _units(client, company_a))["items"]
        (dept_b,) = (await _units(client, company_b))["items"]
        assert dept_a["code"] == dept_b["code"] == "001"
        assert dept_a["id"] != dept_b["id"]
        (team,) = (await _units(client, dept_a["id"]))["items"]
        assert team["company_id"] == company_a

        batch["companies"][0]["spg_org_parent"] = "00003"
        batch["departments"][0].update({"parent_node_name": None, "eff_status": "L", "descr": "薪酬管理组"})
        response = await client.post(f"{PREFIX}/import", json=batch)
        assert response.status_code == 200, response.text
        assert [item["code"] for item in (await _units(client, root["id"]))["items"]] == ["00003"]
        assert company_a in {item["id"] for item in (await _units(client, company_b))["items"]}
        company_children = (await _units(client, company_a))["items"]
        moved_team = next(item for item in company_children if item["code"] == "002")
        assert moved_team["id"] == team["id"]
        assert moved_team["name"] == "薪酬管理组"
        assert moved_team["active"] is False
        assert (await _units(client, dept_a["id"]))["items"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["company_cycle", "department_cycle", "wrong_company", "missing_parent", "duplicate", "unknown_status"])
async def test_invalid_batch_does_not_publish(org_repository, problem):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        batch = _batch()
        assert (await client.post(f"{PREFIX}/import", json=batch)).status_code == 200
        before = await _units(client)
        batch["companies"][2]["descr"] = "不能生效的名称"
        if problem == "company_cycle":
            batch["companies"][2]["spg_org_parent"] = "00002"
        elif problem == "department_cycle":
            batch["departments"][2]["parent_node_name"] = "002"
        elif problem == "wrong_company":
            batch["departments"][0]["company"] = "BBB"
        elif problem == "missing_parent":
            batch["departments"][1]["parent_node_name"] = "002"
        elif problem == "duplicate":
            batch["departments"].append(batch["departments"][0].copy())
        else:
            batch["departments"][0]["eff_status"] = "?"
        response = await client.post(f"{PREFIX}/import", json=batch)
        assert response.status_code == 422, response.text
        assert await _units(client) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "source", "expected"), [(None, AUTH_SOURCE_SESSION, 401), ("user", AUTH_SOURCE_SESSION, 403), ("admin", AUTH_SOURCE_PAT, 403)])
async def test_organization_requires_an_admin_session(org_repository, role, source, expected):
    app = _app(org_repository, role=role, auth_source=source)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(f"{PREFIX}/units")).status_code == expected
        assert (await client.get(f"{PREFIX}/directory", params={"kind": "company"})).status_code == expected
        assert (await client.get(f"{PREFIX}/fields/company")).status_code == expected
        assert (await client.post(f"{PREFIX}/records/company", json=_company("00001", "集团"))).status_code == expected
        assert (await client.post(f"{PREFIX}/import", json=_batch())).status_code == expected


@pytest.mark.asyncio
async def test_source_fields_and_crud_keep_tree_and_details_consistent(org_repository):
    app = _app(org_repository)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        company_path, dept_path = f"{PREFIX}/records/company", f"{PREFIX}/records/department"
        company_fields = {row["name"]: row for row in (await client.get(f"{PREFIX}/fields/company")).json()}
        dept_fields = {row["name"]: row for row in (await client.get(f"{PREFIX}/fields/department")).json()}
        assert (len(company_fields), len(dept_fields)) == (29, 28)
        assert company_fields["descr"]["length"] == 255
        assert dept_fields["descr"]["length"] == 1000
        assert dept_fields["action_type"]["length"] == 1
        assert dept_fields["hps_chrg_ldr_id"]["source_type"] == "NUMBER"

        company = _company("00001", "示例集团", short_code="AAA")
        company.update(id="9007199254740993", descrshort="示例", postal=" ", sp_ifc_field02="TEST-CREDIT", pubts="2026-12-11T13:00:00+08:00")
        created = await client.post(company_path, json=company)
        assert created.status_code == 201, created.text
        company_id = created.json()["id"]
        company_url = f"{company_path}/{company_id}"
        detail = await client.get(company_url)
        assert detail.headers["cache-control"] == "private, no-store"
        fields = detail.json()["fields"]
        assert fields.keys() == company_fields.keys()
        assert fields["id"] == "9007199254740993"
        assert fields["postal"] == " "
        assert fields["pubts"] == "2026-12-11T13:00:00+08:00"
        assert fields["sp_ifc_field02"] == "TEST-CREDIT"
        assert (await client.post(company_path, json=company)).status_code == 409
        assert (await client.patch(company_url, json={"spg_org_num": "00020"})).status_code == 409
        assert (await client.patch(company_url, json={"spg_org_parent": "00001"})).status_code == 422
        assert (await client.patch(company_url, json={"descr": "中" * 256})).status_code == 422
        assert (await client.post(company_path, json=_company("00002", "无法挂接", parent="00009"))).status_code == 422

        department = _department("00001", "001", "综合管理部")
        department.update(company="AAA", hps_chrg_ldr_id="900719925474099312345.5", action_type="U", manager_id="M0001")
        created = await client.post(dept_path, json=department)
        assert created.status_code == 201, created.text
        dept_id = created.json()["id"]
        dept_url = f"{dept_path}/{dept_id}"
        assert (await client.post(dept_path, json=_department("00001", "007", "未知上级", parent="008"))).status_code == 422
        team = await client.post(dept_path, json=_department("00001", "002", "行政组", parent="001"))
        assert team.status_code == 201, team.text
        team_url = f"{dept_path}/{team.json()['id']}"
        assert (await client.patch(dept_url, json={"parent_node_name": "002"})).status_code == 422
        assert (await client.patch(dept_url, json={"action_type": "UP"})).status_code == 422
        assert (await client.patch(dept_url, json={"company": "ZZZ"})).status_code == 422
        changed = await client.patch(company_url, json={"company": "BBB", "descr": "集团新名称"})
        assert changed.status_code == 200 and changed.json()["fields"]["descr"] == "集团新名称"
        dept_detail = (await client.get(dept_url)).json()["fields"]
        assert dept_detail.keys() == dept_fields.keys()
        assert dept_detail["company"] == "BBB"
        assert dept_detail["hps_chrg_ldr_id"] == "900719925474099312345.5"
        moved = await client.patch(team_url, json={"parent_node_name": None, "eff_status": "L"})
        assert moved.status_code == 200 and moved.json()["fields"]["eff_status"] == "L"
        assert {item["code"] for item in (await _units(client, company_id))["items"]} == {"001", "002"}
        assert (await client.delete(company_url)).status_code == 409
        assert (await client.delete(team_url)).status_code == 204
        assert (await client.get(team_url)).status_code == 404
        assert (await client.delete(dept_url)).status_code == 204
        assert (await client.delete(company_url)).status_code == 204
        assert (await _units(client))["items"] == []


@pytest.mark.asyncio
async def test_incremental_import_checks_retained_company_code_before_writing(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        batch = _batch()
        assert (await client.post(f"{PREFIX}/import", json=batch)).status_code == 200
        before = await _units(client)
        del batch["companies"][0]["company"]
        batch["companies"][2]["descr"] = "未通过校验的名称"
        batch["departments"][0]["company"] = "BBB"
        assert (await client.post(f"{PREFIX}/import", json=batch)).status_code == 422
        assert await _units(client) == before
        batch["departments"][0]["company"] = "AAA"
        assert (await client.post(f"{PREFIX}/import", json=batch)).status_code == 200


@pytest.mark.asyncio
async def test_incomplete_import_preserves_source_attributes(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        batch = _batch()
        batch["companies"][0].update(spg_reg_addr="模拟地址", sp_ifc_field02="TEST-SOURCE")
        batch["departments"][0]["descr100"] = "来源时间文本"
        assert (await client.post(f"{PREFIX}/import", json=batch)).status_code == 200
        assert (await client.post(f"{PREFIX}/import", json=_batch())).status_code == 200
        directory = f"{PREFIX}/directory"
        row = (await client.get(directory, params={"kind": "company", "q": "00002"})).json()["items"][0]
        company = (await client.get(f"{PREFIX}/records/company/{row['id']}")).json()["fields"]
        assert company["spg_reg_addr"] == "模拟地址"
        assert company["sp_ifc_field02"] == "TEST-SOURCE"
        row = next(item for item in (await client.get(directory, params={"kind": "department", "q": "002"})).json()["items"] if item["code"] == "002")
        dept = (await client.get(f"{PREFIX}/records/department/{row['id']}")).json()["fields"]
        assert dept["descr100"] == "来源时间文本"


@pytest.mark.asyncio
async def test_directory_searches_and_paginates_companies_and_departments(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        imported = await client.post(f"{PREFIX}/import", json=_batch())
        assert imported.status_code == 200, imported.text

        path = f"{PREFIX}/directory"
        first = await client.get(path, params={"kind": "company", "limit": 2})
        assert first.status_code == 200
        assert first.headers["cache-control"] == "private, no-store"
        assert first.json()["next_offset"] == 2
        second = (await client.get(path, params={"kind": "company", "limit": 2, "offset": 2})).json()
        assert second["next_offset"] is None
        assert {row["code"] for row in first.json()["items"] + second["items"]} == {"00001", "00002", "00003"}

        company = (await client.get(path, params={"kind": "company", "q": "00002"})).json()["items"][0]
        assert company["parent_name"] == "集团示例"
        departments = (await client.get(path, params={"kind": "department", "q": "甲公司"})).json()["items"]
        assert {row["name"] for row in departments} == {"人事部", "薪酬组"}
        assert all(row["company_name"] == "甲公司" for row in departments)
        assert next(row["parent_name"] for row in departments if row["code"] == "002") == "人事部"
        assert (await client.get(path, params={"kind": "department", "q": "%"})).json()["items"] == []


@pytest.mark.asyncio
async def test_personnel_history_keeps_organization_links(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        assert (await client.post(f"{PREFIX}/import", json=_batch())).status_code == 200
        companies = (await client.get(f"{PREFIX}/directory", params={"kind": "company", "q": "00003"})).json()["items"]
        departments = (await client.get(f"{PREFIX}/directory", params={"kind": "department", "q": "乙公司"})).json()["items"]
        company_id = companies[0]["id"]
        department_id = departments[0]["id"]
        person = {"psncode": "C001", "company_unit_id": company_id, "department_unit_id": department_id}
        async with org_repository.write() as catalog:
            await catalog.session.execute(sa.insert(personnel_records), [{**person, "begindate": date(2025, 1, 1)}, {**person, "begindate": date(2026, 1, 1)}])
        response = await client.delete(f"{PREFIX}/records/department/{department_id}")
        assert response.status_code == 409
        assert (await client.get(f"{PREFIX}/records/department/{department_id}")).status_code == 200
        async with org_repository.write() as catalog:
            query = sa.select(sa.func.count()).select_from(personnel_records).where(personnel_records.c.psncode == "C001")
            assert await catalog.session.scalar(query) == 2


@pytest.mark.asyncio
async def test_organization_grants_store_user_and_department_identity(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        assert (await client.post(f"{PREFIX}/import", json=_batch())).status_code == 200
        companies = (await client.get(f"{PREFIX}/directory", params={"kind": "department"})).json()["items"]
        by_code = {company["code"]: company["id"] for company in companies}
    first, second = str(uuid4()), str(uuid4())
    async with org_repository.write() as catalog:
        await catalog.session.execute(sa.insert(UserRow.__table__), [{"id": first, "email": "group@example.com"}, {"id": second, "email": "company@example.com"}])
        await catalog.session.execute(sa.insert(organization_user_grants), {"user_id": first, "department_unit_id": by_code["001"], "include_descendants": True})
        await catalog.session.execute(sa.insert(organization_user_grants), {"user_id": second, "department_unit_id": by_code["002"]})
    async with org_repository.write() as catalog:
        query = sa.select(organization_user_grants)
        assert set((await catalog.session.execute(query)).tuples()) == {(first, by_code["001"], True, None), (second, by_code["002"], False, None)}
        await catalog.session.execute(sa.delete(UserRow).where(UserRow.id == first))
        assert (await catalog.session.execute(query)).one() == (second, by_code["002"], False, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("partially_migrated", [False, True])
async def test_upgrade_existing_database_preserves_user_and_thread(tmp_path, partially_migrated):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'existing.db'}")
    config = bootstrap._get_alembic_config(engine)
    try:
        await asyncio.to_thread(bootstrap._upgrade, config, "0048_extension_execution_leases")
        async with engine.begin() as connection:
            assert not await connection.run_sync(lambda conn: sa.inspect(conn).has_table("organization_units"))
            await connection.execute(sa.insert(UserRow.__table__), {"id": "existing", "email": "old@example.com", "system_role": "admin"})
            await connection.execute(sa.insert(ThreadMetaRow.__table__), {"thread_id": "thread-old", "user_id": "existing"})
            if partially_migrated:
                await connection.run_sync(OrganizationUnitRow.__table__.create)
                await connection.execute(sa.text("DROP INDEX ix_organization_units_parent_id"))
                await connection.execute(
                    sa.insert(AgentRow.__table__),
                    {"id": "agent-old", "user_id": "existing", "name": "hr", "config": {"database_source_ids": ["system-hr"]}},
                )

        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        async with engine.connect() as connection:
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("organization_units"))
            indexes = await connection.run_sync(lambda conn: sa.inspect(conn).get_indexes("organization_units"))
            assert any(index["name"] == "ix_organization_units_parent_id" for index in indexes)
            assert any(index["name"] == "ix_organization_units_kind_code" and index["column_names"] == ["kind", "code"] for index in indexes)
            personnel_indexes = await connection.run_sync(lambda conn: sa.inspect(conn).get_indexes("personnel_records"))
            assert any(index["name"] == "ix_personnel_records_movement_date" and index["column_names"] == ["ismainjob", "trnsevent", "begindate"] for index in personnel_indexes)
            assert (await connection.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one() == "0078_application_governance"
            assert await connection.scalar(sa.text("SELECT count(*) FROM employees")) == 0
            assert not await connection.run_sync(lambda conn: sa.inspect(conn).get_unique_constraints("employee_accounts"))
            lookup = await connection.run_sync(lambda conn: sa.inspect(conn).get_indexes("employee_accounts"))
            assert {index["name"] for index in lookup if not index["unique"]} >= {"ix_employee_accounts_record_id", "ix_employee_accounts_psncode"}
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("sc_joint_rules"))
            assert "valid_until" in await connection.run_sync(lambda conn: {col["name"] for col in sa.inspect(conn).get_columns("organization_user_grants")})
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("hr_database_sources"))
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("hr_system_database_sources"))
            registration = await connection.scalar(sa.text("SELECT id FROM hr_system_database_sources"))
            assert registration == ("system-hr" if partially_migrated else None)
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("personnel_records"))
            assert await connection.run_sync(lambda conn: sa.inspect(conn).has_table("organization_user_grants"))
            assert (await connection.execute(sa.text("SELECT email FROM users WHERE id='existing'"))).scalar_one() == "old@example.com"
            assert (await connection.execute(sa.text("SELECT user_id FROM threads_meta WHERE thread_id='thread-old'"))).scalar_one() == "existing"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_upgrade_0049_populates_source_tables_from_old_tree(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old-tree.db'}")
    root, company, dept, team = (str(uuid4()) for _ in range(4))
    try:
        await asyncio.to_thread(bootstrap._upgrade, bootstrap._get_alembic_config(engine), "0049_organization_units")
        async with engine.begin() as connection:
            await connection.execute(
                sa.insert(OrganizationUnitRow.__table__),
                [
                    dict(id=root, kind="company", code="00001", name="老集团", parent_id=None, company_id=None, set_id=None, active=True),
                    dict(id=company, kind="company", code="00002", name="老公司", parent_id=root, company_id=None, set_id=None, active=False),
                    dict(id=dept, kind="department", code="001", name="老部门", parent_id=company, company_id=company, set_id="S01", active=True),
                    dict(id=team, kind="department", code="002", name="老小组", parent_id=dept, company_id=company, set_id="S01", active=True),
                ],
            )
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        repo = OrganizationCatalogRepository(async_sessionmaker(engine, expire_on_commit=False))
        org = await repo.record("company", company)
        department = await repo.record("department", team)
        assert org["spg_org_parent"] == "00001" and org["eff_status"] == "L" and org["company"] is None
        assert department["spg_org_num"] == "00002" and department["parent_node_name"] == "001" and department["manager_id"] is None
        async with engine.connect() as connection:
            for table in ("organization_company_details", "organization_department_details"):
                rows = await connection.execute(sa.text(f"SELECT count(*) FROM {table}"))
                assert rows.scalar_one() == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_organization_writes_are_private_and_audited(org_repository):
    from sinopharm.persistence.governance import audit_events

    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        responses = [await client.post(PREFIX + "/import", json=_batch())]
        created = await client.post(PREFIX + "/records/company", json=_company("00025", "仅测试单位"))
        responses.append(created)
        path = PREFIX + "/records/company/" + created.json()["id"]
        responses.extend([await client.patch(path, json={"descr": "更名测试单位"}), await client.delete(path)])
        assert [r.status_code for r in responses] == [200, 201, 200, 204]
        invalid = await client.post(PREFIX + "/import", json={"companies": "不得回显的原始内容"})
        assert invalid.status_code == 422
        assert "不得回显的原始内容" not in invalid.text
        for response in [*responses, invalid, await client.get(path), await client.get(PREFIX + "/fields/company")]:
            assert response.headers.get("cache-control") == "private, no-store"
    async with org_repository.write() as catalog:
        rows = (await catalog.session.execute(sa.select(audit_events))).mappings().all()
    assert sorted(row["action"] for row in rows) == sorted(["导入组织", "新增组织", "修改组织", "删除组织"])
    assert len({row["actor"] for row in rows}) == 1
    assert rows[0]["actor"] not in ("system", "None", "")
    batch = next(row for row in rows if row["action"] == "导入组织")
    assert batch["changes"] == {"company_count": 3, "department_count": 3}
    assert all(row["target"] == created.json()["id"] for row in rows if row["action"] != "导入组织")
    assert "测试单位" not in str(rows)


@pytest.mark.asyncio
async def test_organization_audit_failure_rolls_back(org_repository, monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("审计存储不可用")

    monkeypatch.setattr("app.gateway.organization.maintenance.audit", fail)
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository), raise_app_exceptions=False), base_url="http://test") as client:
        response = await client.post(PREFIX + "/records/company", json=_company("00025", "回滚测试"))
        assert response.status_code == 500
        assert (await _units(client))["items"] == []


@pytest.mark.asyncio
async def test_department_only_tree_and_cross_company_scope(org_repository):
    """法人从属与组织挂接相反时，管理目录、普通查询和授权均以部门边为准。"""
    from sinopharm.persistence.organization.access import department_ids

    batch = _batch()
    batch["departments"] = [
        dict(_department("00001", "10", "集团"), spg_dept_class="公司"),
        dict(_department("00002", "20", "区域公司", parent="10"), spg_dept_class="公司"),
        dict(_department("00003", "30", "平级公司", parent="10"), spg_dept_class="公司"),
        dict(_department("00002", "21", "区域本部", parent="20"), spg_dept_class="公司本部"),
        _department("00002", "22", "人事部", parent="21"),
    ]
    batch["companies"][1]["spg_org_parent"] = "00002"
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        response = await client.post(f"{PREFIX}/import", json=batch)
        assert response.status_code == 200, response.text
        (root,) = (await _units(client, departments_only=True))["items"]
        assert root["code"] == "10" and root["parent_id"] is None and root["kind"] == "department"
        nodes = {item["code"]: item for item in (await _units(client, root["id"], departments_only=True))["items"]}
        assert set(nodes) == {"20", "30"}
        region = nodes["20"]
        assert not (await _units(client, region["company_id"], departments_only=True))["items"]
        node_path = f"{PREFIX}/records/department/{region['id']}"
        assert (await client.patch(node_path, json={"descr": "区域公司新名称"})).status_code == 200
        result = await client.get(f"{PREFIX}/directory", params={"kind": "company", "department_id": region["id"]})
        assert [item["code"] for item in result.json()["items"]] == ["00002"]
        bad = _department("00003", "31", "跨公司误挂", parent="21")
        assert (await client.post(f"{PREFIX}/records/department", json=bad)).status_code == 422
    uid = str(uuid4())
    async with org_repository.write() as catalog:
        db = catalog.session
        await db.execute(sa.insert(UserRow.__table__).values(id=uid, email="regional@example.com"))
        await db.execute(organization_user_grants.insert().values(user_id=uid, department_unit_id=region["id"]))
        assert set(await db.scalars(department_ids(uid))) == {region["id"]}
        await db.execute(organization_user_grants.update().values(include_descendants=True))
        expanded = set(await db.scalars(department_ids(uid)))
        assert len(expanded) == 3 and nodes["30"]["id"] not in expanded


async def _employee_form(client):
    batch = _batch()
    batch["departments"].append(_department("00003", "007", "停用部门", status="L"))
    assert (await client.post(PREFIX + "/import", json=batch)).status_code == 200
    response = await client.get(PREFIX + "/employee-departments")
    assert response.status_code == 200, response.text
    departments = response.json()
    assert len(departments) == 4
    unit = next(item for item in departments if item["code"] == "002")
    assert unit["company_name"] == "甲公司" and unit["company_code"] == "00002"
    return {
        "employee_no": " 0009 ",
        "name": " 林小云 ",
        "company_id": unit["company_id"],
        "department_id": unit["id"],
        "position": "统计员",
        "mobile": "13800138000",
        "email": "employee@example.com",
    }, departments


EMPLOYEES = PREFIX + "/employees"


@pytest.mark.asyncio
async def test_employee_directory_crud_is_independent_of_onboarding(org_repository):
    from sinopharm.persistence.governance import audit_events
    from sinopharm.persistence.organization.business import employee_accounts

    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        form, departments = await _employee_form(client)
        assert (await client.get(EMPLOYEES)).json() == {"items": [], "next_offset": None}
        created = await client.post(EMPLOYEES, json=form)
        assert created.status_code == 201, created.text
        assert created.headers["cache-control"] == "private, no-store"
        row = created.json()
        url = EMPLOYEES + "/" + row["id"]
        assert row == {**form, "id": row["id"], "name": "林小云", "employee_no": "0009", "revision": 1, "company_name": "甲公司", "company_code": "00002", "department_name": "薪酬组", "department_code": "002"}
        assert (await client.get(url)).json() == row
        assert (await client.post(EMPLOYEES, json={**form, "employee_no": "0009"})).status_code == 409
        assert (await client.delete(PREFIX + "/records/department/" + form["department_id"])).status_code == 409
        other = next(unit for unit in departments if unit["company_code"] == "00003" and unit["active"])
        changes = {**form, "company_id": other["company_id"], "department_id": other["id"], "revision": 1, "mobile": "", "email": None}
        updated = await client.put(url, json=changes)
        assert updated.status_code == 200, updated.text
        assert updated.json()["company_name"] == "乙公司"
        assert updated.json()["revision"] == 2 and updated.json()["mobile"] is None
        assert (await client.put(url, json=changes)).status_code == 409
        assert (await client.delete(url, params={"revision": 1})).status_code == 409
        async with org_repository.write() as tx:
            for table in [personnel_records, employee_accounts]:
                assert await tx.session.scalar(sa.select(sa.func.count()).select_from(table)) == 0

        deleted = await client.delete(url, params={"revision": 2})
        assert deleted.status_code == 204 and deleted.headers["cache-control"] == "private, no-store"
        assert (await client.get(url)).status_code == 404
        assert (await client.get(EMPLOYEES)).json()["items"] == []
        assert (await client.delete(PREFIX + "/records/department/" + form["department_id"])).status_code == 204

    async with org_repository.write() as tx:
        logs = (await tx.session.execute(sa.select(audit_events).where(audit_events.c.target == row["id"]))).mappings().all()
    assert sorted(log["action"] for log in logs) == sorted(["新增员工", "修改员工", "删除员工"])
    assert not any(part in str(logs) for part in ["林小云", form["mobile"], form["email"]])


@pytest.mark.asyncio
async def test_employees_reject_invalid_fields_and_mismatched_companies(org_repository):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        form, departments = await _employee_form(client)
        inactive = next(unit for unit in departments if not unit["active"])
        for invalid in [
            {"company_id": inactive["company_id"]},
            {"department_id": inactive["id"], "company_id": inactive["company_id"]},
            {"department_id": form["company_id"]},
            {"department_id": str(uuid4())},
            {"employee_no": " "},
            {"name": ""},
            {"email": "无效地址"},
            {"mobile": "123"},
            {"psncode": "不写入人力任职记录"},
        ]:
            response = await client.post(EMPLOYEES, json={**form, **invalid})
            assert response.status_code == 422, response.text
            assert response.headers["cache-control"] == "private, no-store"
            assert form["mobile"] not in response.text and form["email"] not in response.text
        assert (await client.get(EMPLOYEES)).json()["items"] == []


@pytest.mark.asyncio
async def test_employee_search_paging_and_write_rollback(org_repository, monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("审计存储不可用")

    async with AsyncClient(transport=ASGITransport(app=_app(org_repository), raise_app_exceptions=False), base_url="http://test") as client:
        form, departments = await _employee_form(client)
        with monkeypatch.context() as patch:
            patch.setattr("app.gateway.organization.employees.audit", fail)
            assert (await client.post(EMPLOYEES, json=form)).status_code == 500
        assert (await client.post(EMPLOYEES, json=form)).status_code == 201
        second = await client.post(EMPLOYEES, json={**form, "employee_no": "0010", "name": "齐安", "position": None})
        assert second.status_code == 201
        assert (await client.put(EMPLOYEES + "/" + second.json()["id"], json={**form, "revision": 1})).status_code == 409
        for q in ["0009", "统计", "小云"]:
            result = await client.get(EMPLOYEES, params={"q": q})
            assert [item["employee_no"] for item in result.json()["items"]] == ["0009"]
        for args in [{"q": "%"}, {"department_id": next(d["id"] for d in departments if d["id"] != form["department_id"])}, {"company_id": str(uuid4())}]:
            assert not (await client.get(EMPLOYEES, params=args)).json()["items"]
        first = (await client.get(EMPLOYEES, params={"limit": 1, "company_id": form["company_id"]})).json()
        assert first["next_offset"] == 1 and first["items"][0]["employee_no"] == "0009"
        last = (await client.get(EMPLOYEES, params={"limit": 1, "offset": 1})).json()
        assert last == {"items": [second.json()], "next_offset": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "source", "status"), [(None, AUTH_SOURCE_SESSION, 401), ("user", AUTH_SOURCE_SESSION, 403), ("regional_admin", AUTH_SOURCE_SESSION, 403), ("admin", AUTH_SOURCE_PAT, 403)])
async def test_employee_management_requires_system_admin_session(org_repository, role, source, status):
    async with AsyncClient(transport=ASGITransport(app=_app(org_repository, role=role, auth_source=source)), base_url="http://test") as client:
        url = EMPLOYEES + "/" + str(uuid4())
        for response in [
            await client.get(PREFIX + "/employee-departments"),
            await client.get(EMPLOYEES),
            await client.get(url),
            await client.post(EMPLOYEES, json={}),
            await client.put(url, json={}),
            await client.delete(url, params={"revision": 1}),
        ]:
            assert response.status_code == status


@pytest.mark.asyncio
async def test_matching_employee_numbers_never_change_onboarding_or_bindings(org_repository):
    """独立名册与人力任职表即使有同名工号，也分别维护。"""
    from app.gateway.organization.accounts import active_employees
    from sinopharm.persistence.organization.business import employee_accounts

    async with AsyncClient(transport=ASGITransport(app=_app(org_repository)), base_url="http://test") as client:
        form, _ = await _employee_form(client)
        employee_no = form["employee_no"].strip()
        binding = dict(user_id=str(uuid4()), record_id=77, psncode=employee_no)
        async with org_repository.write() as tx:
            await tx.session.execute(sa.insert(UserRow.__table__), {"id": binding["user_id"], "email": "bound@example.com", "system_role": "user"})
            await tx.session.execute(
                personnel_records.insert().values(
                    record_id=77,
                    psncode=employee_no,
                    psnname="原主职人员",
                    begindate=date(2020, 1, 1),
                    company_unit_id=form["company_id"],
                    department_unit_id=form["department_id"],
                    ismainjob="主职",
                    effstatus="有效",
                )
            )
            await tx.session.execute(employee_accounts.insert().values(**binding))

        async def check_original():
            async with org_repository.write() as tx:
                candidates = (await tx.session.execute(active_employees(form["department_id"]))).mappings().all()
                assert [(row["psncode"], row["psnname"]) for row in candidates] == [(employee_no, "原主职人员")]
                assert (await tx.session.execute(sa.select(employee_accounts))).mappings().all() == [binding]

        assert (await client.get(EMPLOYEES)).json()["items"] == []
        await check_original()
        created = await client.post(EMPLOYEES, json=form)
        assert created.status_code == 201
        await check_original()
        url = EMPLOYEES + "/" + created.json()["id"]
        assert (await client.put(url, json={**form, "revision": 1, "employee_no": "0020"})).status_code == 200
        await check_original()
        assert (await client.delete(url, params={"revision": 2})).status_code == 204
        await check_original()
