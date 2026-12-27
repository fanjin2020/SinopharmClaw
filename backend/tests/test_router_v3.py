"""调度第三版验收。只使用临时库、受控执行器和本地推理替身。"""

import asyncio
import json

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from pydantic import ValidationError

from app.enterprise.router_v3 import regression_gate, reward_scorer, sandbox_replay
from app.enterprise.router_v3.dag_executor import execute
from app.enterprise.router_v3.schemas import Plan, Step, build_constrained_dag_schema, validate
from app.gateway.dispatching import engine, manager, runtime
from sinopharm.persistence.intelligence_router import TABLES, dpo_pairs, traces

hr_data = fixtures.hr_data


def directory():
    return [engine.Agent(k, k, k, k, {s: s}, reference=k, sources={k: [s]}, source_kinds={k: kind}, signatures={k: "v1"}) for k, s, kind in [("hr", "staff", "database"), ("fin", "sales", "api"), ("news", "policy", "web_reference")]]


def step(n=1):
    a = directory()[n - 1]
    return Step(step_id=f"s{n}", target=f"{a.app}::{a.id}::{next(iter(a.skills))}", source_kind=a.source_kinds[a.id], source_id=a.id, depends_on=[])


def plan(*steps):
    return Plan(mode="single" if len(steps) == 1 else "multi_app_parallel", steps=list(steps))


async def fresh():
    return directory()


@pytest.mark.asyncio
async def test_zero_privilege_escalation():
    schema = build_constrained_dag_schema(directory())
    assert "payroll-report" not in json.dumps(schema)
    calls = []

    async def never(item, parents):
        calls.append(item)
        return {"outcome": "ok"}

    for forged in [dict(target="hr::hr::payroll-report"), dict(source_kind="api"), dict(source_id="fin")]:
        output = await execute(plan(step().model_copy(update=forged)), fresh, never)
        assert output.outcome == "denied" and not output.internal_data_blocks and not calls

    async def revoked():
        return []

    assert (await execute(plan(step()), revoked, never)).outcome == "denied"
    assert not calls


def test_constrained_decoding_no_hallucination():
    schema = build_constrained_dag_schema(directory())
    assert "super_admin_sql_dump" not in json.dumps(schema)
    with pytest.raises(ValueError):
        validate(plan(step().model_copy(update={"target": "super_admin_sql_dump"})), directory())
    with pytest.raises(ValidationError):
        Plan(mode="multi_app_dag", steps=[step().model_copy(update={"depends_on": ["s2"]}), step(2).model_copy(update={"depends_on": ["s1"]})])
    with pytest.raises(ValidationError):
        Plan(mode="multi_app_dag", steps=[step(), step(3).model_copy(update={"depends_on": ["s1"]})])
    with pytest.raises(ValidationError):
        Plan.model_validate({**plan(step()).model_dump(), "sql": "不允许自由指令"})


@pytest.mark.asyncio
async def test_multi_app_parallel_and_web_isolation():
    entered = set()
    barrier = asyncio.Event()

    async def run(item, parents):
        assert not parents
        entered.add(item.step_id)
        if len(entered) == 3:
            barrier.set()
        await asyncio.wait_for(barrier.wait(), 1)
        return {"outcome": "ok", "data": item.step_id}

    result = await execute(plan(step(), step(2), step(3)), fresh, run)
    assert [b["data"] for b in result.internal_data_blocks] == ["s1", "s2"]
    assert [b["data"] for b in result.external_ref_blocks] == ["s3"]


@pytest.mark.asyncio
@pytest.mark.parametrize("success, retries", [(True, 1), (False, 2)])
async def test_l0_bounded_self_healing(success, retries):
    calls = []

    async def run(item, parents):
        calls.append(item)
        return {"outcome": "ok" if success and len(calls) > 1 else "condition"}

    async def replan(previous, outcome):
        assert outcome == "condition"
        return previous

    result = await execute(plan(step()), fresh, run, replan=replan)
    assert result.l0_retries == retries and len(calls) == 1 + retries
    assert (result.outcome == "ok") == success


