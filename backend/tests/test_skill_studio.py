"""工坊沿用已审核的业务目录，以本次调用人的角色和公司重新取数。"""

import pytest
import test_intelligence_suite as fixtures
from fastapi import HTTPException

from app.gateway.applications import federation
from app.gateway.skill_studio import access, assets, workflow
from app.gateway.skill_studio.contracts import Asset, Blueprint, Trial
from sinopharm.persistence.applications import app_users

hr_data = fixtures.hr_data


async def setup(data, monkeypatch):
    uid, app, other, sid, sf, rule, _ = await fixtures.prepare(data, monkeypatch)
    monkeypatch.setenv("SC_ROUTER_INTERNAL_API_IDS", sid)
    joint = await federation.save(app, rule)
    await federation.publish(app, joint["id"], joint["revision"])
    ordinary = await assets.register("admin", app, Asset(name="月销售", meaning="当期确认营业额", source_id=rule.parts[0].source_id, metric="营业额"))
    ratio = await assets.register("admin", app, Asset(name="单均收入", meaning="确认收入除以有效订单", joint_id=joint["id"]))
    await access.grant("admin", app, rule.roles[0], ["author"])
    body = Blueprint(title="月度经营分析", purpose="同时核对销售与单均收入", steps=[{"asset_id": i["id"], "version": 1} for i in (ordinary, ratio)])
    return uid, app, other, sf, body


@pytest.mark.asyncio
async def test_joint_as_actor_and_revocation(hr_data, monkeypatch):
    uid, app, other, sf, body = await setup(hr_data, monkeypatch)
    result = await assets.run(uid, app, body, Trial(month="2026-01"))
    assert [c["value"] for c in result["cells"]] == ["80", "20"]
    assert "7000" not in str(result) and "9000" not in str(result)
    assert not result["export_allowed"]
    async with sf.begin() as db:
        await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
    with pytest.raises(HTTPException):
        await assets.run(uid, app, body, Trial(month="2026-01"))


@pytest.mark.asyncio
async def test_draft_is_private_and_revision_is_immutable(hr_data, monkeypatch):
    uid, app, _, _, body = await setup(hr_data, monkeypatch)
    draft = await workflow.save(uid, app, body)
    await workflow.save(uid, app, body.model_copy(update={"title": "销售简报"}), draft["id"], 1)
    with pytest.raises(HTTPException) as exc:
        await workflow.save(uid, app, body, draft["id"], 1)
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        await workflow.load("outsider", app, draft["id"], 1)
    assert (await workflow.load(uid, app, draft["id"], 1))["body"]["title"] == body.title


@pytest.mark.asyncio
async def test_review_scope_and_rollback(hr_data, monkeypatch):
    from app.gateway.skill_studio import release
    from app.gateway.skill_studio.contracts import Apply, Case, Decision
    from sinopharm.persistence.agents.model import AgentRow
    from sinopharm.persistence.applications import app_agents

    uid, app, _, sf, body = await setup(hr_data, monkeypatch)
    async with sf.begin() as db:
        db.add(AgentRow(id="selling", user_id=uid, name="selling", config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id="selling", app_id=app, all_members=False))
    body = body.model_copy(update={"cases": [Case(month="2026-01")], "questions": ["统计月度经营分析报告"]})
    draft = await workflow.save(uid, app, body)
    key = draft["id"]
    request = Apply(revision=1, agent_id="selling", ticket="once", automatic=True)
    with pytest.raises(HTTPException):
        await release.submit(uid, app, key, request)
    await workflow.test(uid, app, key, 1, Trial(month="2026-01"))

    async def unavailable(*args):
        raise TimeoutError

    monkeypatch.setattr(release.CandidateScanner, "scan", unavailable)
    with pytest.raises(HTTPException) as scan_error:
        await release.submit(uid, app, key, request)
    assert scan_error.value.status_code == 503

    async def verified(*args):
        return "policy"

    monkeypatch.setattr(release, "scan", verified)
    ticket = await release.submit(uid, app, key, request)
    assert (await release.submit(uid, app, key, request))["id"] == ticket["id"]

    async def act(action, epoch=0, who="operator"):
        return await release.decide(who, app, ticket["id"], Decision(action=action, epoch=epoch, reason="核验通过"), admin=True)

    with pytest.raises(HTTPException):
        await act("approve", who=uid)
    await act("approve")
    await act("publish")
    import sqlalchemy as sa

    from app.gateway.skill_studio import execution
    from sinopharm.persistence.intelligence_router import samples

    async with sf.begin() as db:
        routed = await execution.catalog(db, uid, [app], automatic=True)
        assert [r["id"] for r in routed] == [key]
        assert list(await db.scalars(sa.select(samples.c.approved).where(samples.c.skill == release.name(key)))) == [False]
    assert (await release.bound(uid, app, "selling", key))["body"]["title"] == body.title
    await act("disable", 1)
    with pytest.raises(HTTPException):
        await release.bound(uid, app, "selling", key)
    await act("rollback", 2)
    async with sf.begin() as db:
        await db.execute(app_agents.update().where(app_agents.c.agent_id == "selling").values(all_members=True))
    with pytest.raises(HTTPException):
        await release.bound(uid, app, "selling", key)


