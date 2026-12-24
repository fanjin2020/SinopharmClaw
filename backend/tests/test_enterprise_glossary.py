"""验证术语草稿、发布快照、领域隔离和停用。"""

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from test_intelligence_suite import hr_data as hr_data

from app.gateway.applications import glossary
from app.gateway.applications.contracts import GlossaryRules, Metric


@pytest.mark.asyncio
async def test_enterprise_glossary_versions_and_domains(hr_data):
    original = glossary.Edit(domain="财务", name="核算月", definition="凭证所属会计月", unit="月")
    key = (await glossary.save("owner", original))["id"]
    with pytest.raises(HTTPException) as pending:
        await glossary.reference(key, 1)
    assert pending.value.status_code == 409

    assert (await glossary.change("reviewer", key, 1, "publish"))["revision"] == 2
    assert (await glossary.reference(key, 2))["definition"] == original.definition
    with pytest.raises(IntegrityError):
        await glossary.save("owner", original)
    assert (await glossary.save("owner", original.model_copy(update={"domain": "人事"})))["id"] != key

    changed = original.model_copy(update={"revision": 2, "definition": "月末结账月份"})
    await glossary.save("owner", changed, key)
    assert (await glossary.reference(key, 2))["definition"] == original.definition
    with pytest.raises(HTTPException) as stale:
        await glossary.change("reviewer", key, 2, "publish")
    assert stale.value.status_code == 409

    await glossary.change("reviewer", key, 3, "publish")
    await glossary.change("reviewer", key, 4, "disable")
    with pytest.raises(HTTPException) as disabled:
        await glossary.reference(key, 4)
    assert disabled.value.status_code == 409
    item = next(row for row in (await glossary.listing())["items"] if row["id"] == key)
    assert item["owner_id"] == "owner"
    assert [version["version"] for version in item["history"]] == [4, 2]


@pytest.mark.asyncio
async def test_reviewed_reference_preserves_history_and_explains_conflicts(hr_data):
    term = glossary.Edit(domain="人事", name="时点有效主职人数", aliases="主职在岗人数", definition="统计期末主职人数", unit="人", rules=GlossaryRules(aggregation="去重数", population="有效主职"))
    key = (await glossary.save("owner", term))["id"]
    await glossary.change("reviewer", key, 1, "publish")
    candidate = {
        "name": "主职在岗人数",
        "operation": "记录数",
        "unit": "人次",
        "glossary_ref": {"term_id": key, "version": 2},
    }
    data = {"metrics": [candidate]}
    async with glossary.database.require_session_factory()() as db:
        warnings = await glossary.check(db, data)
        assert {(w["rule"], w["code"]) for w in warnings} == {("aggregation", "conflict"), ("population", "unverified"), ("unit", "conflict")}
        renamed = {"metrics": [{**candidate, "name": "在岗人员统计", "operation": "去重数", "unit": "人"}]}
        wording = await glossary.check(db, renamed, write=True, publishing=True)
        assert {w["code"] for w in wording} == {"unverified", "wording_review"}
        with pytest.raises(HTTPException) as exc:
            await glossary.check(db, data, write=True, publishing=True)
        assert exc.value.status_code == 422

    await glossary.change("reviewer", key, 2, "disable")
    async with glossary.database.require_session_factory()() as db:
        with pytest.raises(HTTPException) as exc:
            await glossary.check(db, data, write=True)
        assert exc.value.status_code == 409
        warnings = await glossary.check(db, data, previous=data, write=True)
        assert warnings[0]["code"] == "stale"
        assert warnings[0]["reference"] == candidate["glossary_ref"]
        assert any(w["code"] == "conflict" for w in warnings)


def test_deterministic_alignment_differentiates_calendar_codes_and_unit_scales():
    left = {"calendar": "自然年", "code_system": "法人", "unit": "万元"}
    right = {"calendar": "四四五财历", "code_system": "成本中心", "unit": "元"}
    assert [(w["rule"], w["code"]) for w in glossary.compare(left, right)] == [
        ("calendar", "conflict"),
        ("code_system", "conflict"),
        ("unit", "unit_display"),
    ]


def test_compatibility_for_omitted_metric_reference():
    reference = {"term_id": "a5e02828-f578-4fb1-93fb-b5e427dcbb78", "version": 2}
    previous = [{"name": "余额", "glossary_ref": reference}]
    retained = glossary.keep_metric_refs(previous, [Metric(name="余额")])
    assert retained[0].model_dump()["glossary_ref"] == reference
    removed = glossary.keep_metric_refs(previous, [Metric(name="余额", glossary_ref=None)])
    assert "glossary_ref" not in removed[0].model_dump()


