"""Per-model token usage regression tests (issue #3645).

Covers the full path that powers ``GET /api/threads/{id}/token-usage``'s
``by_model`` field:

* ``RunJournal`` capturing each LLM call's real ``response_metadata.model_name``
  for both the lead agent / middleware path (``on_llm_end``) and the subagent
  external-records path (``record_external_llm_usage_records``).
* ``RunJournal.get_completion_data`` exposing the per-model breakdown so it can
  be threaded into the run store on completion.
* ``MemoryRunStore`` and ``RunRepository`` (SQLAlchemy) returning the same
  ``by_model`` shape from ``aggregate_tokens_by_thread``, with the invariant
  ``sum(by_model[*].tokens) == total_tokens``.
* Legacy rows written before this fix (``token_usage_by_model`` empty) falling
  back to the old ``model_name + total_tokens`` attribution instead of being
  silently dropped.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from sinopharm.persistence.run import RunRepository
from sinopharm.runtime.events.store.memory import MemoryRunEventStore
from sinopharm.runtime.journal import RunJournal
from sinopharm.runtime.runs.store.memory import MemoryRunStore

# ---------------------------------------------------------------------------
# 测试双倍
# ---------------------------------------------------------------------------


def _make_llm_response(*, usage: dict | None, model_name: str | None = "lead-model"):
    """Build a minimal LLM response carrying the bits journal/collector read."""
    msg = MagicMock()
    msg.type = "ai"
    msg.content = ""
    msg.id = f"msg-{id(msg)}"
    msg.tool_calls = []
    msg.invalid_tool_calls = []
    msg.response_metadata = {} if model_name is None else {"model_name": model_name}
    msg.usage_metadata = usage
    msg.additional_kwargs = {}
    msg.name = None
    msg.model_dump.return_value = {
        "content": "",
        "additional_kwargs": {},
        "response_metadata": msg.response_metadata,
        "type": "ai",
        "name": None,
        "id": msg.id,
        "tool_calls": [],
        "invalid_tool_calls": [],
        "usage_metadata": usage,
    }
    gen = MagicMock()
    gen.message = msg
    response = MagicMock()
    response.generations = [[gen]]
    return response


def _journal() -> RunJournal:
    return RunJournal("r1", "t1", MemoryRunEventStore(), flush_threshold=100)


# ---------------------------------------------------------------------------
# RunJournal:按召见模式核算。
# ---------------------------------------------------------------------------


class TestJournalByModel:
    def test_lead_agent_call_lands_on_real_model(self) -> None:
        j = _journal()
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}, model_name="lead-model"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "lead-model": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        }
        assert data["lead_agent_tokens"] == 15
        assert data["total_tokens"] == 15

    def test_middleware_call_lands_on_its_own_model(self) -> None:
        """A middleware (e.g. title/summarization) on a different model gets its own bucket."""
        j = _journal()
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}, model_name="lead-model"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 4, "output_tokens": 1, "total_tokens": 5}, model_name="title-model"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["middleware:title"],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "lead-model": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            "title-model": {"input_tokens": 4, "output_tokens": 1, "total_tokens": 5},
        }
        assert data["lead_agent_tokens"] == 15
        assert data["middleware_tokens"] == 5

    def test_missing_model_name_falls_back_to_unknown(self) -> None:
        j = _journal()
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}, model_name=None),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "unknown": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
        }

    def test_same_model_aggregates_across_calls(self) -> None:
        j = _journal()
        for _ in range(2):
            j.on_llm_end(
                _make_llm_response(usage={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}, model_name="lead-model"),
                run_id=uuid4(),
                parent_run_id=None,
                tags=["lead_agent"],
            )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "lead-model": {"input_tokens": 14, "output_tokens": 6, "total_tokens": 20},
        }

    def test_subagent_external_records_attribute_to_real_model(self) -> None:
        """The fix's headline behavior: subagent on a different model no longer
        steals tokens from the lead model bucket."""
        j = _journal()
        # 主模上发出10个符号
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 6, "output_tokens": 4, "total_tokens": 10}, model_name="lead-model"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        # 子智能体运行于子剂型上，并通过外出记录桥(路径
        # SubagentTokenCollector 使用)报告出25个符。
        j.record_external_llm_usage_records(
            [
                {
                    "source_run_id": "sub-1",
                    "caller": "subagent:general-purpose",
                    "model_name": "subagent-model",
                    "input_tokens": 15,
                    "output_tokens": 10,
                    "total_tokens": 25,
                },
            ],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "lead-model": {"input_tokens": 6, "output_tokens": 4, "total_tokens": 10},
            "subagent-model": {"input_tokens": 15, "output_tokens": 10, "total_tokens": 25},
        }
        assert data["total_tokens"] == 35
        # by_caller 也保持准确。
        assert data["lead_agent_tokens"] == 10
        assert data["subagent_tokens"] == 25
        # 问题不尽相同: by_model 至 total_tokens
        assert sum(b["total_tokens"] for b in data["token_usage_by_model"].values()) == data["total_tokens"]

    def test_subagent_record_without_model_falls_back_to_unknown(self) -> None:
        j = _journal()
        j.record_external_llm_usage_records(
            [
                {
                    "source_run_id": "sub-1",
                    "caller": "subagent:bash",
                    "input_tokens": 5,
                    "output_tokens": 2,
                    "total_tokens": 7,
                },
            ],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {
            "unknown": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
        }

    def test_on_llm_end_dedup_does_not_double_count_model(self) -> None:
        j = _journal()
        rid = uuid4()
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        j.on_llm_end(_make_llm_response(usage=usage, model_name="lead-model"), run_id=rid, parent_run_id=None, tags=["lead_agent"])
        # 同一连锁 run_id 发射两次(真实的回叫这样做),
        # 不得向上充气 total_tokens 或每桶型号。
        j.on_llm_end(_make_llm_response(usage=usage, model_name="lead-model"), run_id=rid, parent_run_id=None, tags=["lead_agent"])
        data = j.get_completion_data()
        assert data["total_tokens"] == 15
        assert data["token_usage_by_model"] == {
            "lead-model": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        }

    def test_external_records_dedup_does_not_double_count_model(self) -> None:
        j = _journal()
        record = {
            "source_run_id": "sub-1",
            "caller": "subagent:general-purpose",
            "model_name": "subagent-model",
            "input_tokens": 15,
            "output_tokens": 10,
            "total_tokens": 25,
        }
        j.record_external_llm_usage_records([record])
        j.record_external_llm_usage_records([record])
        data = j.get_completion_data()
        assert data["subagent_tokens"] == 25
        assert data["token_usage_by_model"] == {
            "subagent-model": {"input_tokens": 15, "output_tokens": 10, "total_tokens": 25},
        }

    def test_track_tokens_disabled_keeps_by_model_empty(self) -> None:
        store = MemoryRunEventStore()
        j = RunJournal("r1", "t1", store, track_token_usage=False, flush_threshold=100)
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}, model_name="lead-model"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        j.record_external_llm_usage_records(
            [{"source_run_id": "sub", "caller": "subagent:x", "model_name": "sub-model", "input_tokens": 1, "output_tokens": 1, "total_tokens": 2}],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"] == {}
        assert data["total_tokens"] == 0


# ---------------------------------------------------------------------------
# 储存总量:变化数和所有 MemoryRunStore + RunRepository 的平价
# ---------------------------------------------------------------------------


_THREAD = "thread-by-model"


def _completed_run(
    run_id: str,
    *,
    model_name: str | None,
    total_tokens: int,
    lead: int = 0,
    sub: int = 0,
    mw: int = 0,
    by_model: dict | None = None,
) -> dict:
    """Shape that both stores accept for completion writes (kwargs to update_run_completion)."""
    return {
        "run_id": run_id,
        "model_name": model_name,
        "completion": {
            "status": "success",
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": total_tokens,
            "llm_call_count": 1,
            "lead_agent_tokens": lead,
            "subagent_tokens": sub,
            "middleware_tokens": mw,
            "token_usage_by_model": by_model or {},
            "message_count": 0,
        },
    }


async def _seed_run(store, *, run_id: str, model_name: str | None, completion: dict) -> None:
    await store.put(run_id, thread_id=_THREAD, status="pending", model_name=model_name)
    await store.update_run_completion(run_id, **completion)


_RUN_FIXTURES = [
    # 1. 运行于子智能体和中相器件运行于与铅不同的模型上。
    _completed_run(
        "run-1",
        model_name="lead-model",
        total_tokens=300,
        lead=100,
        sub=150,
        mw=50,
        by_model={
            "lead-model": {"input_tokens": 60, "output_tokens": 40, "total_tokens": 100},
            "subagent-model": {"input_tokens": 90, "output_tokens": 60, "total_tokens": 150},
            "middleware-model": {"input_tokens": 30, "output_tokens": 20, "total_tokens": 50},
        },
    ),
    # 2. 另一跑道，领先于"不同"的"领跑"模式——练习多跑道并列。
    _completed_run(
        "run-2",
        model_name="lead-model-b",
        total_tokens=80,
        lead=80,
        by_model={
            "lead-model-b": {"input_tokens": 50, "output_tokens": 30, "total_tokens": 80},
        },
    ),
    # 3. 写在本平面前的遗存行: 为空 token_usage_by_model.
    #    必须倒回 model_name,
    #    total_tokens 而不是完全从 by_model 消失。
    _completed_run(
        "run-3",
        model_name="legacy-model",
        total_tokens=42,
        lead=42,
        by_model={},
    ),
]


async def _seed_all(store) -> None:
    for fix in _RUN_FIXTURES:
        await _seed_run(store, run_id=fix["run_id"], model_name=fix["model_name"], completion=fix["completion"])


def _assert_aggregate_shape(agg: dict) -> None:
    """Pin the contract that powers /api/threads/{id}/token-usage."""
    # 标题总和保留了简单的SUM.
    assert agg["total_tokens"] == 300 + 80 + 42
    assert agg["total_runs"] == 3
    assert agg["by_caller"] == {
        "lead_agent": 100 + 80 + 42,
        "subagent": 150,
        "middleware": 50,
    }
    # 核心修补: 子智能体 / 中间软件模型出现于 by_model 他们的真面目。 主模桶是 NOT 被夸大为子智能体标志。
    assert agg["by_model"]["lead-model"] == {"tokens": 100, "runs": 1}
    assert agg["by_model"]["subagent-model"] == {"tokens": 150, "runs": 1}
    assert agg["by_model"]["middleware-model"] == {"tokens": 50, "runs": 1}
    assert agg["by_model"]["lead-model-b"] == {"tokens": 80, "runs": 1}
    # 后遗症回退路径——空出 token_usage_by_model 行道
    # ``model_name`` 以全取 total_tokens 为正行道。
    assert agg["by_model"]["legacy-model"] == {"tokens": 42, "runs": 1}
    # 问题不常见#3645.
    assert sum(b["tokens"] for b in agg["by_model"].values()) == agg["total_tokens"]


@pytest.mark.anyio
async def test_memory_store_by_model_invariant_and_fallback():
    store = MemoryRunStore()
    await _seed_all(store)
    agg = await store.aggregate_tokens_by_thread(_THREAD)
    _assert_aggregate_shape(agg)


async def _make_sql_repo(tmp_path):
    from sinopharm.persistence.engine import get_session_factory, init_engine

    url = f"sqlite+aiosqlite:///{tmp_path / 'by-model.db'}"
    await init_engine("sqlite", url=url, sqlite_dir=str(tmp_path))
    return RunRepository(get_session_factory())


async def _close_sql_engine() -> None:
    from sinopharm.persistence.engine import close_engine

    await close_engine()


@pytest.mark.anyio
async def test_sql_store_by_model_invariant_and_fallback(tmp_path):
    repo = await _make_sql_repo(tmp_path)
    try:
        await _seed_all(repo)
        agg = await repo.aggregate_tokens_by_thread(_THREAD)
        _assert_aggregate_shape(agg)
    finally:
        await _close_sql_engine()


@pytest.mark.anyio
async def test_memory_and_sql_stores_agree(tmp_path):
    """Memory and SQL stores must return byte-identical aggregations so
    behavior does not silently diverge based on database.backend choice."""
    mem = MemoryRunStore()
    sql = await _make_sql_repo(tmp_path)
    try:
        await _seed_all(mem)
        await _seed_all(sql)
        mem_agg = await mem.aggregate_tokens_by_thread(_THREAD)
        sql_agg = await sql.aggregate_tokens_by_thread(_THREAD)
        assert mem_agg == sql_agg
    finally:
        await _close_sql_engine()


@pytest.mark.anyio
async def test_include_active_picks_up_running_progress_snapshot(tmp_path):
    """``update_run_progress`` must persist ``token_usage_by_model`` so the
    ``include_active=true`` view of /token-usage reflects in-flight tokens."""
    repo = await _make_sql_repo(tmp_path)
    try:
        await repo.put("run-active", thread_id=_THREAD, status="pending")
        # 向运行中的过渡 update_run_progress 状态后卫起火。
        await repo.update_status("run-active", "running")
        await repo.update_run_progress(
            "run-active",
            total_tokens=70,
            total_input_tokens=40,
            total_output_tokens=30,
            lead_agent_tokens=70,
            token_usage_by_model={
                "lead-model": {"input_tokens": 40, "output_tokens": 30, "total_tokens": 70},
            },
        )
        # 默认( 仅完成) 排除运行运行。
        completed_only = await repo.aggregate_tokens_by_thread(_THREAD)
        assert completed_only["total_runs"] == 0
        assert completed_only["by_model"] == {}

        active = await repo.aggregate_tokens_by_thread(_THREAD, include_active=True)
        assert active["total_runs"] == 1
        assert active["by_model"] == {"lead-model": {"tokens": 70, "runs": 1}}
        assert active["total_tokens"] == 70
    finally:
        await _close_sql_engine()


# ---------------------------------------------------------------------------
# 快速缓存-冲击会计(在
# /api/console): cache_read_tokens is a *sparse* bucket key — present only
# 当一个提供方报告缓存被击中时——如此先前
# 存在的桶形和上面的精确平等断言仍然有效。
# ---------------------------------------------------------------------------


class TestJournalCacheRead:
    def test_cache_read_accumulates_as_sparse_key(self) -> None:
        j = _journal()
        j.on_llm_end(
            _make_llm_response(
                usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110, "input_token_details": {"cache_read": 80}},
                model_name="m",
            ),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        # 第二次呼叫时没有缓存命中，仍然会累积到同一个桶。
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 50, "output_tokens": 5, "total_tokens": 55}, model_name="m"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        data = j.get_completion_data()
        assert data["token_usage_by_model"]["m"] == {
            "input_tokens": 150,
            "output_tokens": 15,
            "total_tokens": 165,
            "cache_read_tokens": 80,
        }

    def test_bucket_without_cache_hits_keeps_legacy_shape(self) -> None:
        j = _journal()
        j.on_llm_end(
            _make_llm_response(usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}, model_name="m"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        assert j.get_completion_data()["token_usage_by_model"]["m"] == {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
        }

    def test_external_records_carry_cache_read(self) -> None:
        j = _journal()
        j.record_external_llm_usage_records(
            [
                {
                    "source_run_id": "sub-1",
                    "caller": "subagent:general-purpose",
                    "model_name": "sub-m",
                    "input_tokens": 40,
                    "output_tokens": 10,
                    "total_tokens": 50,
                    "cache_read_tokens": 25,
                },
            ],
        )
        assert j.get_completion_data()["token_usage_by_model"]["sub-m"]["cache_read_tokens"] == 25

    def test_deepseek_raw_usage_normalizes_to_cache_read(self) -> None:
        """Pin the DeepSeek chat-completions shape end-to-end: the raw
        ``prompt_tokens_details.cached_tokens`` field is what langchain-openai's
        ``_create_usage_metadata`` normalizes into
        ``input_token_details.cache_read`` (DeepSeek's top-level
        ``prompt_cache_hit/miss_tokens`` are redundant aliases LangChain does
        not read), and the journal captures it. The derived cache-miss count
        (input − cache_read) must equal DeepSeek's own
        ``prompt_cache_miss_tokens``, which is what cache-aware pricing bills
        at the full input price."""
        from langchain_openai.chat_models.base import _create_usage_metadata

        raw = {
            "prompt_tokens": 106,
            "completion_tokens": 112,
            "total_tokens": 218,
            "prompt_tokens_details": {"cached_tokens": 64},
            "prompt_cache_hit_tokens": 64,
            "prompt_cache_miss_tokens": 42,
        }
        usage = _create_usage_metadata(raw)
        j = _journal()
        j.on_llm_end(
            _make_llm_response(usage=dict(usage), model_name="deepseek-chat"),
            run_id=uuid4(),
            parent_run_id=None,
            tags=["lead_agent"],
        )
        bucket = j.get_completion_data()["token_usage_by_model"]["deepseek-chat"]
        assert bucket == {
            "input_tokens": 106,
            "output_tokens": 112,
            "total_tokens": 218,
            "cache_read_tokens": 64,
        }
        assert bucket["input_tokens"] - bucket["cache_read_tokens"] == raw["prompt_cache_miss_tokens"]

    def test_collector_extracts_cache_read_from_usage_metadata(self) -> None:
        from sinopharm.subagents.token_collector import SubagentTokenCollector

        collector = SubagentTokenCollector("subagent:general-purpose")
        collector.on_llm_end(
            _make_llm_response(
                usage={"input_tokens": 30, "output_tokens": 6, "total_tokens": 36, "input_token_details": {"cache_read": 20}},
                model_name="sub-m",
            ),
            run_id=uuid4(),
        )
        records = collector.snapshot_records()
        assert len(records) == 1
        assert records[0]["cache_read_tokens"] == 20

    def test_collector_omits_cache_read_key_when_no_cache_hits(self) -> None:
        from sinopharm.subagents.token_collector import SubagentTokenCollector

        collector = SubagentTokenCollector("subagent:general-purpose")
        collector.on_llm_end(
            _make_llm_response(
                usage={"input_tokens": 30, "output_tokens": 6, "total_tokens": 36},
                model_name="sub-m",
            ),
            run_id=uuid4(),
        )
        records = collector.snapshot_records()
        assert len(records) == 1
        # Sparse记录形状:当提供方报告没有缓存点击
        # record_external_llm_usage_records 时，没有明确 0 处理缺席为 0.
        assert "cache_read_tokens" not in records[0]
