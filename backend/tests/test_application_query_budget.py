import asyncio
import logging
from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg

from app.gateway.applications import api_catalog, catalog, query_budget


def source(source_id="t-a", app="a", host="fixture.example"):
    return {
        "id": source_id,
        "app_id": app,
        "name": "示例库",
        "kind": "database",
        "config": {"connection": "postgresql", "host": host, "port": 5432},
        "secret": None,
    }


@pytest.mark.asyncio
async def test_real_connection_admission_is_shared_across_apps_and_releases_on_cancel(monkeypatch):
    monkeypatch.setenv("SC_QUERY_PER_SOURCE", "1")
    connected = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def authorize(*_):
        return None

    @asynccontextmanager
    async def connect(cfg, *_args, **_kwargs):
        connected.append(cfg["host"])
        yield object(), None

    monkeypatch.setattr(catalog.database_access, "authorize", authorize)
    monkeypatch.setattr(catalog, "independent", connect)

    async def consume(row, wait=False):
        async with catalog.connection(row):
            if wait:
                started.set()
                await release.wait()

    first = asyncio.create_task(consume(source(), wait=True))
    await started.wait()
    same = asyncio.create_task(consume(source("t-b", "b", "FIXTURE.EXAMPLE")))
    try:
        await asyncio.sleep(0)
        # 用不同来源通过正式入口，证明同地址等待不会阻塞全局可用容量。
        await consume(source("t-c", "c", "other.example"))
        assert connected == ["fixture.example", "other.example"]
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await same
        assert connected == ["fixture.example", "other.example", "FIXTURE.EXAMPLE"]
    finally:
        release.set()
        await asyncio.gather(first, same, return_exceptions=True)


@pytest.mark.asyncio
async def test_queue_full_timeout_and_cancellation_release_each_budget(caplog):
    caplog.set_level(logging.INFO, logger=query_budget.__name__)
    guard = query_budget.QueryBudget()
    limits = query_budget.Limits(1, 1, 1, 1, 50, 500, 1000)
    row = source()

    async def read():
        async with guard.admit(row, "sql.read", limits=limits):
            pytest.fail("等待项不应在已有活动项时进入执行")

    async with guard.admit(row, "sql.read", limits=limits):
        waiting = asyncio.create_task(read())
        await asyncio.sleep(0)
        with pytest.raises(query_budget.BudgetError, match="队列已满"):
            await read()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        with pytest.raises(query_budget.BudgetError, match="排队超时"):
            await read()
    async with guard.admit(row, "sql.read", limits=limits):
        pass
    assert "error=queue_full" in caplog.text
    assert "error=queue_timeout" in caplog.text
    assert "error=cancelled" in caplog.text
    assert "fixture.example" not in caplog.text


@pytest.mark.asyncio
async def test_cancel_after_grant_before_resume_returns_total_and_source_capacity():
    guard = query_budget.QueryBudget()
    limits = query_budget.Limits(1, 1, 1, 1, 500, 500, 1000)
    row = source()

    async def queued():
        async with guard.admit(row, "sql.read", limits=limits):
            pytest.fail("取消后不应开始查询")

    async with guard.admit(row, "sql.read", limits=limits):
        waiting = asyncio.create_task(queued())
        await asyncio.sleep(0)
    # 第一项的释放会立即发放排队容量，但排队任务要等下一轮调度才恢复。
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    async with guard.admit(row, "sql.read", limits=limits):
        pass


