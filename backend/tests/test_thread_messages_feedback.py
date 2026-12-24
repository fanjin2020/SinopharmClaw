"""Regression for the thread-messages feedback attachment.

GET /api/threads/{thread_id}/messages attaches user feedback to the last AI
message of each run. AI messages are stored by RunJournal with event_type
"llm.ai.response"; the endpoint previously matched the non-existent
"ai_message", so feedback was never attached and the grouped-feedback query
ran on every request for nothing.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from _router_auth_helpers import make_authed_test_app
from fastapi.testclient import TestClient

from app.gateway.routers import thread_runs
from sinopharm.runtime.runs.manager import EditReplayVisibility


def _make_app(messages, feedback_grouped):
    app = make_authed_test_app()
    app.include_router(thread_runs.router)

    event_store = MagicMock()
    event_store.list_messages = AsyncMock(return_value=messages)
    app.state.run_event_store = event_store

    feedback_repo = MagicMock()
    feedback_repo.list_by_thread_grouped = AsyncMock(return_value=feedback_grouped)
    app.state.feedback_repo = feedback_repo

    # list_thread_messages 还调用 run_manager.
    # list_by_thread 来注入转弯持续时间。 将它插上不回跑来使路径保持惰性。
    run_manager = MagicMock()
    run_manager.list_successful_regenerate_sources = AsyncMock(return_value=set())
    run_manager.list_edit_replay_visibility = AsyncMock(return_value=EditReplayVisibility())
    run_manager.list_by_thread = AsyncMock(return_value=[])
    app.state.run_manager = run_manager

    return app, feedback_repo


def _ai(run_id: str, seq: int, content: str) -> dict:
    return {"seq": seq, "run_id": run_id, "event_type": "llm.ai.response", "category": "message", "content": content}


def _human(run_id: str, seq: int) -> dict:
    return {"seq": seq, "run_id": run_id, "event_type": "llm.human.input", "category": "message", "content": "hi"}


def test_feedback_attached_to_last_ai_message_per_run():
    messages = [
        _human("r1", 1),
        _ai("r1", 2, "first"),
        _ai("r1", 3, "final answer"),  # 最后一次 AI r1 - > 应得到反馈
        _ai("r2", 4, "other run"),  # 最后一个 AI r2 - > 无反馈行
    ]
    grouped = {"r1": {"feedback_id": "fb-1", "rating": "up", "comment": "nice"}}
    app, feedback_repo = _make_app(messages, grouped)

    resp = TestClient(app).get("/api/threads/t1/messages")
    assert resp.status_code == 200
    data = resp.json()

    by_seq = {m["seq"]: m for m in data}
    # 错误:这以前是 None,每条消息都使用。
    assert by_seq[3]["feedback"] == {"feedback_id": "fb-1", "rating": "up", "comment": "nice"}
    # 早前 AI 同一跑道的消息，而人类的消息得不到反馈。
    assert by_seq[2]["feedback"] is None
    assert by_seq[1]["feedback"] is None
    # r2的最后一个消息 AI 没有反馈行。
    assert by_seq[4]["feedback"] is None
    feedback_repo.list_by_thread_grouped.assert_awaited_once()


def test_no_feedback_query_when_thread_has_no_ai_message():
    messages = [_human("r1", 1)]
    app, feedback_repo = _make_app(messages, {})

    resp = TestClient(app).get("/api/threads/t1/messages")
    assert resp.status_code == 200
    assert resp.json()[0]["feedback"] is None
    # 编号 AI 消息 - > 组的反馈查询不能运行。
    feedback_repo.list_by_thread_grouped.assert_not_awaited()
