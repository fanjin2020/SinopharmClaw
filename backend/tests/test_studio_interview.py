"""使用合成目录核对多轮访谈。模型和执行预检均隔离，不接触业务数据。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.gateway.skill_studio import authoring
from app.gateway.skill_studio.contracts import Blueprint, Interview, Save


def asset(key="sales", name="月销售", version=1):
    return {"id": key, "name": name, "version": version, "groups": ["公司"], "meaning": f"合成指标第{version}版", "unit": "万元", "closed_through": "2026-11"}


def local(msg, current=None, options=None):
    options = options or [asset()]
    return authoring.local_suggestion(msg, current.model_dump() if current else {}, current, options, {(a["id"], a["version"]): a for a in options})


@pytest.fixture
def directory(monkeypatch):
    options = [asset()]

    @asynccontextmanager
    async def session():
        yield object()

    async def enrich(db, app, choices):
        return choices

    monkeypatch.setattr(authoring.access, "session", lambda: session)
    monkeypatch.setattr(authoring.access, "require", AsyncMock())
    monkeypatch.setattr(authoring.assets, "listing", AsyncMock(return_value=options))
    monkeypatch.setattr(authoring.assets, "prepare", AsyncMock())
    monkeypatch.setattr(authoring, "enrich_options", enrich, raising=False)
    monkeypatch.setattr(authoring, "advise", AsyncMock(return_value=SimpleNamespace(reason="MODEL_DISABLED", suggestion=None)), raising=False)
    monkeypatch.delenv("SC_STUDIO_MODEL_AUTHORING", raising=False)
    return options


async def ask(message, **kwargs):
    return await authoring.interview("author", "app", Interview(message=message, **kwargs))


@pytest.mark.parametrize("text", ["前100名", "top 801", "前零名", "前五名及后5名", "top 5 and bottom 10"])
def test_constraints_never_silently_truncate(text):
    with pytest.raises(ValueError):
        local("按公司看月销售，" + text)


def test_consecutive_changes_keep_ranking_presentation_and_examples_consistent():
    first, _ = local("按公司看月销售，前五名，同比")
    assert first.steps[0].limit == 5
    assert any("前5名" in rule for rule in first.rules)
    revised, comparison = local("不要排名，改成环比", first)
    assert comparison == "环比"
    assert revised.steps[0].ranking == ""
    assert not any(s in revised.model_dump_json() for s in ("前五名", "前5名", "同比"))
    assert all(any("环比" in text for text in lines) for lines in (revised.questions, revised.rules))
    third, _ = local("改成柱状图，倒数十二名", revised)
    assert third.steps[0].chart == "bar"
    assert third.steps[0].limit == 12 and third.steps[0].ranking == "bottom"
    assert any("后12名" in rule for rule in third.rules)
    assert any("环比" in rule for rule in third.rules)
    final, comparison = local("不要比较，也不要排名", third)
    assert comparison == "" and "环比" not in final.model_dump_json()
    assert "后12名" not in final.model_dump_json()


@pytest.mark.asyncio
async def test_partial_draft_and_explicit_choice_are_locked_before_lookup(directory):
    directory.extend([asset(version=2), asset("people", "期末人数")])
    editing = {"title": "", "purpose": "", "steps": [{"asset_id": "people", "version": 1, "chart": "bar"}]}
    with pytest.raises(ValidationError):
        Save(body=editing)
    prompt = "再加月销售"
    result = await ask(prompt, editing=editing)
    assert "proposal" not in result
    assert {c["version"] for c in result["candidates"]} == {1, 2}
    assert all(c["groups"] == ["公司"] and c["closed_through"] == "2026-11" and "meaning" in c for c in result["candidates"])
    choice = {"asset_id": "sales", "version": 2}
    result = await ask(prompt, editing=editing, selections=[choice])
    proposal = Blueprint.model_validate(result["proposal"])
    assert [(s.asset_id, s.version, s.chart) for s in proposal.steps] == [("people", 1, "bar"), ("sales", 2, "table")]
    assert "steps" in result["changed_fields"]
    result = await ask("月销售改成柱状图", current=proposal)
    assert result["proposal"]["steps"][1]["version"] == 2
    assert "proposal" not in await ask(prompt, current=proposal, selections=[dict(choice, version=1)])
    directory.pop(1)
    for circumstances in (dict(current=proposal), dict(editing=editing, selections=[choice])):
        result = await ask(prompt, **circumstances)
        assert "proposal" not in result and "不可用" in result["message"]


@pytest.mark.asyncio
async def test_unmatched_request_keeps_partial_draft_and_never_invents_indicator(directory):
    directory.extend([asset("staff", "在岗人数"), asset("pay", "工资实发"), asset("income", "营业收入")])
    result = await ask("加人工成本", editing={"steps": [{"asset_id": "staff", "version": 1}]})
    assert any("人工成本" in item for item in result["unmet"])
    assert "proposal" not in result
    result = await ask("按公司看在岗人数和人工成本，同比")
    assert any("人工成本" in item for item in result["unmet"])
    assert [s["asset_id"] for s in result["proposal"]["steps"]] == ["staff"]
    assert result["source"] == "local"


@pytest.mark.asyncio
async def test_custom_text_protected_cases_retained_and_conflicts_reported(directory):
    from app.gateway.skill_studio.interview_sync import publication_conflicts

    original, _ = local("按公司看月销售，前五名，同比")
    draft = original.model_dump()
    draft["rules"].append("只展示前五名，必须标明差额。")
    draft["questions"] = ["各公司同比怎么样"]
    draft["cases"] = [{"month": "2026-11", "expected": "pending"}]
    update = await ask("取消排名，改成环比", current=draft, manual_fields=["questions"])
    assert "只展示前五名，必须标明差额。" in update["proposal"]["rules"]
    assert set(update["conflict_fields"]) == {"rules", "questions"}
    assert update["proposal"]["questions"] == draft["questions"]
    assert update["proposal"]["cases"] == draft["cases"]
    assert any("复测" in item for item in update["checks"])
    assert publication_conflicts(Blueprint.model_validate(update["proposal"]))
    assert not publication_conflicts(original)


@pytest.mark.asyncio
async def test_trial_comparison_never_rewrites_draft_or_ignores_other_changes(directory):
    from app.gateway.skill_studio.interview_sync import execution_guidance

    body, _ = local("按公司看月销售，前5名，同比")
    preview = await ask("改成环比", current=body, scope="trial")
    assert preview["scope"] == "trial" and preview["comparison"] == "环比"
    assert preview["changed_fields"] == ["comparison"]
    assert preview["proposal"] == body.model_dump()
    guidance = execution_guidance(body, "环比")
    assert "同比" not in str(guidance)
    assert "环比" in str(guidance) and "前5名" in str(guidance)
    assert "同比" in body.model_dump_json()
    invalid = await ask("取消排名，改成环比", current=body, scope="trial")
    assert "proposal" not in invalid and "草稿" in invalid["message"]


@pytest.mark.asyncio
async def test_revision_and_choice_belong_to_authorized_draft(directory, monkeypatch):
    from app.gateway.skill_studio import workflow

    body, _ = local("按公司看月销售")
    owned = AsyncMock(return_value={"body": body.model_dump()})
    monkeypatch.setattr(workflow, "owned", owned)
    result = await ask("改成环比", draft_id="d", revision=2)
    assert result["revision"] == 2 and result["proposal"]["steps"][0]["asset_id"] == "sales"
    assert owned.await_count == 2
    assert all(c.args[1:] == ("author", "app", "d", 2) and c.kwargs["latest"] for c in owned.await_args_list)
    with pytest.raises(ValidationError):
        Interview(message="改成环比", editing={}, current=body)
    with pytest.raises(ValidationError):
        Interview(message="改成环比", draft_id="d", revision=0)
    with pytest.raises(ValidationError):
        Interview(message="改成环比", editing={"passed": True})


@pytest.mark.asyncio
async def test_untrusted_model_and_timeout_cannot_override_authorized_choices(directory, monkeypatch):
    prior, _ = local("按公司看月销售，同比")
    directory.append(asset(version=2))
    prompt = "帮我分析月销售的变化原因，调整成环比并展示前五名"
    denied = authoring.DraftSuggestion(steps=[{"asset_id": "sales", "version": 2, "group": "公司"}])
    mocked = AsyncMock(return_value=SimpleNamespace(suggestion=denied, reason=None))
    monkeypatch.setattr(authoring, "advise", mocked)
    result = await ask(prompt, current=prior)
    assert "proposal" not in result and result["reason"] == "MODEL_REJECTED"
    mocked.return_value = SimpleNamespace(suggestion=None, reason="MODEL_TIMEOUT")
    fallback = await ask(prompt, current=prior)
    assert fallback["source"] == "local" and fallback["reason"] == "MODEL_TIMEOUT" and fallback["retryable"]
    assert fallback["proposal"]["steps"][0]["version"] == 1
    assert fallback["proposal"]["steps"][0]["limit"] == 5 and fallback["comparison"] == "环比"
    assert "同比" not in str(fallback["proposal"])
    assert "不可用" in fallback["message"]


@pytest.mark.asyncio
async def test_version_in_text_cannot_silently_resolve_to_another_version(directory):
    assert "proposal" not in await ask("月销售 V2")
    directory.append(asset(name="月销售收入", version=2))
    response = await ask("月销售与月销售收入")
    assert "proposal" not in response and "版本" in response["message"]


@pytest.mark.asyncio
async def test_negative_requirements_combined_edits_and_missing_first_item(directory):
    directory.extend([asset("staff", "人数"), asset("income", "营业收入")])
    original = await ask("按公司看月销售，不要人数")
    assert [s["asset_id"] for s in original["proposal"]["steps"]] == ["sales"]
    before = await ask("月销售和营业收入")
    after = await ask("删除月销售，增加人数", current=before["proposal"])
    assert [s["asset_id"] for s in after["proposal"]["steps"]] == ["income", "staff"]
    assert "月销售" not in str(after["proposal"])
    partial = await ask("人工成本和月销售")
    assert partial["can_request_metric"] and any("人工成本" in line for line in partial["unmet"])
    assert [s["asset_id"] for s in partial["proposal"]["steps"]] == ["sales"]
    assert (await ask("按公司看月销售前一百名"))["can_request_metric"] is False
    missing = await ask("加人工成本")
    assert missing["can_request_metric"] and any("人工成本" in line for line in missing["unmet"])


@pytest.mark.asyncio
async def test_inexpressible_trial_filters_never_appear_applied(directory):
    initial, _ = local("按公司看月销售")
    changed = await ask("月销售改成环比，仅限甲公司，限定为2026年11月", current=initial)
    assert not changed["can_request_metric"]
    assert any("公司" in item for item in changed["unmet"]) and any("2026年11月" in item for item in changed["unmet"])
    for prompt in ("仅对甲公司做同比", "切换2026年11月并改为环比", "只看甲公司，改环比"):
        temporary = await ask(prompt, current=initial, scope="trial")
        assert "proposal" not in temporary and temporary["unmet"]


@pytest.mark.asyncio
async def test_model_clarification_does_not_reveal_catalog_after_wait(directory, monkeypatch):
    async def clarify(*args):
        directory.clear()
        return SimpleNamespace(suggestion=authoring.DraftSuggestion(clarification="请确认具体口径。"), reason=None)

    monkeypatch.setattr(authoring, "advise", clarify)
    answer = await ask("按公司看月销售同比")
    assert "proposal" not in answer and not answer.get("candidates")


@pytest.mark.asyncio
async def test_manual_fields_and_explicit_edits_do_not_get_replaced_by_model(directory):
    first, _ = local("按公司看月销售，前五名，同比")
    draft = first.model_dump()
    draft["purpose"] = "只对比选定月份，必须保留原始单位。"
    draft["rules"] = ["请只展示前五名。"]
    changed = await ask("取消排名，改为环比", current=draft, manual_fields=["purpose", "rules"])
    assert changed["proposal"]["rules"] == draft["rules"]
    assert changed["proposal"]["purpose"] == draft["purpose"]
    assert "rules" in changed["conflict_fields"]
    assert "环比" in str(changed["proposal"]["questions"])


@pytest.mark.asyncio
async def test_selected_ambiguity_keeps_unmet_second_intent_and_does_not_expose_aliases(directory):
    directory.extend([asset("monthly", "月均在岗人数"), asset("final", "期末在岗人数")])
    directory[-1]["definitions"] = ["不公开字段"]
    prompt = "按公司做一份2026年11月的人力月报，比较人数和人工成本的同比变化，不列个人明细。"
    result = await ask(prompt)
    assert {a["id"] for a in result["candidates"]} == {"monthly", "final"}
    assert "不公开字段" not in str(result)
    result = await ask(prompt, selections=[{"asset_id": "final", "version": 1}])
    assert [s["asset_id"] for s in result["proposal"]["steps"]] == ["final"]
    assert any("人工成本" in item for item in result["unmet"])
    assert any("2026年11月" in item for item in result["unmet"])


def test_explicit_handwritten_chart_constraint_survives_and_blocks_conflicting_publication():
    from app.gateway.skill_studio.interview_sync import publication_conflicts

    original, _ = local("按公司看月销售，用折线图")
    original.rules.append("必须使用折线图展示。")
    changed, _ = local("改成柱状图", original)
    assert changed.steps[0].chart == "bar" and original.rules[-1] in changed.rules
    assert not publication_conflicts(original)
    assert any("图表" in issue for issue in publication_conflicts(changed))


def test_negative_comparison_label_is_not_a_publication_conflict():
    from app.gateway.skill_studio.interview_sync import publication_conflicts

    original, _ = local("按公司看月销售，做环比")
    original.rules.append("不要同比，未结账时标明缺数。")
    assert not publication_conflicts(original)