@pytest.mark.asyncio
async def test_reward_and_dpo_pipeline(hr_data):
    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    agents = directory()
    sample = manager.Sample(question="查看团队梯队结构", agent_id="hr", skill="staff")
    async with sf.begin() as db:
        await (await db.connection()).run_sync(lambda conn: TABLES[0].metadata.create_all(conn, tables=list(TABLES)))
    key = (await manager.sample(sample, agents))["id"]
    await manager.review(key, True, agents)
    async with sf.begin() as db:
        await db.execute(
            traces.insert().values(
                id="r1", thread_id="", user_id=uid, agent_id="fin", skill="sales", score=0.8, state="skill", version="", context={"app": "fin", "sample_id": key, "sample_revision": 2}, plan_json=plan(step(2)).model_dump()
            )
        )
        from sinopharm.persistence.intelligence import observations

        await db.execute(observations.insert().values(user_id=uid, app_id="hr", run_id="r1", outcome="miss", rating="wrong:skill", review="accepted", duration_ms=10))
        await reward_scorer.refresh(db, "r1", uid)
        row = (await db.execute(sa.select(traces))).mappings().one()
        assert row["failure_type"] == "WRONG_SKILL" and row["reward_score"] < 0.30

        async def replay(candidate, question):
            return candidate.steps[0].target == "hr::hr::staff" and question == sample.question

        assert await sandbox_replay.mine(db, agents, replay) == 1
        assert await sandbox_replay.mine(db, agents, replay) == 0
        pair = (await db.execute(sa.select(dpo_pairs))).mappings().one()
        assert pair["sandbox_verified"] and not pair["approved"]


def test_regression_gate_blocks_degradation():
    good = dict(golden_acc=0.93, dag_f1=0.96, cases_pass_rate=1, regression_fix_rate=0.9, recurrence_rate=0.01, auth_leak_count=0, invalid_json_count=0, p95_ms=60)
    assert regression_gate.check(good, good)["passed_gate"]
    for key, value in [("cases_pass_rate", 0.99), ("golden_acc", 0.92), ("auth_leak_count", 1), ("p95_ms", 67), ("invalid_json_count", 1), ("recurrence_rate", 0.03)]:
        assert not regression_gate.check({**good, key: value}, good)["passed_gate"]
    assert not regression_gate.check({}, good)["passed_gate"]


