"""用本机临时库验证调度各阶段。显式选项和隐式信号都不能自行授予权限。"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from fastapi import HTTPException

from app.gateway.dispatching import engine, manager, runtime
from sinopharm.persistence.governance import now
from sinopharm.persistence.intelligence_router import models, traces

hr_data = fixtures.hr_data


def directory():
    return [
        engine.Agent("h", "hr", "人力", "", {"cost": "成本分析", "people": "人员结构"}, reference="hr-ref", signatures={"@scope": "current"}),
        engine.Agent("f", "fin", "财务", "", {"finance": "成本分析"}, reference="fin-ref"),
    ]


def request(uid="admin"):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid)))


async def prepare(hr_data, monkeypatch, **opts):
    _, _, sf = await fixtures.setup(hr_data)
    agents = directory()

    async def catalog(req, lock="", questions=()):
        return [a for a in agents if not lock or a.reference == lock]

    monkeypatch.setattr(runtime, "catalog", catalog)
    async with sf.begin() as db:
        await manager.change_policy(db, manager.Policy(router_v3=True, collect_signals=True, **opts), "", 0)
    return sf, agents


@pytest.mark.asyncio
async def test_choice_rechecked_and_consumed_once(hr_data, monkeypatch):
    from app.gateway.dispatching import choices

    sf, agents = await prepare(hr_data, monkeypatch)
    req = request()
    body = choices.Prompt(thread="t", text="成本分析")
    result = await choices.offer(req, body)
    assert {a["agent"] for a in result["items"]} == {"人力", "财务"}
    chosen = next(x["token"] for x in result["items"] if x["agent"] == "财务")
    for who, thread, q, ref in [("other", "t", body.text, ""), ("admin", "other", body.text, ""), ("admin", "t", "成本分析 新范围", ""), ("admin", "t", body.text, "hr-ref")]:
        with pytest.raises(HTTPException):
            await choices.consume(request(who), q, thread, ref, chosen)
    original = agents[0].signatures.copy()
    agents[0].signatures["@scope"] = "other"
    with pytest.raises(HTTPException):
        await choices.consume(req, body.text, "t", "", chosen)
    agents[0].signatures.update(original)
    choice = await choices.consume(req, body.text, "t", "", chosen)
    assert (choice.app, choice.skill, choice.reference) == ("fin", "finance", "fin-ref")
    await runtime.record(choice, "r")
    async with sf() as db:
        row = (await db.execute(sa.select(traces).where(traces.c.id == "r"))).mappings().one()
        assert row["context"]["operation"] == "selection"
        assert body.text not in str(row["context"])
    with pytest.raises(HTTPException):
        await choices.consume(req, body.text, "t", "", chosen)
    assert await choices.offer(req, choices.Prompt(thread="t", text="取消刚才的查询")) is None
    assert await choices.offer(req, choices.Prompt(thread="t", text="/studio-report")) is None


@pytest.mark.asyncio
async def test_implicit_events_are_not_labels(hr_data, monkeypatch):
    from app.gateway.dispatching import behavior
    from sinopharm.persistence.intelligence_router import samples

    sf, agents = await prepare(hr_data, monkeypatch)
    for i in range(2):
        c = await runtime.plan(request(), "成本分析", thread="t", lock="fin-ref")
        assert c.skill == "finance"
        await runtime.record(c, f"run{i}")
    assert not await behavior.signal("other", "run0", "cancel")
    assert await behavior.signal("admin", "run0", "cancel")
    assert not await behavior.signal("admin", "run0", "cancel")
    async with sf() as db:
        result = await behavior.summary(db, agents)
        assert result["events"]["reask"] == 1 and result["events"]["cancel"] == 1
        assert result["signals"]["review_negative"] == 1
        assert not await db.scalar(sa.select(sa.func.count()).select_from(samples))
        assert not (await behavior.summary(db, []))["events"]


@pytest.mark.asyncio
async def test_training_and_version_gate_are_opt_in(hr_data, monkeypatch):
    from app.enterprise.router_v3 import rollout

    sf, agents = await prepare(hr_data, monkeypatch)
    assert not await manager.scheduled_release()
    async with sf.begin() as db:
        await db.execute(models.insert().values(id="test", engine_type="sc_router_bge", status="candidate", summary={"targets": []}, weights={}, fingerprint="unit"))
    with pytest.raises(ValueError):
        await manager.activate("test", agents, 1)
    async with sf() as db:
        assert (await manager.policy(db))[1] == ""
        assert (await rollout.model(db, "test"))["status"] == "candidate"


def test_new_migration_reversible():
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mod = import_module("sinopharm.persistence.migrations.versions.0073_dispatch_learning")
    assert mod.down_revision == "0072_review"
    db = sa.create_engine("sqlite://")
    with db.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        mod.upgrade()
        mod.upgrade()
        assert {"sc_dispatch_choices", "sc_dispatch_behaviors"} <= set(sa.inspect(conn).get_table_names())
        mod.downgrade()
        assert not sa.inspect(conn).get_table_names()
        mod.upgrade()


def test_five_engine_benchmark_never_dials_in_dry_run():
    from scripts.benchmark import profile_matrix as bench

    plan = bench.plan([10000, 1000000], [1, 8, 24])
    assert len(plan) == 30
    assert all(r["executed"] is False and r["p95_ms"] is None for r in plan)
    assert {r["engine"] for r in plan} == {"mysql", "postgresql", "oracle", "dameng", "vastbase"}
    with pytest.raises(ValueError):
        bench.plan([0], [1])
    assert bench.summarize([0.3, 0.5, 1.0], 1)["p95_ms"] == 1
    assert bench.summarize([], 2)["p95_ms"] is None


def mocked_training(monkeypatch):
    from app.enterprise.router_v3 import experimental, ranker

    rows = [
        dict(id=str(i), question=("费用" if i % 2 else "成本") + chr(0x5500 + i), app_id="hr" if i % 2 else "fin", agent_id="h" if i % 2 else "f", skill="cost" if i % 2 else "finance", intent="route", approved=True, validation=i >= 210)
        for i in range(225)
    ]
    monkeypatch.setattr(ranker, "encoder_stamp", lambda: "mock")
    monkeypatch.setattr(experimental.embedder, "encode", lambda text, **kw: [1.0, 0.0] + [0.0] * 510 if "费用" in text else [0.0, 1.0] + [0.0] * 510)
    monkeypatch.setattr(experimental.embedder, "_description", lambda root, text: experimental.embedder.encode(text))
    return rows


def test_frozen_candidate_restricts_directory(monkeypatch):
    import json

    from app.enterprise.router_v3 import ranker

    agents = directory()
    rows = mocked_training(monkeypatch)
    cfg = manager.Policy(router_v3=True, train_gated=True)
    weights, report = ranker.freeze(agents, rows)
    assert weights["encoder"] == "mock" and report["sizes"][-1] == 15
    assert rows[0]["question"] not in json.dumps(weights, ensure_ascii=False)
    restored = json.loads(json.dumps(weights))
    choice = engine.Choice(state="ambiguous")
    result = ranker.refine(choice, agents[:1], "成本", restored, cfg)
    assert result.agent != "f" and "f/finance" not in result.options
    assert ranker.refine(engine.Choice(state="cancelled"), agents, "取消查询", restored, cfg).state == "cancelled"
    monkeypatch.setattr(ranker, "encoder_stamp", lambda: "new")
    assert ranker.refine(choice, agents, "成本", restored, cfg).invalid_plan
    with pytest.raises(ValueError):
        ranker.freeze(agents, rows[:5])


def test_simulated_questions_are_independent():
    from app.enterprise.router_v3.experimental import partitions
    from scripts.benchmark import routing_lab

    data = routing_lab.corpus()
    assert len(data) >= 180 and len({r["question"] for r in data}) == len(data)
    labels = {r["agent_id"] + "/" + r["skill"] for r in data}
    split, dropped = partitions(data, labels)
    assert len(split[1]) >= 20 and len(split[2]) >= 19 and len(split[3]) >= 30
    assert not any(dropped.values())


@pytest.mark.asyncio
async def test_automatic_candidate_shadow_promotion_and_guard(hr_data, monkeypatch):
    from app.gateway.organization.controls import operator
    from sinopharm.persistence.intelligence_router import eval_runs, samples

    rows = mocked_training(monkeypatch)
    token = operator.set(str(hr_data[0]["admin"].id))
    try:
        sf, agents = await prepare(hr_data, monkeypatch, scheduled=True, train_gated=True, auto_evaluate=True, auto_release=True, auto_rollback=True, shadow_min_samples=1, shadow_app_minimums={"hr": 1, "fin": 1})
        async with sf.begin() as db:
            await db.execute(samples.insert(), [dict(row, fingerprint=row["id"]) for row in rows[:9]])
        assert not await manager.scheduled_training()
        async with sf.begin() as db:
            await db.execute(samples.insert(), [dict(row, fingerprint=row["id"]) for row in rows[9:]])
        result = await manager.scheduled_training()
        key = result["id"]
        assert result["summary"]["automatic"] and result["summary"]["increment"] >= 10
        assert not result["evaluation"]["passed_gate"]
        assert not await manager.scheduled_training()
        assert not await manager.scheduled_release()
        # 模拟进程中断后没有评估记录，下一次检查必须复用同一个候选补做回归。
        async with sf.begin() as db:
            await db.execute(eval_runs.delete().where(eval_runs.c.model_id == key))
        result = await manager.scheduled_training()
        assert result["resumed"] and result["id"] == key and not result["evaluation"]["passed_gate"]
        # 测试库中模拟一份合格的评估报告及时间推进，只验证调度状态机。
        async with sf.begin() as db:
            report = {**result["evaluation"], "passed_gate": True, "failures": []}
            await db.execute(eval_runs.update().where(eval_runs.c.model_id == key).values(passed_gate=True, report_json=report))
        assert await manager.scheduled_release() == "shadow"
        assert not await manager.scheduled_release()
        async with sf.begin() as db:
            await db.execute(models.update().where(models.c.id == key).values(shadow_at=now() - timedelta(hours=25)))
        assert not await manager.scheduled_release()
        # 通过实际旁路函数生成一条本地模拟请求的对比记录，不触发技能查询。
        import asyncio

        monkeypatch.setattr(runtime, "random", lambda: 0)
        trial = await runtime.plan(request(), "费用分析", thread="t")
        assert trial.shadow and not trial.version
        await runtime.record(trial, "test-shadow")
        await asyncio.gather(*runtime._comparisons)
        async with sf() as db:
            observation = await db.scalar(sa.select(traces.c.shadow_plan_json).where(traces.c.shadow_version == key))
        assert observation and observation["status"] == "complete" and not observation["invalid"]
        assert observation["candidate"] == key and "费用分析" not in str(observation)
        # 不足两个应用的配额时，即使满 24 小时也不得上报就绪。
        assert not await manager.scheduled_release()
        async with sf.begin() as db:
            for app, agent, skill in [("hr", "h", "cost"), ("fin", "f", "finance")]:
                plan = {"mode": "single", "steps": [{"step_id": "s1", "target": f"{app}::{agent}::{skill}", "source_kind": "skill"}]}
                item = dict(status="complete", candidate=key, apps=[app], kind="single", ranked=True, rule_hit=False, changed=False, invalid=False, plan=plan)
                if app == "hr":
                    await db.execute(traces.update().where(traces.c.shadow_version == key).values(shadow_plan_json=item))
                else:
                    await db.execute(traces.insert().values(id="test-fin", user_id="admin", thread_id="t", agent_id=agent, skill=skill, state="skill", version="", score=1, context={"app": app}, shadow_version=key, shadow_plan_json=item))
        assert await manager.scheduled_release() == "awaiting_approval"
        async with sf() as db:
            _, active, revision = await manager.policy(db)
            assert not active
        await manager.activate(key, agents, revision)
        async with sf.begin() as db:
            assert (await manager.policy(db))[1] == key
            values = dict(user_id="admin", thread_id="t", agent_id="h", skill="cost", state="skill", version=key, score=1)
            await db.execute(traces.insert(), [dict(values, id=f"test-{i}", context={"invalid_plan": i < 4}) for i in range(19)])
        assert not await manager.scheduled_guard()
        async with sf.begin() as db:
            await db.execute(traces.insert().values(**values, id="last", context={"invalid_plan": False}))
        assert await manager.scheduled_guard()
        async with sf() as db:
            assert (await manager.policy(db))[1] == ""
            assert await db.scalar(sa.select(models.c.status).where(models.c.id == key)) == "rolled_back"
        assert not await manager.scheduled_release()
    finally:
        operator.reset(token)


@pytest.mark.asyncio
async def test_benchmark_stops_when_incomplete_and_never_persists(monkeypatch):
    from app.gateway.applications import profile_benchmark as bench

    calls = []

    async def run(aid, sid, body, *, record):
        assert not record
        calls.append((aid, sid))
        return dict(incomplete=len(calls) > 1, engine="mysql", method="bounded", target=5000, estimate=None, fields={"amount": {"sample_size": 511}})

    monkeypatch.setattr(bench.profiling, "run", run)
    request = bench.Benchmark(table="pay", columns=["amount"], revision=1, consent=True, repeats=3)
    result = await bench.measure("a", "s", request)
    assert len(calls) == 2 and result["failed"] == 1 and result["skipped"] == 1 and result["failure_rate"] == 0.5
    assert result["runs"][0]["observed_rows"] == 511 and result["scan_rows"] is None


@pytest.mark.asyncio
async def test_refuse_stale_card_and_no_history_when_session_setting_is_off(hr_data, monkeypatch):
    from app.gateway.dispatching import choices, learning
    from app.gateway.routers import agents as agents_api
    from sinopharm.persistence.intelligence_router import choice_cards

    monkeypatch.setattr(agents_api, "_require_agents_api_enabled", lambda: None)
    sf, _ = await prepare(hr_data, monkeypatch)
    prompt = choices.Prompt(text="成本分析", thread="t")
    req = request()
    card = await choices.offer(req, prompt)
    msg = SimpleNamespace(content=prompt.text, additional_kwargs={"sc_dispatch_choice": card["items"][0]["token"]})
    selected = await runtime.admit(req, msg, "t", "", preferences=SimpleNamespace(chat_history_turns=0))
    assert selected.skill and not selected.thread and not selected.signal_stamp
    card = await choices.offer(req, prompt)
    async with sf.begin() as db:
        await db.execute(choice_cards.update().values(expires_at=now() - timedelta(seconds=20)))
    with pytest.raises(HTTPException) as err:
        await choices.consume(req, prompt.text, "t", "", card["items"][0]["token"])
    assert err.value.status_code == 409
    await learning.clean_expired()
    async with sf() as db:
        entries = (await db.execute(sa.select(choice_cards))).mappings().all()
        assert {row["outcome"] for row in entries} == {"selected", "expired"}
        assert all(not row["members"] and not row["binding"] for row in entries)
    stats = (await manager.dashboard(directory()))["behavior"]["cards"]
    assert stats == dict(issued=2, selected=1, pending=0, expired=1)


def test_thread_and_template_partitions_are_shared_by_all_classifiers():
    from app.gateway.dispatching.learning import curated

    def example(id, question, thread="", validation=False):
        return dict(id=id, question=question, _thread=thread, validation=validation, approved=True, agent_id="h", app_id="hr", intent="route", skill="cost")

    items = [
        example("a", "华东今年", "same"),
        example("b", "历史成本", "same", True),
        example("c", "2026年预算"),
        example("d", "2025年预算", validation=True),
        example("e", "市场费用", "hold"),
        example("f", "材料成本", "hold"),
        example("g", "制造费用"),
    ]
    assert {r["id"] for r in curated(items, directory(), {"e"})} == {"b", "d", "g"}


@pytest.mark.asyncio
async def test_feedback_scope_uniqueness_and_explicit_vote(hr_data, monkeypatch):
    from app.enterprise.router_v3.reward_scorer import sync_vote
    from app.gateway.dispatching import behavior
    from app.gateway.organization.result_scope import digest

    sf, agents = await prepare(hr_data, monkeypatch)
    trace = dict(user_id="admin", thread_id="one", agent_id="h", skill="cost", state="skill", version="", score=1, context={"app": "hr", "verified_delivery": {"receipt": digest("receipt")}})
    async with sf.begin() as db:
        await db.execute(traces.insert().values(**trace, id="report"))
    payload = dict(app="hr", agent="h", skill="cost")
    assert not await behavior.signal("admin", "", "download", proof="unrelated", **payload)
    assert await behavior.signal("admin", "", "download", proof="receipt", **payload)
    assert not await behavior.signal("admin", "", "download", proof="receipt", **payload)
    async with sf.begin() as db:
        assert (await behavior.summary(db, agents))["review"] == {"report": "review_positive"}
        await db.execute(traces.insert().values(**trace, id="another"))
    assert not await behavior.signal("admin", "", "download", proof="receipt", **payload)
    assert await behavior.signal("admin", "report", "cancel")
    async with sf() as db:
        assert (await behavior.summary(db, agents))["review"] == {"report": "conflict"}
    await sync_vote("admin", "report", -1)
    dashboard = await manager.dashboard(agents)
    assert dashboard["behavior"]["signals"].get("conflict") == 1
    event = next(r for r in dashboard["events"] if r["id"] == "report")
    assert event["signal"] == "conflict"
    assert event["feedback"]["chat"] == "wrong" and event["feedback"]["actions"] == ["cancel", "download"]


@pytest.mark.asyncio
async def test_calibrated_low_margin_singleton_requests_confirmation(hr_data, monkeypatch):
    from app.gateway.dispatching import choices

    await prepare(hr_data, monkeypatch)

    async def single(*args, **kwargs):
        return engine.Choice(state="ambiguous", routing_tier="bge", options=["f/finance"])

    monkeypatch.setattr(runtime, "plan", single)
    result = await choices.offer(request(), choices.Prompt(thread="t", text="成本分析"))
    assert [x["skill"] for x in result["items"]] == ["finance"]


@pytest.mark.asyncio
async def test_staff_chat_endpoint_to_admission(hr_data, monkeypatch):
    from fastapi import FastAPI, Request
    from httpx import ASGITransport, AsyncClient
    from langchain_core.messages import HumanMessage

    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import agents as agents_api
    from app.gateway.routers import skill_studio

    await prepare(hr_data, monkeypatch)
    monkeypatch.setattr(agents_api, "_require_agents_api_enabled", lambda: None)
    from app.gateway.organization.runtime_policy import system_policy
    from sinopharm.persistence.user.model import UserPreferenceRow

    async with hr_data[2].begin() as db:
        connection = await db.connection()
        for table in (UserPreferenceRow.__table__, system_policy):
            await connection.run_sync(lambda conn, t=table: t.create(conn, checkfirst=True))
    site = FastAPI()
    site.include_router(skill_studio.router)
    login = hr_data[0]["branch"]

    @site.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.user = login
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    async with AsyncClient(transport=ASGITransport(app=site), base_url="http://test") as client:
        body = {"thread": "web-thread", "reference": "", "text": "成本分析"}
        path = "/api/v1/skill-studio/route-options"
        resp = await client.post(path, json=body)
        assert resp.status_code == 200 and "no-store" in resp.headers["cache-control"]
        assert {x["skill"] for x in resp.json()["items"]} == {"cost", "finance"}
        chosen = resp.json()["items"][0]
        message = HumanMessage(content=body["text"], additional_kwargs={"sc_dispatch_choice": chosen["token"]})
        route = await runtime.admit(request(str(login.id)), message, body["thread"], "")
        assert route.skill == chosen["skill"] and route.operation == "selection"
        assert message.content == body["text"]
        assert (await client.post(path, json={**body, "text": "你好"})).json() is None
        with pytest.raises(HTTPException):
            await runtime.admit(request(str(login.id)), message, body["thread"], "")


@pytest.mark.asyncio
async def test_real_bge_sqlite_roundtrip_when_enabled(hr_data, monkeypatch):
    """需显式选择本地模型。既不下载文件，也不连接外库。"""
    import os

    if os.getenv("SC_TEST_LOCAL_BGE") != "1":
        pytest.skip("仅在显式指定本地编码器时执行")
    from app.enterprise.router_v3 import ranker, routing
    from app.gateway.dispatching import learning
    from scripts.benchmark import routing_lab
    from sinopharm.persistence.intelligence_router import samples

    sf, _ = await prepare(hr_data, monkeypatch, train_gated=True)
    agents = routing_lab.directory()
    rows = routing_lab.corpus()
    async with sf.begin() as db:
        await db.execute(samples.insert(), [dict(r, fingerprint=r["id"]) for r in rows])
    info = await manager.train(agents)
    assert info["summary"]["projection"]["sizes"][-1] == 36
    async with sf() as db:
        cfg, active, _ = await manager.policy(db)
        row = (await db.execute(sa.select(models).where(models.c.id == info["id"]))).mappings().one()
        assert row["status"] == "candidate" and not active
        await learning.verify(db, row, agents)
        assert row["weights"]["gated"]["encoder"] == ranker.encoder_stamp()
    hits = 0
    valid = [r for r in rows if r["validation"]]
    for r in valid:
        choice = await routing.select(r["question"], agents, cfg, row["weights"])
        assert not choice.invalid_plan and choice.routing_tier == "bge"
        hits += int(choice.skill == r["skill"] and choice.agent == r["agent_id"])
    assert hits == info["summary"]["validation"]["correct"]
    assert (await manager.train(agents)) == dict(id=info["id"], reused=True)
    async with sf.begin() as db:
        await db.execute(samples.update().where(samples.c.id == "2").values(approved=False))
        with pytest.raises(ValueError, match="审批"):
            await learning.verify(db, row, agents)
