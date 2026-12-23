"""验证来源级 UI 治理配置、同量纲单位归一化与批量影子回归。"""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest

from app.gateway.applications import closing_cache, metric_units, query_budget, shadow_regression
from app.gateway.applications.contracts import SourceGovernance


def test_source_governance_contract_validation():
    gov = SourceGovernance(
        closing_cache_enabled=True,
        shadow_regression_enabled=True,
        query_max_concurrency=2,
        query_execution_ms=8000,
    )
    assert gov.closing_cache_enabled is True
    assert gov.shadow_regression_enabled is True
    assert gov.query_max_concurrency == 2
    assert gov.query_execution_ms == 8000

    with pytest.raises(Exception):
        SourceGovernance(query_max_concurrency=0)
    with pytest.raises(Exception):
        SourceGovernance(query_execution_ms=500)


def test_shadow_pilot_accepts_ui_governance_without_env(monkeypatch):
    monkeypatch.delenv("SINOPHARM_SHADOW_PILOTS", raising=False)
    base_row = {
        "id": "src-pg-1",
        "kind": "database",
        "config": {
            "connection": "postgresql",
            "host": "db.internal",
            "port": 5432,
            "database": "erp",
            "db_schema": "public",
            "governance": {"shadow_regression_enabled": False},
        },
    }
    assert shadow_regression.pilot(base_row) is False

    enabled_row = {
        **base_row,
        "config": {
            **base_row["config"],
            "governance": {"shadow_regression_enabled": True},
        },
    }
    assert shadow_regression.pilot(enabled_row) is True

    # 内置 HR 库即使配置 governance 也不允许启用外部影子试点
    builtin_row = {
        **enabled_row,
        "config": {**enabled_row["config"], "builtin_hr": True},
    }
    assert shadow_regression.pilot(builtin_row) is False


@pytest.mark.asyncio
async def test_query_budget_respects_source_governance_override():
    qb = query_budget.QueryBudget()
    row = {
        "id": "src-budget-1",
        "app_id": "app-1",
        "kind": "database",
        "config": {
            "host": "10.0.0.1",
            "port": 5432,
            "governance": {"query_max_concurrency": 1, "query_execution_ms": 5000},
        },
    }
    base_limits = query_budget.Limits(total=8, application=4, source=3, queue=0, wait_ms=50, execution_ms=15000, slow_ms=1000)
    async with qb.admit(row, "test.one", limits=base_limits) as lease:
        assert lease.limits.source == 1
        assert lease.limits.execution_ms == 5000
        # 队列为 0 且单源并发覆盖为 1，第二个并发请求应被立刻拒绝
        with pytest.raises(query_budget.BudgetError):
            async with qb.admit(row, "test.two", limits=base_limits):
                pass


def test_unit_normalization_in_shadow_comparable():
    # 同量纲（元 -> 万元）可换算归一化，跨量纲（元 -> 人）不可比
    assert metric_units.kind("元") == metric_units.kind("万元") == "CNY"
    assert metric_units.convert(Decimal("25"), "万元", "元") == Decimal("250000")
    assert metric_units.kind("元") != metric_units.kind("人")


@pytest.mark.asyncio
async def test_closing_cache_global_kill_switch(monkeypatch):
    monkeypatch.setenv("SC_CLOSING_CACHE_DISABLED", "1")
    row = {
        "id": "src-pg-1",
        "config": {"connection": "postgresql", "governance": {"closing_cache_enabled": True}},
    }
    assert await closing_cache.token(None, "user-1", row, None, {}) is None


@pytest.mark.asyncio
async def test_shadow_batch_aggregates_summary(monkeypatch):
    c1, c2 = str(uuid4()), str(uuid4())

    async def fake_owned_cases(uid, aid, sid):
        return {"enabled": True, "cases": [{"id": c1, "question": "一月收入"}, {"id": c2, "question": "二月收入"}]}

    async def fake_run(uid, aid, sid, body):
        if str(body.case_id) == c1:
            return {"id": "r1", "status": "equal", "metric": "收入", "unit_normalized": True, "old_unit": "元", "new_unit": "万元"}
        return {"status": "incomparable", "reason": "跨量纲"}

    monkeypatch.setattr(shadow_regression, "owned_cases", fake_owned_cases)
    monkeypatch.setattr(shadow_regression, "run", fake_run)

    body = shadow_regression.BatchCheck(
        knowledge={
            "tables": {},
            "relations": [],
            "revision": 1,
        }
    )
    res = await shadow_regression.run_batch("u1", "a1", "s1", body)
    assert res["enabled"] is True
    assert res["summary"] == {"total": 2, "equal": 1, "changed": 0, "missing": 0, "incomparable": 1, "denied": 0}
    assert len(res["items"]) == 2
    assert res["items"][0]["unit_normalized"] is True


def test_closing_cache_supports_dameng_mysql_and_configurable_ttl(monkeypatch):
    assert {"postgresql", "mysql", "dameng", "vastbase"} <= closing_cache.CACHEABLE_CONNECTIONS
    monkeypatch.setenv("SC_CLOSING_CACHE_TTL_SECONDS", "3600")
    assert closing_cache._ttl_seconds() == 3600
    monkeypatch.setenv("SC_CLOSING_CACHE_TTL_SECONDS", "10")
    # 低于 60 秒下限时回退默认 TTL
    assert closing_cache._ttl_seconds() == closing_cache.TTL_SECONDS


def test_schema_drift_comparison():
    from app.gateway.applications import structure_remap

    published = {
        "tables": {
            "ledger": {
                "enabled": True,
                "fields": {
                    "company": {"enabled": True},
                    "amount": {"enabled": True},
                    "ignored_col": {"enabled": False},
                },
            },
            "removed_tbl": {"enabled": True, "fields": {"id": {"enabled": True}}},
        }
    }
    live = {
        "tables": {
            "ledger": {
                "fields": {
                    "company": {},
                    "amount_new": {},
                }
            }
        }
    }
    diff = structure_remap.compare_live_schema(published, live)
    assert diff["status"] == "drifted"
    assert diff["missing_tables"] == ["removed_tbl"]
    assert diff["missing_columns"] == [{"table": "ledger", "column": "amount"}]
    assert diff["added_columns"] == [{"table": "ledger", "column": "amount_new"}]

    clean = structure_remap.compare_live_schema(
        {"tables": {"ledger": {"enabled": True, "fields": {"company": {"enabled": True}}}}},
        {"tables": {"ledger": {"fields": {"company": {}}}}},
    )
    assert clean["status"] == "clean"