@pytest.mark.asyncio
async def test_real_plan_and_feedback_integration(hr_data, monkeypatch):
    from types import SimpleNamespace

    from app.enterprise.router_v3 import slm_planner
    from app.gateway.applications import experiences
    from sinopharm.persistence.applications import app_users
    from sinopharm.persistence.intelligence_router import anchors, options

    users, _, sf = await fixtures.setup(hr_data)
    uid = users["branch"]
    agents = directory()
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid)))

    async def catalog(*args):
        return agents

    monkeypatch.setattr(runtime, "catalog", catalog)

    async def select(*args, **kwargs):
        return plan(step()), 0.98

    monkeypatch.setattr(slm_planner, "plan_with_local_slm", select)
    async with sf.begin() as db:
        if not await db.scalar(sa.select(app_users.c.user_id).where(app_users.c.app_id == "hr", app_users.c.user_id == uid)):
            await db.execute(app_users.insert().values(app_id="hr", user_id=uid))
        await db.execute(options.insert().values(id=1, settings={"router_v3": True, "local_planner": True, "learn_routes": True}))
    text = "对比团队梯队结构"
    key = (await manager.sample(manager.Sample(question=text, agent_id="hr", skill="staff"), agents))["id"]
    await manager.review(key, True, agents)
    choice = await runtime.plan(request, text, thread="t1")
    assert choice.skill == "staff" and choice.routing_tier == "stage2_slm"
    await runtime.record(choice, "run")
    result = {"answer": "仅用于回归", "category": "aggregate", "query_context": {"source": "hr"}}
    await experiences.observe(uid, "hr", result, 42, run_id="run")
    async with sf.begin() as db:
        trace = (await db.execute(sa.select(traces))).mappings().one()
        assert trace["reward_score"] == 0.85 and text not in str(trace)
        assert not await db.scalar(sa.select(anchors.c.active))
        await reward_scorer.refresh(db, "run", uid, "good")
        assert not await db.scalar(sa.select(anchors.c.active))
        # 只有明确评价业务结果正确才会启用锚点。随后模拟同轮的另一条查询纠错。
        from sinopharm.persistence.intelligence import observations

        await db.execute(observations.insert().values(user_id=uid, app_id="hr", run_id="run", source_id="hr", outcome="ok", rating="good", duration_ms=10))
        await reward_scorer.refresh(db, "run", uid)
        assert await db.scalar(sa.select(anchors.c.active))
        await reward_scorer.refresh(db, "run", "someone_else", "wrong")
        assert await db.scalar(sa.select(anchors.c.active))
    assert (await runtime.plan(request, text)).routing_tier == "anchor"
    await experiences.feedback(uid, result["query_context"]["feedback_id"], experiences.Feedback(rating="wrong"))
    async with sf.begin() as db:
        assert not await db.scalar(sa.select(anchors.c.active))
    trained = await manager.train(agents)
    with pytest.raises(ValueError):
        await manager.activate(trained["id"], agents)


@pytest.mark.asyncio
async def test_no_slm_for_published_joint_or_manual_lock(monkeypatch):
    from dataclasses import replace

    from app.enterprise.router_v3 import routing, slm_planner

    captured = []

    async def bad(text, agents, *args, **kwargs):
        captured.extend(a.id for a in agents)
        return plan(step(2)), 0.99

    monkeypatch.setattr(slm_planner, "plan_with_local_slm", bad)
    cfg = manager.Policy(router_v3=True, local_planner=True)
    agents = directory()
    agents[0] = replace(agents[0], joints={"人均营收": ["hr", "fin"]})
    outcome = await routing.select("对比人均营收", agents, cfg)
    assert not captured and outcome.sources == ["hr", "fin"]
    locked = await routing.select("对比人员结构", agents, cfg, locked="hr")
    assert captured == ["hr"] and locked.agent != "fin" and locked.invalid_plan


@pytest.mark.parametrize("q", ["收入 １２３４５６７８", "工号 C1001", "密码 abcd", "token=123", "薪资 9,800元", "138 1234 5678", "工资 foo@example.com"])
def test_sensitive_feedback_never_becomes_sample(q):
    with pytest.raises(ValueError):
        manager.validate_question(q)