@pytest.mark.asyncio
async def test_preview_never_reads_and_unauthorized_union_fails(hr_data, monkeypatch):
    from app.gateway.applications import analysis

    uid, app, _, _, body = await setup(hr_data, monkeypatch)

    async def forbidden(*args, **kwargs):
        pytest.fail("此路径不得连接业务数据库或接口")

    monkeypatch.setattr(analysis, "collect", forbidden)
    view = await assets.run(uid, app, body, Trial(month="2026-01", mode="synthetic", perspective="group"))
    assert view["cells"][0]["state"] == "sample" and not view["export_allowed"]
    with pytest.raises(HTTPException):
        await assets.run(uid, app, body, Trial(month="2026-01", companies=["61003", "61001"]))
    with pytest.raises(HTTPException):
        await assets.run(uid, app, body, Trial(month="2026-01"), export=True)


def test_incomplete_period():
    from app.gateway.skill_studio.execution import parameters

    assert parameters("2026年1月 月度报告", ["月度报告"]).month == "2026-01"
    for text in ["月度报告", "2026年1月 按性别 月度报告", "2026年1月和2月 月度报告"]:
        with pytest.raises(HTTPException):
            parameters(text, ["月度报告"])


@pytest.mark.asyncio
async def test_export_and_interview(hr_data, monkeypatch):
    from app.gateway.skill_studio import authoring, delivery
    from app.gateway.skill_studio.contracts import Interview

    uid, app, _, _, body = await setup(hr_data, monkeypatch)
    answer = await authoring.interview(uid, app, Interview(message="帮我按公司看月销售，柱状图"))
    assert answer["proposal"]["steps"][0]["group"] == "公司"
    single = body.model_copy(update={"steps": body.steps[:1]})
    result = await assets.run(uid, app, single, Trial(month="2026-01"))
    for kind, header in [("docx", b"PK"), ("pdf", b"%PDF"), ("xlsx", b"PK")]:
        assert delivery.render(single, 1, result, kind).startswith(header)