@pytest.mark.asyncio
async def test_api_pages_hold_single_per_app_slot_and_timeouts_release(monkeypatch):
    monkeypatch.setenv("SC_QUERY_PER_APP", "1")
    monkeypatch.setenv("SC_QUERY_WAIT_MS", "50")
    monkeypatch.setenv("SC_QUERY_EXECUTION_MS", "500")
    started = asyncio.Event()
    calls = []
    api_row = {
        **source("api"),
        "kind": "api",
        "config": {"url": "https://fixture.example/business", "company_field": "org", "page_param": "page", "size_param": "size", "page_size": 1},
    }

    async def page(_row, *, params):
        calls.append(params["page"])
        if params["page"] == 1:
            return '{"total":2,"rows":[{"org":"x","id":"1"}]}'
        started.set()
        await asyncio.Event().wait()

    api_row["config"]["path"] = "rows"
    monkeypatch.setattr(api_catalog.execute, "_fetch", page)
    task = asyncio.create_task(api_catalog.fetch_rows(api_row))
    try:
        await started.wait()
        with pytest.raises(query_budget.BudgetError, match="排队超时"):
            async with query_budget.budget.admit(source(), "sql.read"):
                pytest.fail("同一应用预算必须覆盖分页尾部")
        with pytest.raises(TimeoutError):
            await task
        assert calls == [1, 2]
        async with query_budget.budget.admit(source(), "sql.read"):
            pass
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_postgres_plain_explain_is_opt_in_bound_and_only_logs_alert(monkeypatch, caplog):
    class Estimate:
        def scalar_one(self):
            return [{"Plan": {"Total Cost": 11, "Filter": "private-binding"}}]

    class Connection:
        dialect = PGDialect_asyncpg()

        def __init__(self):
            self.commands = []

        async def begin_nested(self):
            self.commands.append("savepoint")
            return self

        async def rollback(self):
            self.commands.append("rollback")

        async def execute(self, statement, params=None):
            self.commands.append((statement.compile(dialect=self.dialect), params))
            return Estimate()

    conn = Connection()
    stmt = sa.select(sa.literal("private-binding"))
    caplog.set_level(logging.INFO, logger=query_budget.__name__)
    monkeypatch.delenv("SC_QUERY_PG_EXPLAIN", raising=False)
    await query_budget.explain(conn, source(), stmt)
    assert conn.commands == []
    monkeypatch.setenv("SC_QUERY_PG_EXPLAIN", "1")
    monkeypatch.setenv("SC_QUERY_PG_EXPLAIN_ALERT_COST", "10")
    await query_budget.explain(conn, source(), stmt)
    assert conn.commands[0] == "savepoint" and conn.commands[-1] == "rollback"
    timeout, args = conn.commands[1]
    explain, _ = conn.commands[2]
    assert "statement_timeout" in str(timeout) and args == {"ms": "200"}
    assert str(explain).startswith("EXPLAIN (FORMAT JSON) SELECT ")
    assert "ANALYZE" not in str(explain)
    assert "private-binding" not in str(explain)
    assert list(explain.params.values()) == ["private-binding"]
    assert "estimated_high_cost" in caplog.text and "private-binding" not in caplog.text


@pytest.mark.asyncio
async def test_estimate_error_is_advisory_only_after_savepoint_rollback(monkeypatch, caplog):
    class Connection:
        dialect = PGDialect_asyncpg()
        invalidated = False

        def __init__(self):
            self.calls = []
            self.rollback_error = None

        async def begin_nested(self):
            self.calls.append("savepoint")
            return self

        async def rollback(self):
            self.calls.append("rollback")
            if self.rollback_error:
                raise self.rollback_error

        async def execute(self, statement, params=None):
            if isinstance(statement, sa.sql.Select):
                self.calls.append("business")
                return "result"
            if params is None:
                self.calls.append("estimate")
                raise sa.exc.DBAPIError("private-template", {"private-param": "private-value"}, RuntimeError("private-driver-error"))
            self.calls.append("timeout")

    conn = Connection()
    statement = sa.select(sa.literal(1))
    monkeypatch.setenv("SC_QUERY_PG_EXPLAIN", "1")
    caplog.set_level(logging.INFO, logger=query_budget.__name__)
    assert await query_budget.execute_metric(conn, source(), statement) == "result"
    assert conn.calls == ["savepoint", "timeout", "estimate", "rollback", "business"]
    assert "error=estimate_failed" in caplog.text and "private-" not in caplog.text
    conn.calls.clear()
    conn.rollback_error = RuntimeError("rollback failure")
    with pytest.raises(RuntimeError, match="rollback failure"):
        await query_budget.execute_metric(conn, source(), statement)
    assert "business" not in conn.calls