@pytest.mark.asyncio
async def test_admin_gate_shadow_activation_and_rollback(hr_data, monkeypatch):
    from datetime import UTC, datetime, timedelta

    import httpx
    from fastapi import FastAPI, Request

    from app.enterprise.router_v3 import rollout
    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.routers import intelligent_dispatch
    from sinopharm.persistence.intelligence_router import eval_runs, models

    _, _, sf = await fixtures.setup(hr_data)
    app = FastAPI()
    app.include_router(intelligent_dispatch.router)

    async def catalog(*args):
        return directory()

    monkeypatch.setattr(runtime, "catalog", catalog)

    @app.middleware("http")
    async def login(request: Request, call_next):
        request.state.user = hr_data[0][request.headers.get("x-user", "admin")]
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    root = "/api/v1/admin/dispatch"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for url in ["/dpo-pairs", "/eval-runs/trial"]:
            assert (await client.get(root + url, headers={"x-user": "branch"})).status_code == 403
        assert (await client.post(root + "/evolve/run")).json()["count"] == 0
        assert (await client.get(root + "/dpo-pairs")).json()["items"] == []
        assert (await client.put(root + "/policy", json={"settings": {"router_v3": True, "shadow_min_samples": 1, "shadow_app_minimums": {"hr": 1}}, "revision": 0})).status_code == 200
        agents = directory()
        q = manager.Sample(question="对比团队梯队结构", agent_id="hr", skill="staff")
        await manager.review((await manager.sample(q, agents))["id"], True, agents)
        key = (await manager.train(agents))["id"]
        body = dict(model_id=key, revision=1)
        report = (await client.post(root + "/eval-runs/" + key)).json()
        assert not report["passed_gate"] and report["failures"]
        assert (await client.post(root + "/shadow/start", json=body)).status_code == 422
        assert (await client.post(root + "/activate", json=body)).status_code == 422
        # 只在测试库替换评估证据，验证下游 24 小时和样本量约束。
        async with sf.begin() as db:
            assert (await rollout.latest(db, key))["report_json"] == report
            await db.execute(eval_runs.update().values(passed_gate=True, report_json={**report, "passed_gate": True, "failures": []}))
        assert (await client.post(root + "/shadow/start", json=body)).status_code == 200
        body["revision"] = 2
        assert (await client.post(root + "/activate", json=body)).status_code == 422
        async with sf.begin() as db:
            await db.execute(models.update().values(shadow_at=datetime.now(UTC) - timedelta(days=2)))
        assert (await client.post(root + "/activate", json=body)).status_code == 422
        from types import SimpleNamespace

        monkeypatch.setattr(runtime, "random", lambda: 0)
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="admin")))
        official = await runtime.plan(request, q.question)
        assert official.version == "" and official.shadow
        await runtime.record(official, "comparison")
        await asyncio.gather(*runtime._comparisons)
        state = (await client.get(root)).json()
        stats = state["versions"][0]["comparison"]
        assert stats["count"] == stats["rule_hits"] == 1
        assert not stats["ready"] and stats["effective"] == 0
        assert (await client.post(root + "/activate", json=body)).status_code == 422
        # 先验证差异率拦截，再用合成的一致计划验证人工切换与回滚。
        item = dict(status="complete", candidate=key, apps=["hr"], kind="single", ranked=True, rule_hit=False, invalid=False, plan=plan(step()).model_dump())
        for changed in (True, False):
            async with sf.begin() as db:
                await db.execute(traces.update().where(traces.c.shadow_version == key).values(shadow_plan_json=dict(item, changed=changed)))
            if changed:
                assert (await client.post(root + "/activate", json=body)).status_code == 422
        assert (await client.post(root + "/activate", json=body)).status_code == 200
        assert (await client.get(root)).json()["active"] == key
        assert (await client.post(root + "/rollback", json={"revision": 3})).status_code == 200
        assert (await client.get(root)).json()["active"] == ""


@pytest.mark.asyncio
async def test_inflight_revocation_discards_success_and_no_retry():
    agents = directory()

    async def latest():
        return agents

    async def revoke(item, parents):
        agents.clear()
        return {"outcome": "ok", "data": "不可见"}

    result = await execute(plan(step()), latest, revoke)
    assert result.outcome == "denied" and not result.internal_data_blocks and result.l0_retries == 0


@pytest.mark.asyncio
async def test_local_schema_and_logprobs(monkeypatch):
    import httpx

    from app.enterprise.router_v3 import slm_planner

    def reply(request):
        payload = json.loads(request.content)
        assert request.url.host == "127.0.0.1"
        assert "hr::hr::staff" in json.dumps(payload["response_format"])
        assert "payroll-report" not in json.dumps(payload["response_format"])
        choice = dict(finish_reason="stop", message={"content": plan(step()).model_dump_json()}, logprobs={"content": [{"logprob": -0.03}]})
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps({"choices": [choice]}).encode()))

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(reply), **kw))
    parsed, prob = await slm_planner.plan_with_local_slm("请统计员工", directory())
    assert parsed == plan(step()) and 0.96 < prob < 0.98


