import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.gateway.applications import closing, closing_cache, metric_read, periods, planner
from sinopharm.tools.hr_database import MetricRequest


@pytest.fixture
def configured(monkeypatch):
    row = {
        "id": "source",
        "app_id": "app",
        "name": "销售",
        "kind": "database",
        "enabled": True,
        "revision": 3,
        "config": {"connection": "postgresql", "host": "database.invalid", "port": 5432},
        "published": {
            "tables": {"sales": {"enabled": True, "company_key": "company", "mode": "code", "fields": {k: {"sensitive": False} for k in ("total", "month", "company")}}},
            "relations": [],
            "metrics": [{"name": "收入", "unit": "元", "table": "sales", "field": "total", "time_key": "month"}],
        },
        "permissions": {"sales"},
        "columns": {("sales", "total"): {"aggregate"}, ("sales", "month"): {"aggregate"}},
        "_department_ids": {"department-a"},
        "_partial_companies": set(),
    }
    plan = planner.Plan(("收入",), periods.Period(202601, 202603), False, "", {"收入": None}, ("收入",), False)
    scope = {"company-a": "C01"}
    state = SimpleNamespace(approved=True, connection_revision=5, verified="receipt", closed=True, epoch="closed-1", calls=[])

    class DB:
        async def scalar(self, statement):
            return None

        async def execute(self, statement):
            if statement.get_final_froms()[0].name == "application_database_targets":
                return self
            return SimpleNamespace(one_or_none=lambda: SimpleNamespace(ok=True, checked_at=state.verified))

        def mappings(self):
            return self

        def one_or_none(self):
            return {"enabled": state.approved, "revision": state.connection_revision}

    @asynccontextmanager
    async def session():
        yield DB()

    class Sessions:
        __call__ = staticmethod(session)
        begin = staticmethod(session)

    async def watermark(db, source, codes, start, end):
        state.calls.append((source["id"], codes, start, end))
        return {"complete": state.closed, "epoch": state.epoch if state.closed else None}

    monkeypatch.setenv("SC_DATA_TARGETS", '{"app":["database.invalid:5432"]}')
    monkeypatch.delenv("SC_CLOSING_CACHE_SOURCE_IDS", raising=False)
    monkeypatch.setattr(closing, "read_watermark", watermark)
    monkeypatch.setattr(metric_read.database, "require_session_factory", Sessions)
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    return row, plan, scope, state, DB()


@pytest.mark.asyncio
async def test_token_requires_opt_in_closed_and_unrestricted_and_separates_versions(configured, monkeypatch):
    row, plan, scope, state, db = configured

    async def token(actor="same", row=row, plan=plan):
        return await closing_cache.token(db, actor, row, plan, scope)

    assert await token() is None and state.calls == []
    monkeypatch.setenv("SC_CLOSING_CACHE_SOURCE_IDS", "source")
    first = await token()
    assert first and state.calls == [("source", {"C01"}, 202601, 202602)]
    assert await token("other") != first
    assert await token(row=dict(row, _department_ids={"department-b"})) != first
    assert await token(row=dict(row, columns={("sales", "total"): {"aggregate", "export"}})) != first
    assert await token(row=dict(row, revision=4)) != first
    assert await token(row=dict(row, _partial_companies={"company-a"})) is None
    assert await token(row=dict(row, minimum_people=5)) is None
    assert await token(plan=replace(plan, group="公司")) is None
    state.connection_revision += 1
    assert await token() != first
    state.connection_revision -= 1
    state.verified = "replacement-receipt"
    assert await token() != first
    state.verified = "receipt"
    state.epoch = "corrected-then-confirmed"
    assert await token() != first
    state.closed = False
    assert await token() is None
    state.approved = False
    with pytest.raises(ValueError, match="地址已停用"):
        await token()


@pytest.mark.asyncio
async def test_metric_read_reauthorizes_hits_and_never_returns_prior_epoch(configured, monkeypatch):
    row, plan, scope, state, _ = configured
    monkeypatch.setenv("SC_CLOSING_CACHE_SOURCE_IDS", "source")
    selects = 0
    collect_calls = []
    changes_after_hit = None

    async def select_plan(db, uid, aid, query, forced_source, *, comparison):
        nonlocal selects
        selects += 1
        if changes_after_hit == "revoke" and selects % 2 == 0:
            raise PermissionError("字段权限已收回")
        if changes_after_hit == "correct" and selects % 2 == 0:
            state.epoch = "new-batch"
        return row, plan, scope

    async def collect(*args):
        collect_calls.append(1)
        return {(202601, 202603): {"收入": {"": Decimal(len(collect_calls))}}}

    monkeypatch.setattr(metric_read, "select_plan", select_plan)
    monkeypatch.setattr(metric_read.analysis, "collect", collect)
    query = MetricRequest(metrics=["收入"], period_start=202601, period_end=202602)

    async def value(actor="same"):
        return (await metric_read.read(actor, "app", query))["values"][0]["value"]

    assert await value() == "1"
    assert await value() == "1" and len(collect_calls) == 1
    changes_after_hit = "revoke"
    with pytest.raises(PermissionError, match="字段权限已收回"):
        await value()
    changes_after_hit = "correct"
    with pytest.raises(PermissionError, match="结账状态或连接版本"):
        await value()
    assert len(collect_calls) == 1
    changes_after_hit = None
    assert await value() == "2"
    assert await value("other") == "3"


