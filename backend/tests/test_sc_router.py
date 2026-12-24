"""本地调度模型的离线训练、授权边界与多轮识别。"""

import hashlib
import json

import pytest

from app.gateway.dispatching import engine, manager, runtime


def directory():
    return [
        engine.Agent("a", "hr", "人力顾问", "人力资源", {"staff": "人员结构 离职人数", "pay": "薪酬总额 工资总额"}),
        engine.Agent("b", "fin", "财务顾问", "财务分析", {"rev": "营业收入 营收增速"}),
    ]


def row(q, agent, skill, hold=False):
    return manager.values_for(manager.Sample(question=q, agent_id=agent, skill=skill, validation=hold), directory())


def test_offline_training_reproducible_and_holdout_isolated():
    rows = [row("到手的钱按月展示", "a", "pay"), row("上月到手的钱", "a", "pay"), row("按月看进账总额", "b", "rev"), row("看看进账总额", "b", "rev")]
    held = row("只在验证中出现的标记", "a", "pay", True)
    model, report = manager.build([*rows, held], directory(), manager.Policy())
    assert model["schema"] == 2 and model["network"]["vectors"]
    assert model == manager.build(rows, directory(), manager.Policy())[0]
    assert model == json.loads(json.dumps(model))
    assert not set(engine.features(held["question"])).intersection(model["idf"])
    assert hashlib.sha256(engine.clean(held["question"]).encode()).hexdigest() not in model["exact"]
    assert report["validation"]["total"] == report["centroid"]["total"] == report["baseline"]["total"] == 1
    assert report["model_bytes"] > 0 and report["size"] == 4
    assert "进账" not in json.dumps(model, ensure_ascii=False)
    from app.gateway.dispatching import network

    scores = network.predict(model["network"], "能看下到手的钱吗", {"a/pay", "b/rev"})
    assert scores["a/pay"] > 0.44 and scores["a/pay"] > scores.get("b/rev", 0)
    assert "a/pay" not in network.predict(model["network"], "上月到手的钱", {"b/rev"})
    assert not network.predict(model["network"], "外太空的星系", {"a/pay", "b/rev"})
    assert not engine.route("上月到手的钱", [engine.Agent("a", "hr", "人力顾问", "", {})], model=model).skill
    assert not engine.route("上月到手的钱", [engine.Agent("a", "ops", "运营", "", {"pay": ""})], model=model).skill


def test_one_category_does_not_force_unrelated_messages():
    model, brief = manager.build([row("看看进账总额", "b", "rev")], directory(), manager.Policy())
    assert not model["network"] and brief["validation"]["total"] == 0
    assert engine.route("今天的路况呢", directory(), model=model).state == "unmatched"
    assert engine.route("看看进账总额", directory(), model=model).skill == "rev"
    assert engine.route("看看进账总额", directory(), model=engine.fit([row("看看进账总额", "b", "rev")])).skill == "rev"


def test_followup_topic_change_and_multiple_tasks():
    agents = directory()
    first = engine.route("2026年公司编码61003的工资总额", agents)
    nxt = engine.route("那去年呢", agents, previous=first.context())
    assert nxt.inherited and nxt.period == "去年" and nxt.company == "公司编码61003" and nxt.skill == "pay"
    assert not engine.route("那去年呢", agents, previous=first.context(), inherit=False).agent
    assert not engine.route("北京的房价呢", agents, previous=first.context()).agent
    assert not engine.route("那上月营业收入呢", agents, previous=first.context()).company
    for q in ("工资总额和营业收入", "查工资总额，同时分析离职人数"):
        choice = engine.route(q, agents)
        assert choice.state == "multi_task" and not choice.agent and not choice.skill
        assert len(choice.tasks) == 2 and all(t["skill"] for t in choice.tasks)
    assert engine.route("工资总额和营业收入", agents, locked="a").agent == "a"
    assert engine.route("工资总额和薪酬总额", agents).skill == "pay"