@pytest.mark.asyncio
async def test_0065_migration_preserves_history_and_downgrades(tmp_path):
    from alembic import command
    from sqlalchemy.ext.asyncio import create_async_engine

    from sinopharm.persistence import bootstrap
    from sinopharm.persistence.intelligence_router import models, samples

    engine_db = create_async_engine("sqlite+aiosqlite:///" + (tmp_path / "ledger.sqlite").as_posix())
    try:
        cfg = bootstrap._get_alembic_config(engine_db)
        await asyncio.to_thread(bootstrap._upgrade, cfg, "0064_employee_multi_account")
        async with engine_db.begin() as conn:
            await conn.exec_driver_sql("INSERT INTO sc_dispatch_events(id,user_id,thread_id,agent_id,skill,state,version,score,context,created_at) VALUES('run','u','t','a','s','skill','old',0.85,'{}',CURRENT_TIMESTAMP)")
            await conn.exec_driver_sql("INSERT INTO sc_dispatch_models(id,created_at,fingerprint,summary,weights) VALUES('old',CURRENT_TIMESTAMP,'fp','{}','{}')")
            await conn.exec_driver_sql("INSERT INTO sc_dispatch_policy(id,settings,active,revision,schedule_user) VALUES(1,'{}','old',1,'')")
        await asyncio.to_thread(bootstrap._upgrade, cfg, "head")
        async with engine_db.begin() as conn:
            assert (await conn.execute(sa.select(traces.c.routing_tier, traces.c.reward_score, traces.c.user_id, traces.c.elapsed_ms, traces.c.inherited))).one() == ("stage1", None, "u", None, False)
            await conn.execute(samples.insert().values(id="stop", intent="cancel", question="取消", fingerprint="stop", approved=True, agent_id="", app_id=""))
            assert (await conn.execute(sa.select(models.c.status, models.c.engine_type))).one() == ("active", "sc_router_2")
            indexes = await conn.run_sync(lambda c: sa.inspect(c).get_indexes("sc_query_observations"))
            assert any(i["column_names"] == ["run_id"] for i in indexes)
        await asyncio.to_thread(command.downgrade, cfg, "0064_employee_multi_account")
        async with engine_db.begin() as conn:
            assert (await conn.exec_driver_sql("SELECT id,approved FROM sc_dispatch_samples")).one() == ("stop", False)
            assert (await conn.exec_driver_sql("SELECT id,user_id,agent_id FROM sc_dispatch_events")).one() == ("run", "u", "a")
    finally:
        await engine_db.dispose()


