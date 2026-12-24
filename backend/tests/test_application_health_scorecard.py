"""回归覆盖分母、已保存探测、上线口径和实时授权。"""

import json
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
import test_intelligence_suite as fixtures

from app.gateway.applications import execute, experiences, health_scorecard, service
from app.gateway.applications.contracts import Application, Source
from sinopharm.persistence.applications import app_sources, app_users, database_checks
from sinopharm.persistence.intelligence import cases, observations

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_saved_probes_only_and_empty_application(hr_data, monkeypatch):
    _, _, _, _, sf, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    aid = (await service.save_app(Application(name="待上线健康检查")))["id"]
    sid = (await service.save_source(aid, Source(kind="database", name="待发布库", connection="system-hr", keywords=["人力"])))["id"]
    other = (await service.save_app(Application(name="独立应用")))["id"]
    other_sid = (await service.save_source(other, Source(kind="database", name="独立数据库", connection="system-hr", keywords=["人力"])))["id"]
    now = datetime.now(UTC)
    async with sf.begin() as db:
        for source_id, checked_at in ((sid, now - timedelta(days=4)), (other_sid, now)):
            await db.execute(database_checks.insert().values(source_id=source_id, checked_at=checked_at.isoformat(), ok=True, message="无需返回的诊断正文"))

    async def forbidden(*args, **kwargs):
        pytest.fail("分项体检不能发起连接或取数")

    monkeypatch.setattr(execute, "_fetch", forbidden)
    monkeypatch.setattr(health_scorecard.catalog, "connection", forbidden)
    result = await health_scorecard.summarize(aid, now=now)
    assert result["connections"]["numerator"] == 0
    assert result["connections"]["denominator"] == 1
    assert result["connections"]["covered"] == 0
    assert result["connections"]["items"][0]["status"] == "stale"
    assert result["connections"]["items"][0]["last_result"] == "healthy"
    assert result["connections"]["items"][0]["duration_ms"] is None
    assert result["fields"]["status"] == "no_published_fields"
    assert result["authorization"]["status"] == "no_published_metrics"
    assert result["quality"]["status"] == "unpublished"
    assert result["answers"]["status"] == "no_requests"
    assert result["answers"]["mean_ms"] is None
    assert "独立数据库" not in json.dumps(result, ensure_ascii=False)
    assert "诊断正文" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.asyncio
async def test_health_diagnoses_definitions_assignments_and_case_versions(hr_data, monkeypatch):
    uid, _, aid, sid, sf, _, _ = await fixtures.prepare(hr_data, monkeypatch)
    now = datetime.now(UTC)
    async with sf.begin() as db:
        basis = await experiences.case_basis(db, aid)
        for key, said in (
            ("current", dict(passed=True, basis=basis, at=now.isoformat())),
            ("old", dict(passed=True, basis="old", at=now.isoformat())),
            ("never", None),
        ):
            await db.execute(cases.insert().values(id=key, app_id=aid, owner=uid, question="不得输出的提问", expected="可回答", tolerance="0", last_result=said))
        for key, outcome, ms, at in (
            ("a", "ok", 10, now),
            ("b", "empty", 20, now),
            ("c", "denied", 30, now),
            ("d", "miss", 40, now),
            ("e", "timeout", 50, now),
            ("excluded", "ok", 999, now - timedelta(days=31)),
        ):
            await db.execute(observations.insert().values(id=key, app_id=aid, user_id=uid, outcome=outcome, duration_ms=ms, created_at=at))

    result = await health_scorecard.summarize(aid, now=now)
    assert result["fields"]["requirements"]["unit"]["denominator"] == 1
    assert result["authorization"]["role_permission"]["numerator"] == 1
    assert result["authorization"]["valid_assignment"]["numerator"] == 1
    assert result["authorization"]["numerator"] == 1
    assert result["quality"]["denominator"] == 3
    assert result["quality"]["numerator"] == 1
    assert result["quality"]["counts"] == {"passed": 1, "failed": 0, "stale": 1, "never_run": 1}
    assert result["quality"]["pending_retest"] == 2
    assert result["answers"]["status"] == "low_sample"
    assert result["answers"]["denominator"] == 5
    assert result["answers"]["numerator"] == 1
    assert result["answers"]["mean_ms"] == 30
    assert result["answers"]["accuracy"]["numerator"] is None
    assert all(result["answers"]["counts"][group] == 1 for group in ("success", "missing_data", "no_access", "no_match", "system_error"))
    encoded = json.dumps(result, ensure_ascii=False)
    assert "不得输出的提问" not in encoded
    assert str(uid) not in encoded

    async with sf.begin() as db:
        await db.execute(app_users.delete().where(app_users.c.app_id == aid))
    result = await health_scorecard.summarize(aid, now=now)
    assert result["authorization"]["role_assignment"]["numerator"] == 1
    assert result["authorization"]["valid_assignment"]["numerator"] == 0
    assert result["authorization"]["items"][0]["status"] == "no_valid_assignment"

    async with sf.begin() as db:
        published = await db.scalar(sa.select(app_sources.c.published).where(app_sources.c.id == sid))
        published["metrics"][0]["field"] = "orphan"
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(published=published))
    result = await health_scorecard.summarize(aid, now=now)
    assert result["authorization"]["items"][0]["status"] == "invalid_metric"
    assert result["quality"]["counts"]["stale"] == 2


def test_context_uses_business_role_before_storage_type():
    category = health_scorecard._field_category
    assert category("organization_code", {"numeric": True, "type": "INT"}, "组织编码") == "维度"
    assert category("period", {"numeric": True, "type": "INT"}, "统计月份") == "时间"
    assert category("orders", {"numeric": True, "type": "INT"}, "单量") == "度量"
    assert category("is_open", {"numeric": False, "type": "BOOL"}, "是否营业") == "布尔标记"
    assert category("opening_note", {"numeric": False, "type": "TEXT"}, "备注") == "自由文本"