@pytest.mark.asyncio
async def test_cold_start_filters_by_domain_type_and_restrictions_and_sends_only_approved_text(hr_data, monkeypatch):
    from langchain_core.messages import AIMessage

    from app.gateway.applications import profile_policy, service
    from sinopharm.models import factory

    def term(name, domain, dtype, allowed=False):
        return glossary.Edit(name=name, domain=domain, definition="审核公开的应付金额释义", aliases="本币应付", field_type=dtype, allow_model_description=allowed)

    async def publish(item):
        key = (await glossary.save("owner", item))["id"]
        await glossary.change("reviewer", key, 1, "publish")
        return key

    selected = await publish(term("应付金额", "财务", "数值", True))
    await publish(term("应付金额", "人事", "数值"))
    await publish(term("应付类别", "财务", "文本"))
    alternate = await publish(term("本币应付款", "财务", "数值"))
    draft_table = {
        "fields": {
            "private_column": {"type": "NUMERIC", "numeric": True, "label": "本币应付"},
            "staff_id": {"type": "TEXT", "unique": True, "label": "本币应付"},
            "unknown": {"type": "TEXT", "label": "无匹配"},
        },
        "company_key": "",
    }

    async def source_row(db, aid, sid):
        return {"revision": 7, "enabled": True, "kind": "database", "draft": {"tables": {"private_table": draft_table}}}

    async def model_hints(db, source, table_name, table, keys):
        assert keys == ["private_column"]
        return {"private_column": ["空值较多，请确认缺失口径"]}

    class FakeModel:
        async def ainvoke(self, messages):
            assert messages[1].content == "审核公开的应付金额释义\n分类提示：空值较多，请确认缺失口径"
            return AIMessage(content="应付款金额，待人工核对")

    monkeypatch.setattr(service, "source_row", source_row)
    monkeypatch.setattr(profile_policy, "model_hints", model_hints)
    monkeypatch.setattr(factory, "create_chat_model", lambda **kwargs: FakeModel())
    body = glossary.Suggestion(revision=7, table="private_table", column="private_column", domain="财务", include_profile_hints=True)
    result = await glossary.cold_start("app", "source", body)
    assert result["status"] == "ambiguous"
    assert {item["term_id"] for item in result["candidates"]} == {selected, alternate}
    assert (await glossary.cold_start("app", "source", body.model_copy(update={"column": "staff_id"})))["status"] == "restricted"
    assert (await glossary.cold_start("app", "source", body.model_copy(update={"column": "unknown", "include_profile_hints": False})))["status"] == "no_match"
    explanation = await glossary.explain("app", "source", glossary.Explain(**body.model_dump(), candidate={"term_id": selected, "version": 2}))
    assert explanation["explanation"] == "应付款金额，待人工核对"
    with pytest.raises(HTTPException) as exc:
        await glossary.explain("app", "source", glossary.Explain(**body.model_dump(), candidate={"term_id": alternate, "version": 2}))
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_alignment_uses_current_app_table_and_column_visibility(hr_data, monkeypatch):
    from app.gateway.applications import catalog, runtime
    from sinopharm.persistence import applications

    def source(id, ref, calendar, *, grant=True):
        field = {"type": "TEXT", "label": "核算年月", "enabled": True, "glossary_ref": ref, "glossary_rules": {"calendar": calendar}}
        table = {"enabled": True, "fields": {"month": field}, "company_key": "company", "mode": "code"}
        return {
            "id": id,
            "name": id,
            "revision": 3,
            "kind": "database",
            "config": {},
            "permissions": {"ledger"},
            "columns": {("ledger", "month"): {"group"}} if grant else {},
            "published": {"tables": {"ledger": table}, "relations": []},
        }

    ref = {"term_id": "a5e02828-f578-4fb1-93fb-b5e427dcbb78", "version": 2}
    rows = {
        "self_app": [source("self_source", ref, "自然年")],
        "peer_app": [source("granted", ref, "四四五财历"), source("ungranted", ref, "自然年", grant=False)],
        "denied_app": [source("private_source", ref, "四四五财历")],
    }

    async def policy(db, uid, aid):
        assert uid == "current"
        assert aid != "denied_app"
        return {"role"}, [("company", "001", "法人")], rows[aid]

    def member_apps(uid):
        assert uid == "current"
        values = sa.union_all(sa.select(sa.literal("self_app").label("id")), sa.select(sa.literal("peer_app").label("id"))).subquery()
        return sa.select(values.c.id)

    monkeypatch.setattr(applications, "member_apps", member_apps)
    monkeypatch.setattr(runtime, "_policy", policy)
    monkeypatch.setattr(catalog, "fresh_enough", lambda row: True)
    body = glossary.Suggestion(revision=3, table="ledger", column="month")
    result = await glossary.align("current", "self_app", "self_source", body)
    assert [(item["source_id"], item["evidence"]) for item in result["candidates"]] == [("granted", "共享术语")]
    assert any(w["code"] == "conflict" and w["rule"] == "calendar" for w in result["candidates"][0]["warnings"])