@pytest.mark.asyncio
async def test_mixed_training_set_and_offline_configuration(hr_data, tmp_path):
    from app.enterprise.router_v3 import trainer_pipeline
    from scripts.train_router_lora import prepare
    from sinopharm.persistence.intelligence_router import anchors, samples

    _, _, sf = await fixtures.setup(hr_data)
    agents = directory()
    questions = [q for q in ["查看在岗员工人数", "查看员工人数变化", "员工人数结构", "人事分布统计", "分析年龄结构", "人力报告分析", "整理岗位结构", "团队梯队分析"] if not trainer_pipeline.held_out(q)]
    async with sf.begin() as db:
        for i, text in enumerate(questions[:4]):
            sample_id = str(i)
            await db.execute(samples.insert().values(id=sample_id, agent_id="hr", app_id="hr", skill="staff", question=text, fingerprint=sample_id, approved=True))
            common = dict(sample_id=sample_id, sample_revision=1, source_run_id="run-" + sample_id)
            if i < 2:
                await db.execute(
                    dpo_pairs.insert().values(
                        **common,
                        approved=True,
                        review="approved",
                        sandbox_verified=True,
                        failure_type="WRONG_SKILL",
                        prompt_messages=[dict(role="user", content=text)],
                        chosen_dag=plan(step()).model_dump(),
                        rejected_dag=plan(step(2)).model_dump(),
                        chosen_reward=1,
                        rejected_reward=0,
                    )
                )
            else:
                await db.execute(anchors.insert().values(**common, sanitized_query=text, fingerprint=sample_id, app_ids=["hr"], verified_dag=plan(step()).model_dump(), source_signatures={"hr": "v1"}, reward_score=0.95, embedding_json=[]))
        output = await trainer_pipeline.dataset(db, agents)
        assert len(output) == 5 and json.loads(output[-1]["chosen"]["value"])["mode"] == "general"
        assert trainer_pipeline.confusion(await trainer_pipeline.pairs(db, agents)) == {"hr/staff": ["fin/sales"]}
        await db.execute(samples.update().where(samples.c.id == "1").values(approved=False))
        with pytest.raises(ValueError):
            await trainer_pipeline.dataset(db, agents)
    source = tmp_path / "dataset.json"
    source.write_text(json.dumps(output), encoding="utf-8")
    (tmp_path / "config.json").write_text("{}")
    config = prepare(source, tmp_path, tmp_path / "training")
    assert json.loads(config.read_text("utf-8"))["stage"] == "dpo"


@pytest.mark.asyncio
async def test_failed_node_retries_only_and_does_not_change_authority():
    calls = []

    async def invoke(item, parents):
        calls.append(item.step_id)
        if item.step_id == "s2" and calls.count("s2") == 1:
            return dict(outcome="miss")
        return dict(outcome="ok")

    async def same(route, reason):
        return route

    result = await execute(plan(step(), step(2)), fresh, invoke, replan=same)
    assert result.outcome == "ok" and result.l0_retries == 1
    assert calls.count("s1") == 1 and calls.count("s2") == 2
    calls.clear()

    async def different(route, reason):
        return plan(step(3))

    assert (await execute(plan(step(2)), fresh, invoke, replan=different)).outcome == "denied"
    assert calls == ["s2"]


def test_network_confusion_is_reproducible():
    from app.gateway.dispatching import network

    labels = ["人事结构", "经营概况", "营收分析", "员工培训", "人员职位", "绩效评估", "费用管理"]
    items = [(str(i), v) for i, v in enumerate(labels)]
    weights = network.train(items, {"0": ["2", "4", "4", "unknown"]})
    assert weights == network.train(items, {"0": ["4", "2"]})
    assert weights != network.train(items)
    assert set(network.predict(weights, "人员职位", ["0", "1"])) <= {"0", "1"}


@pytest.mark.asyncio
async def test_malformed_local_output_stays_in_original_catalog(monkeypatch):
    import httpx

    from app.enterprise.router_v3 import routing

    original = httpx.AsyncClient

    def bad(request):
        return httpx.Response(200, stream=httpx.ByteStream(b'{"choices":[null]}'))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(bad), **kw))
    choice = await routing.select("对比人员结构", directory(), manager.Policy(router_v3=True, local_planner=True), locked="hr")
    assert choice.invalid_plan and choice.agent == "hr" and choice.routing_tier == "stage1"


def test_third_party_api_requires_explicit_internal_classification(monkeypatch):
    row = {"id": "finance-api", "kind": "api", "published": {"tables": {"x": {}}}}
    monkeypatch.delenv("SC_ROUTER_INTERNAL_API_IDS", raising=False)
    assert runtime.source_kind(row) == "external_api"
    monkeypatch.setenv("SC_ROUTER_INTERNAL_API_IDS", "finance-api")
    assert runtime.source_kind(row) == "api"
    assert runtime.source_kind({**row, "published": None}) == "external_api"
    assert runtime.source_kind({**row, "kind": "web"}) == "web_reference"
