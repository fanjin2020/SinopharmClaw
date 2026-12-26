import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.gateway.applications import closing_cache, structure_remap
from app.gateway.routers import admin_ops


@pytest.mark.asyncio
async def test_closing_cache_grouped_roundtrip_telemetry_and_invalidate(monkeypatch):
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    monkeypatch.setattr(closing_cache, "_stats", {"hits": 0, "misses": 0, "redis_hits": 0, "puts": 0, "invalidations": 0})
    monkeypatch.setattr(closing_cache, "_get_redis", lambda: None)

    grouped_payload = {
        (202601, 202602): {"营业收入": {"华东": Decimal("1200.50"), "华南": Decimal("850.00")}},
        (202602, 202603): {"营业收入": {"华东": Decimal("1350.00"), "华南": Decimal("910.25")}},
    }
    # 默认单值模式下拒绝多分组结果
    await closing_cache.put(b"k1", grouped_payload)
    assert await closing_cache.get(b"k1") is None
    assert closing_cache.stats()["misses"] == 1

    # 开启 allow_grouped 后允许安全缓存并完整还原
    await closing_cache.put(b"k2", grouped_payload, allow_grouped=True)
    hit = await closing_cache.get(b"k2")
    assert hit == grouped_payload
    assert closing_cache._decode_data(closing_cache._encode_data(grouped_payload)) == grouped_payload

    st = closing_cache.stats()
    assert st["hits"] == 1
    assert st["puts"] == 1
    assert st["entries"] == 1

    cleared = await closing_cache.invalidate_all()
    assert cleared == 1
    assert closing_cache.stats()["entries"] == 0
    assert closing_cache.stats()["invalidations"] == 1


def test_drift_impact_lineage_cascades_to_formula_metrics_and_skills():
    published = {
        "tables": {
            "dm_fin": {
                "enabled": True,
                "company_key": "company_code",
                "dept_key": "dept_code",
                "fields": {"rev": {"enabled": True}, "cost": {"enabled": True}, "stat_month": {"enabled": True}},
            }
        },
        "metrics": [
            {"name": "营业收入", "table": "dm_fin", "field": "rev", "time_key": "stat_month"},
            {"name": "营业成本", "table": "dm_fin", "field": "cost", "time_key": "stat_month"},
            {"name": "毛利额", "formula": "[营业收入] - [营业成本]"},
        ],
    }
    diff = {
        "status": "drifted",
        "missing_tables": [],
        "missing_columns": [{"table": "dm_fin", "column": "rev"}],
        "added_columns": [],
    }
    studio_assets = [
        {"asset_id": "asset-rev", "metric": "营业收入"},
        {"asset_id": "asset-gp", "metric": "毛利额"},
        {"asset_id": "asset-cost", "metric": "营业成本"},
    ]
    studio_skills = [
        {"id": "sk-1", "title": "月度营收与毛利简报", "asset_ids": ["asset-rev", "asset-gp"]},
        {"id": "sk-2", "title": "纯成本分析", "asset_ids": ["asset-cost"]},
    ]
    impact = structure_remap.analyze_drift_impact(published, diff, studio_assets=studio_assets, studio_skills=studio_skills)
    metric_names = {m["name"] for m in impact["impacted_metrics"]}
    assert metric_names == {"营业收入", "毛利额"}
    assert len(impact["impacted_skills"]) == 1
    assert impact["impacted_skills"][0]["title"] == "月度营收与毛利简报"
    assert set(impact["impacted_skills"][0]["metrics"]) == {"营业收入", "毛利额"}


def test_admin_ops_backup_status_reads_metadata_without_secrets(tmp_path, monkeypatch):
    meta = tmp_path / "latest_backup.json"
    meta.write_text(
        json.dumps(
            {
                "ok": True,
                "timestamp": datetime.now(UTC).isoformat(),
                "filename": "sinopharm_20261224_030000.dump",
                "size_bytes": 2048576,
                "verified_tables": 111,
                "retention_days": 7,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SC_BACKUP_STATUS_PATH", str(meta))
    status = admin_ops._read_backup_status()
    assert status["available"] is True
    assert status["ok"] is True
    assert status["verified_tables"] == 111
    assert status["filename"] == "sinopharm_20261224_030000.dump"
    assert status["disk_free_gb"] is not None


@pytest.mark.parametrize(("ok", "stamp", "expected"), [(True, "2000-01-01T00:00:00Z", "stale"), (False, "2000-01-01T00:00:00Z", "failed")])
def test_backup_status_never_marks_old_or_failed_attempt_healthy(tmp_path, monkeypatch, ok, stamp, expected):
    meta = tmp_path / "latest_backup.json"
    meta.write_text(json.dumps({"ok": ok, "timestamp": stamp}), encoding="utf-8")
    monkeypatch.setenv("SC_BACKUP_STATUS_PATH", str(meta))
    monkeypatch.setenv("SC_BACKUP_MAX_AGE_HOURS", "36")
    status = admin_ops._read_backup_status()
    assert status["status"] == expected
    assert not status["ok"]