def test_only_published_permitted_source_terms():
    source = {
        "name": "人力数据",
        "id": "db",
        "kind": "database",
        "config": {},
        "permissions": {"t"},
        "columns": {("t", "x"): {"aggregate"}, ("t", "z"): {"detail"}, ("other", "w"): {"aggregate"}},
        "published": {
            "tables": {"t": {"enabled": True, "fields": {"x": {"enabled": True, "label": "在岗人数", "aliases": "在册人数，雇员规模"}, "y": {"enabled": True, "label": "保密项"}, "z": {"enabled": False, "label": "禁用项"}}}},
            "metrics": [{"name": "人员总量", "table": "t", "field": "x"}, {"name": "未授权指标", "table": "other", "field": "w"}],
        },
    }
    tags = runtime.available_sources([source])["db"]
    assert {"在岗人数", "雇员规模", "人员总量"} <= set(tags)
    assert not {"禁用项", "保密项", "未授权指标"}.intersection(tags)
    agent = engine.Agent("a", "hr", "人力", "", {}, sources={"db": tags})
    assert engine.route("按省比较雇员规模", [agent]).sources == ["db"]


@pytest.mark.asyncio
async def test_multi_clarification_short_circuits_tools():
    from sinopharm.agents.middlewares.dispatch_clarification import DispatchClarificationMiddleware

    async def unexpected(_):
        pytest.fail("澄清时不应请求模型或发起取数")

    res = await DispatchClarificationMiddleware("multi_task").awrap_model_call(None, unexpected)
    assert "先" in res.result[0].content and not res.result[0].tool_calls


def test_shared_app_dictionary_cannot_erase_skill_evidence():
    shared = {"source": ["人员结构", "营业收入"]}
    agents = [engine.Agent("a", "app", "顾问甲", "", {"staff": "人员结构"}, sources=shared), engine.Agent("b", "app", "顾问乙", "", {"sale": "营业收入"}, sources=shared)]
    assert engine.route("按月计算各公司营业收入并做一份简报", agents).skill == "sale"
    assert engine.route("工资总额和营业收入", [engine.Agent("sales", "fin", "财务", "", {}, joints={"工资总额和营业收入": ["s1", "s2"]}), directory()[0]]).sources == ["s1", "s2"]


def test_dictionary_alias_revocation_and_changed_snapshot():
    from app.gateway.applications.federation import signature

    pub = {"tables": {"m": {"enabled": True, "fields": {"amount": {"label": "金额", "enabled": True}}}}, "metrics": [{"name": "营业收入", "table": "m", "field": "amount"}]}
    src = {"id": "sid", "name": "财务数据库", "config": {}, "permissions": {"m"}, "kind": "database", "published": pub, "columns": {("m", "amount"): {"aggregate"}}}
    aliases = [dict(source_id="sid", metric="营业收入", signature=signature(pub), alias="总进账")]
    assert "总进账" in runtime.available_sources([src], aliases)["sid"]
    assert "总进账" not in runtime.available_sources([{**src, "columns": {}}], aliases)["sid"]
    assert "总进账" not in runtime.available_sources([{**src, "published": {**pub, "revision": 12}}], aliases)["sid"]


def test_locked_and_explicit_identity_avoid_inheriting_other_skill():
    prev = engine.route("2026年离职人数", directory())
    for text in ("你是谁", "我是谁", "你好", "写首诗吧", "这是哪里的风景呢"):
        assert not engine.route(text, directory(), previous=prev.context()).agent
    assert not engine.route("那去年呢", [engine.Agent("a", "hr", "人力", "", {})], previous=prev.context()).agent
    assert engine.route("薪酬总额和营业收入", directory(), locked="b").skill == "rev"


def test_time_only_variant_in_validation_is_reported():
    rows = [row("今年到手总额", "a", "pay"), row("去年到手总额", "a", "pay", True), row("年度人员概要", "a", "staff", True)]
    model, brief = manager.build(rows, directory(), manager.Policy())
    assert brief["same_features"] == 1
    assert brief["validation"]["total"] == 2
    assert len(model["exact"]) == 1


def test_formula_requires_all_live_inputs():
    source = {
        "name": "业绩库",
        "id": "db",
        "kind": "database",
        "config": {},
        "permissions": {"t"},
        "columns": {("t", "x"): {"aggregate"}, ("t", "y"): {"aggregate"}},
        "published": {
            "tables": {"t": {"enabled": True, "fields": {"x": {"enabled": True}, "y": {"enabled": True}}}},
            "metrics": [{"name": "销售额", "table": "t", "field": "x"}, {"name": "支出额", "table": "t", "field": "y"}, {"name": "净额", "formula": "[销售额]-[支出额]"}],
        },
    }
    assert "净额" in runtime.available_sources([source])["db"]
    source["columns"].pop(("t", "x"))
    assert "净额" not in runtime.available_sources([source])["db"]
