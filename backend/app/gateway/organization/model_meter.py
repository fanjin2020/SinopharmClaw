"""独立管理功能的模型用量。普通聊天已由运行日志记账，不在此重复登记。"""

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from app.gateway.data_sources import database
from sinopharm.persistence.governance import calls, now
from sinopharm.persistence.organization.administration import insert_snapshot, record_usage, usage

_context = ContextVar("sc_management_usage", default=None)


@contextmanager
def attribution(uid, app, purpose):
    token = _context.set((uid, app, purpose))
    try:
        yield
    finally:
        _context.reset(token)


async def invoke(model, messages):
    """先登记待核实记录，模型调用完成后一次写入明细和计数。超时及取消不按免费处理。"""
    context = _context.get()
    if not context or not context[0] or not context[1]:
        raise ValueError("缺少模型用量归属，已停止调用")
    uid, app, purpose = context
    rid = "admin-" + uuid4().hex
    name = str(getattr(model, "model_name", None) or getattr(model, "model", None) or "unknown")[:256]
    sf = database.require_session_factory()
    async with sf.begin() as db:
        await insert_snapshot(db, rid, uid, now(), {"model_name": name, "status": "unverified"})
        await db.execute(usage.update().where(usage.c.run_id == rid).values(meter_app=app, meter_kind=purpose))
    response = await model.ainvoke(messages)
    raw = getattr(response, "usage_metadata", None) or {}
    if not isinstance(raw, dict):
        return response
    i, o = raw.get("input_tokens"), raw.get("output_tokens")
    extra = raw.get("input_token_details") or {}
    h = extra.get("cache_read", 0) if isinstance(extra, dict) else None
    valid = all(type(v) is int and 0 <= v < 2**62 for v in (i, o, h)) and h <= i and raw.get("total_tokens", i + o) == i + o
    if valid:
        values = dict(input_tokens=i, output_tokens=o, total_tokens=i + o, cache_read_tokens=h)
        async with sf.begin() as db:
            await db.execute(calls.insert().values(id=rid, run_id=rid, model=name, input_tokens=i, output_tokens=o, cache_tokens=h))
            await record_usage(db, rid, dict(status="success", total_input_tokens=i, total_output_tokens=o, total_tokens=i + o, llm_call_count=1, token_usage_by_model={name: values}))
    return response
