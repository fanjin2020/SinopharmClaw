"""账号选择只分页读取。批量业务角色绝不修改员工、系统身份或应用成员。"""

from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_hr_database_sources as fixtures
from fastapi import HTTPException
from pydantic import ValidationError
from test_business_apps import setup

from app.gateway.applications.contracts import Application
from app.gateway.applications.service import save_app
from app.gateway.organization.account_search import AccountSearch, search_accounts
from app.gateway.organization.controls import advance
from app.gateway.organization.role_batches import BatchRequest, apply_batch, preview_batch
from sinopharm.persistence.applications import app_users
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import employee_accounts as bindings
from sinopharm.persistence.organization.business import user_business_roles as links
from sinopharm.persistence.user.model import UserRow

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_search_large_directory_and_distinguish_grants(hr_data):
    users, departments, sf = await setup(hr_data)
    async with sf.begin() as db:
        # SQLite 在库内生成十万账号，不把全表读入测试进程。
        await db.execute(
            sa.text("""
            WITH RECURSIVE sample(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM sample WHERE n<100000)
            INSERT INTO users (id,email,system_role,created_at,needs_setup,disabled,token_version)
            SELECT printf('00000000-0000-0000-0000-%012d',n), printf('a%d@example.com',n),
                   'user', CURRENT_TIMESTAMP, 0, 0, 0 FROM sample
        """)
        )
        first = await search_accounts(db, None, AccountSearch())
        assert first["has_more"] and len(first["items"]) == 50
        hit = await search_accounts(db, None, AccountSearch(q="A100000@", binding="unbound"))
        assert [x["email"] for x in hit["items"]] == ["a100000@example.com"]
        common = dict(department_id=departments["61001"], descendants=False)
        employed = await search_accounts(db, None, AccountSearch(**common, department_kind="employment"))
        granted = await search_accounts(db, None, AccountSearch(**common, department_kind="grant"))
        assert users["admin"] in {x["id"] for x in granted["items"]} - {x["id"] for x in employed["items"]}
        scoped = await search_accounts(db, None, AccountSearch(app_id="hr", role_id="hr", binding="bound", q="branch@"))
        assert [(x["id"], x["psncode"]) for x in scoped["items"]] == [(users["branch"], "A")]


@pytest.mark.asyncio
async def test_preview_apply_replay_and_undo_in_scope(hr_data):
    users, departments, sf = await setup(hr_data)
    manager = users["branch"]
    ids = [str(uuid4()) for _ in range(100)]
    async with sf.begin() as db:
        await db.execute(sa.update(UserRow).where(UserRow.id == manager).values(system_role="regional_admin"))
        await db.execute(sa.insert(UserRow), [dict(id=uid, email=f"{uid}@example.com") for uid in ids])
        await db.execute(grants.insert(), [dict(user_id=uid, department_unit_id=departments["61003" if i < 90 else "61004"]) for i, uid in enumerate(ids)])
        await db.execute(app_users.insert(), [dict(user_id=uid, app_id="hr") for uid in ids])
        await db.execute(links.insert(), [dict(user_id=uid, role_id="hr") for uid in ids[70:90]])
        page = await search_accounts(db, manager, AccountSearch(q=ids[-1]))
        assert not page["items"]
        request = BatchRequest(app_id="hr", role_id="hr", user_ids=ids, operation="add")
        preview = await preview_batch(db, manager, manager, request)
        assert preview["counts"] == dict(ready=70, already=20, outside=10, missing=0, conflict=0)
        assert ids[-1] not in str(preview)
        batch = preview["batch_id"]
        with pytest.raises(HTTPException):
            await apply_batch(db, users["admin"], None, batch)
        assert (await apply_batch(db, manager, manager, batch))["changed"] == 70
        assert (await apply_batch(db, manager, manager, batch))["changed"] == 0
        assert (await apply_batch(db, manager, manager, batch, undo=True))["changed"] == 70
        assert (await apply_batch(db, manager, manager, batch, undo=True))["changed"] == 0
        assert (await apply_batch(db, manager, manager, batch))["changed"] == 0
        assert set(await db.scalars(sa.select(links.c.user_id).where(links.c.user_id.in_(ids)))) == set(ids[70:90])
        assert set(await db.scalars(sa.select(UserRow.system_role).where(UserRow.id.in_(ids)))) == {"user"}


@pytest.mark.asyncio
async def test_version_conflict_missing_membership_and_independent_accounts(hr_data):
    users, _, sf = await setup(hr_data)
    actor, target, other = users["admin"], users["branch"], users["ungranted"]
    args = dict(app_id="hr", role_id="training", user_ids=[target, other, actor], operation="add")
    with pytest.raises(ValidationError):
        BatchRequest(**args, system_role="admin")
    async with sf.begin() as db:
        await db.execute(bindings.insert().values(user_id=other, record_id=1, psncode="A"))
        request = BatchRequest(**args)
        stale = await preview_batch(db, actor, None, request)
        assert stale["counts"] == dict(ready=1, already=0, missing=1, conflict=1, outside=0)
        await advance(db, "user/" + target)
        assert (await apply_batch(db, actor, None, stale["batch_id"]))["changed"] == 0
        preview = await preview_batch(db, actor, None, request)
        batch = preview["batch_id"]
        assert (await apply_batch(db, actor, None, batch))["changed"] == 1
        await advance(db, "user/" + target)
        assert (await apply_batch(db, actor, None, batch, undo=True))["changed"] == 0
        query = sa.select(links.c.user_id).where(links.c.role_id == "training")
        assert list(await db.scalars(query)) == [target]
        remove = await preview_batch(db, actor, None, request.model_copy(update={"operation": "remove"}))
        assert (await apply_batch(db, actor, None, remove["batch_id"]))["changed"] == 1
        assert not list(await db.scalars(query))
        with pytest.raises(HTTPException):
            await apply_batch(db, actor, None, remove["batch_id"], undo=True)
        with pytest.raises(HTTPException):
            await preview_batch(db, actor, None, request.model_copy(update={"app_id": "other"}))


@pytest.mark.asyncio
async def test_audience_delta_preserves_other_accounts(hr_data):
    users, _, sf = await setup(hr_data)
    aid = (await save_app(Application(name="销售", user_ids=[users["admin"], users["branch"]])))["id"]
    change = Application(name="销售", revision=1, delta={"add_users": [users["ungranted"]], "remove_users": [users["branch"]]})
    await save_app(change, aid)
    with pytest.raises(HTTPException):
        await save_app(change, aid)
    async with sf() as db:
        assert set(await db.scalars(sa.select(app_users.c.user_id).where(app_users.c.app_id == aid))) == {users["admin"], users["ungranted"]}