@pytest.mark.asyncio
async def test_http_directory_privacy_and_export_proof(hr_data, monkeypatch):
    from fastapi import FastAPI, Request

    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import skill_studio

    uid, app, other, sf, body = await setup(hr_data, monkeypatch)
    site = FastAPI()
    site.include_router(skill_studio.router)

    @site.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.user = hr_data[0][request.headers.get("x-role", "branch")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    root = "/api/v1/skill-studio"
    from _review_browser import client_for

    async with client_for(site) as client:
        result = await client.get(root)
        assert app in {a["id"] for a in result.json()["apps"]}
        result = await client.get(root + "/" + app)
        assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
        assert len(result.json()["assets"]) == 2 and "source_id" not in result.text
        assert (await client.get(root + "/" + app + "/registry")).status_code == 403
        assert (await client.get(root + "/" + app + "/registry", headers={"x-role": "admin"})).status_code == 200
        save = await client.post(root + "/" + app + "/drafts", json={"body": body.model_dump()})
        assert save.status_code == 200
        url = root + "/" + app + "/drafts/" + save.json()["id"] + "/1"
        bad = await client.post(url + "/test", json={"month": "2026-01", "user_id": "admin"})
        assert bad.status_code == 422
        ok = await client.post(url + "/test", json={"month": "2026-01"})
        assert ok.status_code == 200
        assert (await client.post(url + "/download", json={"trial": {"month": "2026-01"}, "proof": ok.json()["proof"], "format": "xlsx"})).status_code == 403
        # 已试跑成功后移除联合来源成员，历史凭证不得继续授予取数能力。
        async with sf.begin() as db:
            await db.execute(app_users.delete().where(app_users.c.app_id == other, app_users.c.user_id == uid))
        revoked = await client.post(url + "/test", json={"month": "2026-01"})
        assert revoked.status_code in (403, 409, 422) and "cells" not in revoked.text


@pytest.mark.asyncio
async def test_same_snapshot_two_recipients_and_disclosure_limit(hr_data, monkeypatch):
    from datetime import date
    from uuid import uuid4

    import sqlalchemy as sa

    from app.gateway.applications import service
    from app.gateway.applications.contracts import Knowledge
    from sinopharm.persistence.applications import app_users
    from sinopharm.persistence.organization.model import OrganizationUnitRow
    from sinopharm.persistence.organization.personnel import personnel_records

    users, units, sf = hr_data
    uid, app, sid, _, _ = await fixtures.base.prepare_app(hr_data)
    admin = str(users["admin"].id)
    target = str(uuid4())
    async with sf.begin() as db:
        await db.execute(app_users.insert().values(app_id=app, user_id=admin))
        deps = units
        legal = {code: await db.scalar(sa.select(OrganizationUnitRow.company_id).where(OrganizationUnitRow.id == units[code])) for code in ("61003", "61004")}
        await db.execute(sa.insert(OrganizationUnitRow).values(id=target, code="R2", name="第二部门", kind="department", parent_id=units["61003"], company_id=legal["61003"], active=True))
        # 已有 A、B 各一人。D 在 9 月转出、E 在 9 月离职，两人都不能进入 11 月主职快照。
        await db.execute(
            personnel_records.insert(),
            [
                dict(
                    psncode="T" + str(i),
                    psnname="合成员工",
                    begindate=date(2026, 1, 1),
                    company_unit_id=legal[c],
                    department_unit_id=department,
                    ismainjob="主职",
                    effstatus="有效",
                    trnsevent="1",
                    birthdate=date(1990, 1, 1),
                    education="本科",
                    sex="男",
                    isjw=0,
                )
                for i, (c, department) in enumerate([("61003", deps["61003"])] * 11 + [("61003", target)] * 8 + [("61004", deps["61004"])] * 14)
            ],
        )
    draft = await service.learn(app, sid)
    for col in ["department_unit_id", "begindate", "psncode"]:
        draft["tables"]["personnel_records"]["fields"][col]["enabled"] = True
    rule = dict(name="月末主职数", table="personnel_records", field="psncode", operation="去重数", time_key="begindate", time_mode="期末在职", unit="人")
    await service.publish(app, sid, Knowledge(**{k: draft[k] for k in ("tables", "relations", "revision")}, metrics=[rule]))
    await fixtures.fixtures.grant_resources(sf, app, sid, [uid, admin], ["personnel_records"])

    async def figure(minimum):
        return await assets.register(admin, app, Asset(name="月末人数", meaning="月末在职主职", source_id=sid, metric="月末主职数", minimum_people=minimum, groups=["公司", "department_unit_id"]))

    a = await figure(5)

    async def values(who, asset, group=""):
        body = Blueprint(title="报告", purpose="月末人员", steps=[dict(asset_id=asset["id"], version=1, group=group)])
        result = await assets.run(who, app, body, Trial(month="2026-11"))
        return {c["group"]: c["value"] for c in result["cells"]}

    for who, group in ((uid, ""), (uid, "公司"), (admin, ""), (uid, "department_unit_id"), (admin, "department_unit_id")):
        with pytest.raises(HTTPException) as denied:
            await values(who, a, group)
        assert denied.value.status_code == 403
    assert {k: v for k, v in (await values(admin, a, "公司")).items() if v is not None} == {"61003": "20", "61004": "15"}
    assert {k: v for k, v in (await values(admin, await figure(18), "公司")).items() if v is not None} == {"61003": "20"}


@pytest.mark.asyncio
async def test_bound_chat_receipt_and_history_clearance(hr_data, monkeypatch):
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage

    from app.gateway import services
    from app.gateway.organization import result_scope
    from app.gateway.skill_studio import execution, release
    from app.gateway.skill_studio.contracts import Apply, Case, Decision
    from sinopharm.persistence.agents.base import parse_agent_config
    from sinopharm.persistence.agents.model import AgentRow
    from sinopharm.persistence.applications import app_agents
    from sinopharm.tools.skill_plan import PlanQuery

    uid, app, _, sf, body = await setup(hr_data, monkeypatch)
    async with sf.begin() as db:
        db.add(AgentRow(id="manual", name="report", user_id=str(hr_data[0]["admin"].id), config={}))
        await db.flush()
        await db.execute(app_agents.insert().values(agent_id="manual", app_id=app, all_members=True))
    body = body.model_copy(update={"steps": body.steps[:1], "cases": [Case(month="2026-01")]})
    draft = await workflow.save(uid, app, body)
    key = draft["id"]
    await workflow.test(uid, app, key, 1, Trial(month="2026-01"))

    async def verified(*args):
        return "policy"

    monkeypatch.setattr(release, "scan", verified)
    ticket = await release.submit(uid, app, key, Apply(revision=1, agent_id="manual", ticket="onetime"))

    async def act(op, epoch=0):
        await release.decide("operator", app, ticket["id"], Decision(action=op, reason="审核测试", epoch=epoch), admin=True)

    await act("approve")
    await act("publish")
    request = SimpleNamespace(state=SimpleNamespace(user=hr_data[0]["branch"]))
    msg = HumanMessage(content="/studio-" + key + " 2026-01")
    choice = await execution.manual(request, msg.content, "")
    assert choice.reference == "assigned-agent-manual"
    from app.gateway.dispatching import runtime
    from app.gateway.skill_studio import followup

    choice.thread = "thread"
    await runtime.record(choice, "run")
    plan = await execution.prepare(choice, uid, "thread", msg)
    config = parse_agent_config({}, "report")
    config._application_id = app

    async def resolve(**kwargs):
        return config

    monkeypatch.setattr(services, "_load_scope_agent_config", resolve)
    await result_scope.freeze("run", "thread", uid, choice.reference, app, config=config, studio=plan.studio)
    receipt = await plan.query([PlanQuery(action="metric", step_id="s1")], "run")
    assert '"80"' in receipt and await plan.verify(receipt)
    assert not await plan.verify(receipt + " ")
    ask = followup.FollowUp(thread="thread", text="那上个月呢？")
    suggestion = await followup.suggest(uid, ask, 3)
    assert suggestion["month"] == "2025-12"
    assert await followup.suggest(uid, ask, 0) is None
    assert await followup.suggest("other", ask, 3) is None
    assert await followup.suggest(uid, ask.model_copy(update={"reference": "another"}), 3) is None
    command = "/studio-confirm " + suggestion["proof"] + " 2025-12"
    with pytest.raises(HTTPException):
        await followup.confirm(uid, "thread", "", command.replace("2025-12", "2025-11"), 3)
    follow = await followup.confirm(uid, "thread", "", command, 3)
    with pytest.raises(HTTPException):
        await followup.confirm(uid, "thread", "", command, 3)
    previous = await execution.prepare(follow, uid, "thread", HumanMessage(content=command))
    assert previous.trial.month == "2025-12" and follow.inherited and previous.key == key
    with pytest.raises(HTTPException):
        await followup.confirm(uid, "thread-two", "", command, 3)
    await act("disable", 1)
    with pytest.raises(HTTPException):
        await followup.confirm(uid, "thread", "", command, 3)
    assert not await plan.verify(receipt)
    await result_scope.authorize_history("thread", uid, required=True)
    await act("revoke", 2)
    with pytest.raises(HTTPException):
        await result_scope.authorize_history("thread", uid, required=True)


@pytest.mark.asyncio
async def test_studio_chat_displays_only_verified_receipts():
    import json
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage, ToolMessage

    from sinopharm.tools.hr_verification import FAILURE
    from sinopharm.tools.skill_plan import SkillPlanMiddleware, query_skill_plan

    async def forbidden(*args, **kwargs):
        pytest.fail("取得工坊回执后不应再调用模型")

    async def answer(payload, verified):
        raw = json.dumps(payload, ensure_ascii=False)

        async def verify(content):
            assert content == raw
            return verified

        plan = SkillPlanMiddleware("", ["s1"], verify, studio=True)
        request = SimpleNamespace(
            messages=[HumanMessage(content="查看业务指标"), ToolMessage(name="query_skill_plan", content=raw, tool_call_id="tool")],
            tools=[query_skill_plan],
        )
        result = (await plan.awrap_model_call(request, forbidden)).result[0]
        assert result.additional_kwargs["export_allowed"] is False
        return result.content

    cell = dict(id="s1.1", label="收入", group="甲", value="20", unit="元", period="2026-01", state="value")
    payload = {"blocks": [dict(step_id="s1", data={"cells": [cell, dict(cell, id="s1.2", period="2026-02", value=None, state="pending")]})]}
    assert await answer(payload, True) == "```text\n[s1.1] 2026-01 收入 甲 20元\n[s1.2] 2026-02 收入 甲 待结账\n```"
    assert await answer(payload, False) == FAILURE
    cell["version"] = 3
    payload["verification_id"] = "0123456789abcdef"
    report = await answer(payload, True)
    assert "核验号 0123456789abcdef" in report and "20元 口径 V3" in report
    assert await answer(payload, False) == FAILURE
    assert await answer(dict(payload, verification_id="invalid"), True) == FAILURE
    cell["version"] = True
    assert await answer(payload, True) == FAILURE
    overflow = {"overflow": {"handoff": "0" * 32}}
    assert "/workspace/capabilities/studio?handoff=" + "0" * 32 in await answer(overflow, True)
    assert await answer({"overflow": {"app": "ops", "agent": "a", "skill": "v"}}, True) == FAILURE
    assert await answer(overflow, False) == FAILURE


@pytest.mark.asyncio
async def test_studio_overflow_receipt_omits_all_cells(monkeypatch):
    import json
    from types import SimpleNamespace

    from app.gateway.skill_studio import execution, handoff
    from sinopharm.tools.skill_plan import STUDIO_CHAT_CELL_LIMIT, PlanQuery

    async def read(*args, **kwargs):
        return {"cells": [{"value": index} for index in range(STUDIO_CHAT_CELL_LIMIT + 1)]}

    async def save(run, result):
        assert run.uid == "member" and len(result["cells"]) == 81
        return "0" * 32

    monkeypatch.setattr(handoff, "save", save)
    checks = []

    async def authorize(thread, user, *, run_id, required, executing):
        checks.append((thread, user, run_id, required, executing))

    monkeypatch.setattr(execution, "execute", read)
    monkeypatch.setattr(execution.result_scope, "authorize_history", authorize)
    job = execution.StudioRun(
        uid="member",
        app="ops",
        agent="a",
        key="v",
        thread="thread",
        stamp="policy",
        trial=Trial(month="2026-01"),
        automatic=False,
        guidance="",
        bindings=[],
        plan=SimpleNamespace(steps=[SimpleNamespace(step_id="s1")]),
        review_id="review",
        release_epoch=1,
    )
    receipt = await job.query([PlanQuery(step_id="s1")], "run")
    assert json.loads(receipt) == {"overflow": {"handoff": "0" * 32}}
    assert checks == [("thread", "member", "run", True, True)] * 2


def test_api_disclosure_counts_different_people_only():
    from app.gateway.applications import api_metrics, periods
    from app.gateway.applications.contracts import Metric

    fields = {"balance": {"numeric": True, "type": "INTEGER"}, "month": {"numeric": True, "type": "INTEGER"}, "person": {"numeric": False, "type": "TEXT"}}
    row = {"published": {"tables": {"rows": {"fields": fields}}}, "minimum_people": 5, "studio_person_key": "person"}
    metric = Metric(name="期末余额", field="balance", table="rows", time_key="month", unit="天")

    def totals(people):
        rows = [("61003", {"month": 202601, "balance": 1, "person": p}) for p in people]
        return api_metrics.aggregate(rows, row, metric, periods.parse("202601"), "公司", None)

    assert totals("AAAAAA") == {}
    assert totals("ABCD") == {}
    assert totals("ABCDE") == {"61003": 5}
    assert totals(["A", "B", "C", "D", "E", None]) == {}


@pytest.mark.asyncio
async def test_reference_stops_before_data_read(hr_data, monkeypatch):
    from app.gateway.applications import analysis
    from app.gateway.skill_studio import delivery
    from app.gateway.skill_studio.contracts import Reference

    uid, app, _, _, body = await setup(hr_data, monkeypatch)
    ref = Reference(dataset="rules", document="leave", edition="年假制度", valid_from="2026-01", valid_until="2026-05", companies=["61001"])
    await delivery.register("admin", app, ref, True)

    async def forbidden(*args, **kwargs):
        pytest.fail("公司或月份不适用时不能调用知识服务和业务源")

    monkeypatch.setattr(analysis, "collect", forbidden)
    monkeypatch.setattr(delivery, "lookup", forbidden)
    for month in ("2026-01", "2026-06"):
        with pytest.raises(HTTPException):
            await assets.run(uid, app, body.model_copy(update={"references": [ref]}), Trial(month=month))


@pytest.mark.asyncio
async def test_0067_upgrade_downgrade_and_reapply(tmp_path):
    import asyncio

    import sqlalchemy as sa
    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from sinopharm.persistence import bootstrap
    from sinopharm.persistence.studio import TABLES

    engine = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "studio.db").as_posix())

    async def inspect():
        async with engine.connect() as conn:
            return set(await conn.run_sync(lambda c: sa.inspect(c).get_table_names()))

    try:
        cfg = bootstrap._get_alembic_config(engine)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0066_dispatch_review")
        before = await inspect()
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0067_skill_studio")
        assert (await inspect()) - before == {t.name for t in TABLES}
        # 模拟按最新模型补表但版本号丢失，重放后仍应保持原表和已有记录。
        async with engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE alembic_version SET version_num='0065_router_v3'")
            await conn.exec_driver_sql("DROP INDEX ix_dispatch_review_event")
            await conn.exec_driver_sql("DROP INDEX ix_studio_author")
            await conn.exec_driver_sql("INSERT INTO sc_studio_drafts (id,created_at,app_id,author,revision) VALUES ('existing', CURRENT_TIMESTAMP,'a','u',1)")
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0067_skill_studio")
        async with engine.connect() as conn:
            assert (await conn.exec_driver_sql("SELECT id FROM sc_studio_drafts")).scalar_one() == "existing"
            assert (await conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE type='index' AND name IN ('ix_dispatch_review_event','ix_studio_author')")).scalar_one() == 2
        await asyncio.to_thread(command.downgrade, cfg, "0066_dispatch_review")
        assert await inspect() == before
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0069_database_access")
        assert (await inspect()) - before == {t.name for t in TABLES} | {"application_departments", "account_department_grants", "agent_department_grants", "application_database_targets", "application_database_checks"}
        prior = await inspect()
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0070_employees")
        assert (await inspect()) - prior == {"employees"}
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0071_evolution")
        rollback_floor = await inspect()
        assert prior | {"employees"} <= rollback_floor
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        added = {
            "sc_column_profiles",
            "sc_router_conformal_states",
            "sc_studio_confirmations",
            "sc_dispatch_choices",
            "sc_dispatch_behaviors",
            "sc_dispatch_choice_limits",
            "sc_enterprise_glossary",
            "sc_application_fiscal_calendars",
            "application_closing_configs",
            "application_closing_periods",
        }
        current = await inspect()
        assert added <= current - rollback_floor
        await asyncio.to_thread(command.downgrade, cfg, "0071_evolution")
        assert await inspect() == rollback_floor
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        assert await inspect() == current
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_download_rechecks_scope_and_retains_charts(hr_data, monkeypatch):
    import io

    import sqlalchemy as sa
    from openpyxl import load_workbook

    from app.gateway.skill_studio import delivery
    from app.gateway.skill_studio.contracts import Download, Step
    from sinopharm.persistence.governance import fields

    uid, app, sid, sf, _ = await fixtures.base.prepare_app(hr_data)
    await fixtures.fixtures.grant_resources(sf, app, sid, [uid], ["personnel_records"])
    async with sf.begin() as db:
        grants = (await db.execute(sa.select(fields).where(fields.c.source_id == sid))).mappings().one()
        await db.execute(fields.update().where(fields.c.source_id == sid).values(permissions={k: [*v, "export"] for k, v in grants["permissions"].items()}))
    item = await assets.register("admin", app, Asset(name="销售", meaning="月销售", source_id=sid, metric="营业额", allow_export=True))
    body = Blueprint(title="销售分析", purpose="按公司分析", steps=[Step(asset_id=item["id"], version=1, group="公司", chart="bar")])
    trial = Trial(month="2026-01")

    async def refresh():
        return await assets.run(uid, app, body, trial, export=True)

    result = await refresh()
    request = Download(trial=trial, format="xlsx", proof=result["proof"])
    reply = await delivery.download(uid, app, item["id"], 1, body, request, refresh)
    book = load_workbook(io.BytesIO(reply.body))
    assert any(sheet._charts for sheet in book)
    async with sf.begin() as db:
        await db.execute(fields.delete().where(fields.c.source_id == sid))
    with pytest.raises(HTTPException):
        await delivery.download(uid, app, item["id"], 1, body, request, refresh)
