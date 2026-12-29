"""工坊首页只列本人当前能使用的技能和能继续编写的草稿。"""

from datetime import UTC, datetime

import pytest
import test_skill_studio as studio
from _review_browser import client_for
from fastapi import FastAPI, Request

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.routers import skill_studio
from app.gateway.skill_studio import access, assets, execution, release, workflow
from app.gateway.skill_studio.contracts import Apply, Case, Decision, Trial
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, app_users
from sinopharm.persistence.organization.role_scope import assigned_roles
from sinopharm.persistence.studio import drafts, events, permissions, versions

hr_data = studio.hr_data
ROOT = "/api/v1/skill-studio"


def site_for(data):
    site = FastAPI()
    site.include_router(skill_studio.router)

    @site.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.user = data[0][request.headers.get("x-role", "branch")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    return site


@pytest.mark.asyncio
async def test_home_authorization_heads_and_matching_bindings(hr_data, monkeypatch):
    uid, app, other, sf, body = await studio.setup(hr_data, monkeypatch)
    draft = await workflow.save(uid, app, body)
    key = draft["id"]
    await workflow.save(uid, app, body.model_copy(update={"title": "私有新修订"}), key, 1)
    async with sf.begin() as db:
        for aid, owner, did in [(app, "other-user", "someone"), (other, uid, "not-author"), (app, uid, "mixed-app")]:
            await db.execute(drafts.insert().values(id=did, app_id=aid, author=owner, revision=1))
            await db.execute(versions.insert().values(app_id=other if did == "mixed-app" else aid, draft_id=did, revision=1, digest="private", body={"title": "不应显示"}))
        # 本应用的编写权不能凭同一角色编号扩展至另一应用。
        role = await db.scalar(assigned_roles(uid, app))
        await db.execute(permissions.insert().values(app_id=other, role_id=role, actions=["author"]))
        for day, actor, aid, agent, operation, outcome in [
            (1, uid, app, "a", "execute", "ok"),
            (2, uid, app, "a", "execute", "ok"),
            (3, uid, app, "b", "execute", "ok"),
            (4, uid, app, "a", "execute", "403"),
            (5, uid, app, "a", "download", "ok"),
            (6, "other-user", app, "a", "execute", "ok"),
            (7, uid, other, "a", "execute", "ok"),
        ]:
            await db.execute(events.insert().values(app_id=aid, actor=actor, operation=operation, target=key, outcome=outcome, details={"agent": agent}, created_at=datetime(2026, 1, day, tzinfo=UTC)))
    calls = []

    async def catalog(db, user, apps):
        calls.append((user, set(apps)))
        return [
            dict(app_id=aid, id=did, agent_id=agent, agent_name=agent, revision=1, asset_view="营业额", body=body.model_dump(), review_id="private")
            for aid, did, agent in [(app, key, "a"), (app, key, "b"), (other, "second", "c")]
            if aid in apps
        ]

    async def forbidden(*args, **kwargs):
        pytest.fail("首页不需要加载完整工作区")

    monkeypatch.setattr(execution, "catalog", catalog)
    monkeypatch.setattr(assets, "listing", forbidden)
    monkeypatch.setattr(workflow, "mine", forbidden)
    async with client_for(site_for(hr_data)) as client:
        plain = (await client.get(ROOT)).json()
        assert set(plain) == {"admin", "apps"} and calls == []
        response = await client.get(ROOT + "?home=1")
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        home = response.json()["home"]
        assert calls == [(uid, {item["id"] for item in plain["apps"]})]
        assert home["author_apps"] == [app]
        assert home["drafts"] == [dict(id=key, app_id=app, title="私有新修订", revision=2)]
        rows = {(s["app_id"], s["agent_id"]): s for s in home["skills"]}
        assert set(rows) == {(app, "a"), (app, "b"), (other, "c")}
        for (aid, agent), item in rows.items():
            assert set(item) == {"id", "app_id", "agent_id", "agent_name", "revision", "title", "purpose", "asset_view", "last_used_at"}
            assert item["title"] == body.title
            if aid == other:
                assert item["last_used_at"] is None
            else:
                assert datetime.fromisoformat(item["last_used_at"]) == datetime(2026, 1, 2 if agent == "a" else 3, tzinfo=UTC)
        async with sf.begin() as db:
            await db.execute(permissions.delete().where(permissions.c.app_id == app))
        revoked = (await client.get(ROOT + "?home=1")).json()["home"]
        assert revoked["author_apps"] == revoked["drafts"] == []
        # 管理员可以维护非成员应用目录，不能由此拿到对应的使用或编写入口。
        admin = (await client.get(ROOT + "?home=1", headers={"x-role": "admin"})).json()
        assert admin["admin"] and other in {a["id"] for a in admin["apps"]}
        assert other not in admin["home"]["author_apps"] and other not in calls[-1][1]
        assert not admin["home"]["drafts"]


@pytest.mark.asyncio
async def test_home_and_workspace_follow_live_catalog_and_hide_event_details(hr_data, monkeypatch):
    uid, app, other, sf, body = await studio.setup(hr_data, monkeypatch)

    async def verified(*args):
        return "test-only"

    monkeypatch.setattr(release, "scan", verified)
    async with sf.begin() as db:
        db.add(AgentRow(id="sales", user_id=uid, name="sales", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id="sales", app_id=app, all_members=False))
        role = await db.scalar(assigned_roles(uid, app))
    await access.grant("admin", app, role, ["author", "review"])
    trial = Trial(month="2026-01")
    body = body.model_copy(update={"cases": [Case(month=trial.month)]})
    key = (await workflow.save(uid, app, body))["id"]
    await workflow.test(uid, app, key, 1, trial)
    ticket = await release.submit(uid, app, key, Apply(revision=1, agent_id="sales", ticket="once"))
    for action in ("approve", "publish"):
        await release.decide("operator", app, ticket["id"], Decision(action=action, reason="核验通过"), admin=True)
    async with client_for(site_for(hr_data)) as client:
        before = (await client.get(ROOT + "?home=1")).json()["home"]
        assert before["skills"][0]["last_used_at"] is None
        await execution.execute(uid, app, "sales", key, trial)
        recent = (await client.get(ROOT + "?home=1")).json()["home"]["skills"]
        assert len(recent) == 1 and recent[0]["last_used_at"]
        workspace = (await client.get(ROOT + "/" + app)).json()
        assert workspace["published"][0]["last_used_at"] == recent[0]["last_used_at"]
        assert workspace["events"] and all(set(row) == {"created_at", "operation", "target", "outcome"} for row in workspace["events"])
        async with sf.begin() as db:
            await access.log(db, uid, app, "execute", key, agent="old-agent")
            await access.log(db, uid, app, "execute", key, "403", agent="sales")
            await access.log(db, uid, app, "execute", "revoked-skill", agent="sales")
            await access.log(db, "peer", app, "execute", key, agent="sales")
            await access.log(db, uid, app, "download", key, revision=1)
            await access.log(db, uid, app, "download", key, revision=2)
            await access.log(db, uid, app, "download", "private-draft", revision=1)
            await access.log(db, "peer", app, "download", key, revision=1)
        url = f"{ROOT}/{app}/insights"
        # 已有审核权仍不应从洞察取得其他账号记录、已撤权绑定或私有草稿编号。
        mine = (await client.get(url)).json()
        assert (mine["active_users"], mine["total_runs"], mine["total_downloads"]) == (1, 1, 1)
        assert set(mine["skills"]) == {key} and mine["skills"][key]["unique_users"] == 1
        assert (await client.get(url, headers={"x-role": "ungranted"})).status_code == 403
        admin = (await client.get(url, headers={"x-role": "admin"})).json()
        assert (admin["active_users"], admin["total_runs"], admin["total_downloads"]) == (2, 5, 4)
        assert set(admin["skills"]) == {key, "revoked-skill", "private-draft"}
        # 失去联合来源成员资格，原应用仍可进入，但成功记录不能使技能再度可见。
        async with sf.begin() as db:
            await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
        assert not (await client.get(ROOT + "?home=1")).json()["home"]["skills"]
        assert not (await client.get(ROOT + "/" + app)).json()["published"]
        assert (await client.get(url)).json() == dict(days=30, total_runs=0, total_downloads=0, active_users=0, skills={})