@pytest.mark.asyncio
async def test_cache_expiry_capacity_and_shape(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    monkeypatch.setattr(closing_cache, "MAX_ENTRIES", 2)
    monkeypatch.setattr(closing_cache, "monotonic", lambda: clock[0])
    result = {(202601, 202602): {"收入": {"": Decimal("100")}}}
    await closing_cache.put(b"a", result)
    await closing_cache.put(b"b", result)
    retrieved = await closing_cache.get(b"a")
    retrieved[(202601, 202602)]["收入"][""] = Decimal("1")
    assert await closing_cache.get(b"a") == result
    await closing_cache.put(b"c", result)
    assert await closing_cache.get(b"b") is None
    await closing_cache.put(b"raw", {(202601, 202602): {"收入": {"employee-1": Decimal("20")}}})
    assert await closing_cache.get(b"raw") is None
    clock[0] += closing_cache.TTL_SECONDS
    assert await closing_cache.get(b"a") is None and await closing_cache.get(b"c") is None


@pytest.mark.asyncio
async def test_same_plan_cache_misses_coalesce_per_process(configured, monkeypatch):
    row, plan, scope, _, _ = configured
    monkeypatch.setenv("SC_CLOSING_CACHE_SOURCE_IDS", "source")
    collect_started = asyncio.Event()
    second_authorized = asyncio.Event()
    finish = asyncio.Event()
    selects = collects = 0

    async def select_plan(*args, **kwargs):
        nonlocal selects
        selects += 1
        if selects == 2:
            second_authorized.set()
        return row, plan, scope

    async def collect(*args):
        nonlocal collects
        collects += 1
        collect_started.set()
        await finish.wait()
        return {(202601, 202603): {"收入": {"": Decimal("10")}}}

    monkeypatch.setattr(metric_read, "select_plan", select_plan)
    monkeypatch.setattr(metric_read.analysis, "collect", collect)
    query = MetricRequest(metrics=["收入"], period_start=202601, period_end=202602)
    first = asyncio.create_task(metric_read.read("same", "app", query))
    await collect_started.wait()
    second = asyncio.create_task(metric_read.read("same", "app", query))
    try:
        await second_authorized.wait()
        assert collects == 1
        finish.set()
        assert [(await task)["values"][0]["value"] for task in (first, second)] == ["10", "10"]
        assert collects == 1 and selects == 4
    finally:
        finish.set()
        await asyncio.gather(first, second, return_exceptions=True)


@pytest.mark.asyncio
async def test_result_cache_is_empty_in_independent_instances(monkeypatch):
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    result = {(202601, 202602): {"收入": {"": Decimal("100")}}}
    await closing_cache.put(b"separate-process", result)
    backend_dir = Path(__file__).resolve().parents[1]
    script = (
        "import asyncio\n"
        "import runpy\n"
        "import sys\n"
        "from decimal import Decimal\n"
        "cache = runpy.run_path(sys.argv[1])\n"
        "assert asyncio.run(cache['get'](b'separate-process')) is None\n"
        "asyncio.run(cache['put'](b'separate-process', {(1, 2): {'x': {'': Decimal(2)}}}))\n"
        "assert asyncio.run(cache['get'](b'separate-process')) is not None\n"
    )
    for _ in range(2):
        subprocess.run([sys.executable, "-I", "-S", "-c", script, closing_cache.__file__], cwd=backend_dir, check=True, timeout=30)
    assert await closing_cache.get(b"separate-process") == result


@pytest.mark.asyncio
async def test_redis_refills_use_the_same_lru(monkeypatch):
    sample = {(1, 2): {"value": {"": Decimal("1")}}}

    class Redis:
        def pipeline(self, **kwargs):
            return self

        def get(self, key):
            return self

        def pttl(self, key):
            return self

        async def execute(self):
            return closing_cache._encode_data(sample), 1500

    monkeypatch.setattr(closing_cache, "_get_redis", Redis)
    monkeypatch.setattr(closing_cache, "_values", closing_cache.OrderedDict())
    monkeypatch.setattr(closing_cache, "MAX_ENTRIES", 2)
    for key in (b"one", b"two", b"three"):
        assert await closing_cache.get(key) == sample
    assert list(closing_cache._values) == [b"two", b"three"]


@pytest.mark.asyncio
async def test_different_keys_with_same_prefix_do_not_serialize():
    async with closing_cache.singleflight(b"a-one"):
        async with asyncio.timeout(1):
            async with closing_cache.singleflight(b"a-two"):
                pass
    assert not closing_cache._flights
