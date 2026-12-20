"""字段审核、模型建议及重新进入草稿的回归用例，全部使用隔离数据。"""

import json

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
import test_semantic_analysis as business
from fastapi import HTTPException
from pydantic import ValidationError

from app.gateway.applications import catalog, learning, service
from app.gateway.applications.contracts import Advice, Knowledge

hr_data = fixtures.hr_data


def scan():
    with sa.create_engine("sqlite://").begin() as db:
        db.exec_driver_sql("CREATE TABLE 人工成本表 (company_code TEXT, dept_no TEXT, amt NUMERIC, sys_id INTEGER, period INTEGER)")
        db.exec_driver_sql("CREATE TABLE 部门 (id INTEGER PRIMARY KEY, dept_no TEXT, short_name TEXT UNIQUE, active_flag INTEGER, tag TEXT, UNIQUE(tag,active_flag))")
        db.exec_driver_sql("CREATE UNIQUE INDEX dept_key ON 部门(dept_no)")
        db.exec_driver_sql("CREATE UNIQUE INDEX partial_key ON 部门(tag) WHERE active_flag=1")
        return catalog._scan(db, ["人工成本表", "部门"], None, {}, False)


def test_unique_key_options_and_recheck():
    draft = scan()
    dept = draft["tables"]["部门"]
    assert dept["keys"] == {"id": "主键", "short_name": "唯一约束", "dept_no": "唯一索引"}
    assert ["tag", "active_flag"] in dept["composite_keys"]
    assert {k for k, f in dept["fields"].items() if f["unique"]} == set(dept["keys"])
    edge = dict(left="人工成本表", column="dept_no", right="部门", target="dept_no", enabled=True)
    body = Knowledge(revision=1, tables=draft["tables"], relations=[edge])
    assert catalog.review(draft, body, publishing=False)["relations"][0]["enabled"]
    for changed in [dict(target="tag"), dict(target="id"), dict(left="部门")]:
        body.relations = [{**edge, **changed}]
        with pytest.raises(ValueError, match="唯一键|类型|同一张表"):
            catalog.review(draft, body, publishing=False)


@pytest.mark.asyncio
async def test_explicit_page_keeps_valid_advice_and_rejects_foreign_keys(monkeypatch):
    draft = scan()

    async def invoke(payload):
        assert payload["columns"] == {"period": "INTEGER", "amt": "NUMERIC"}
        assert "sys_id" not in str(payload)
        response = {
            "fields": {"amt": {"label": "人工成本", "aliases": ["用工成本", "人工费"], "enabled": True}, "sys_id": {"label": "不应发送"}},
            "metrics": [{"name": "无效", "field": "sys_id"}, {"name": "错误", "operation": "SQL"}, {"name": "总成本", "field": "amt", "table": "人工成本表", "time_key": "period", "operation": "合计"}],
        }
        return "分析结果如下\n```json\n" + json.dumps(response, ensure_ascii=False) + "\n```"

    monkeypatch.setattr(learning, "_invoke", invoke)
    body = Advice(table="人工成本表", revision=3, columns=["period", "amt"])
    result = await learning.advise(draft, body)
    assert list(result["fields"]) == ["amt"]
    assert result["fields"]["amt"]["aliases"] == "用工成本,人工费"
    assert "enabled" not in result["fields"]["amt"]
    assert [m["name"] for m in result["metrics"]] == ["总成本"]
    assert result["warnings"]
    for subset in (["made_up"], ["amt", "amt"]):
        with pytest.raises(ValueError, match="字段"):
            await learning.advise(draft, body.model_copy(update={"columns": subset}))
    for subset in ([], ["amt"] * 25):
        with pytest.raises(ValidationError):
            Advice(table=body.table, revision=3, columns=subset)


@pytest.mark.asyncio
async def test_model_errors_are_actionable_without_echo(monkeypatch):
    body = Advice(table="人工成本表", revision=3, columns=["amt"])
    for output, clue in [(TimeoutError("private"), "超时"), (RuntimeError("private"), "请求失败"), ("private", "JSON"), ('{"fields":{}}', "本页"), ('{"fields":{"amt":', "JSON")]:

        async def invoke(payload, value=output):
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(learning, "_invoke", invoke)
        with pytest.raises(ValueError, match=clue) as error:
            await learning.advise(scan(), body)
        assert "private" not in str(error.value)


@pytest.mark.asyncio
async def test_learning_restores_reviewed_table_but_does_not_publish_editor_state(hr_data):
    _, aid, sid, sf, first = await business.prepare_app(hr_data)
    state = {"table": "personnel_records", "decisions": {"personnel_records": {"sales": "model", "cost": "manual", "school": "ignored"}}}
    body = Knowledge(**{**first.model_dump(), "revision": first.revision + 1, "workspace": state})
    body.tables["personnel_records"]["fields"]["cost"]["definition"] = "本月确认的直接成本"
    saved = await service.save_draft(aid, sid, body)
    assert saved["workspace"] == state and saved["saved_at"]
    with pytest.raises(HTTPException) as conflict:
        await service.save_draft(aid, sid, body)
    assert conflict.value.status_code == 409
    again = await service.learn(aid, sid, mode="incremental", revision=saved["revision"])
    assert again["workspace"] == state
    assert again["tables"]["personnel_records"]["fields"]["cost"]["definition"] == "本月确认的直接成本"
    body.revision = again["revision"]
    await service.publish(aid, sid, body)
    async with sf.begin() as db:
        current = await service.source_row(db, aid, sid)
        assert "workspace" not in current["published"]
        assert current["draft"]["workspace"] == state
        assert current["published"]["tables"]["personnel_records"]["fields"]["school"]["enabled"] is False


def test_draft_and_publish_give_precise_field_feedback():
    data = scan()
    body = Knowledge(tables=data["tables"], relations=[], revision=1)
    with pytest.raises(ValueError, match="启用.*表"):
        catalog.review(data, body)
    table = body.tables["人工成本表"]
    table["enabled"] = True
    with pytest.raises(ValueError, match="字段字典"):
        catalog.review(data, body)
    table["fields"]["amt"].update(enabled=True, label="")
    catalog.review(data, body, publishing=False)
    with pytest.raises(ValueError, match="人工成本表.amt"):
        catalog.review(data, body)


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "hint"), [(401, "认证"), (429, "额度"), (413, "接口参数"), (504, "超时")])
async def test_classify_provider_status(monkeypatch, status, hint):
    async def fail(payload):
        error = RuntimeError("private")
        error.status_code = status
        raise error

    monkeypatch.setattr(learning, "_invoke", fail)
    with pytest.raises(ValueError, match=hint) as caught:
        await learning.advise(scan(), Advice(revision=1, table="人工成本表", columns=["amt"]))
    assert "private" not in str(caught.value)


def test_ignored_columns_are_never_enabled_and_reset_when_type_changes():
    draft = scan()
    table = "人工成本表"
    draft["tables"][table]["fields"]["amt"]["enabled"] = True
    state = {"table": table, "decisions": {table: {"amt": "ignored", "sys_id": "ignored"}}}
    body = Knowledge(tables=draft["tables"], relations=[], revision=1, workspace=state)
    with pytest.raises(ValueError, match="已忽略"):
        catalog.review(draft, body, publishing=False)
    draft["workspace"] = state
    fresh = scan()
    fresh["tables"][table]["fields"]["amt"]["type"] = "TEXT"
    catalog.restore_workspace(draft, fresh)
    assert fresh["workspace"] == {"table": table, "decisions": {table: {"sys_id": "ignored"}}}
