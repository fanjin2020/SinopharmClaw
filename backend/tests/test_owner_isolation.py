"""Cross-user isolation tests — non-negotiable safety gate.

Mirrors TC-API-17..20 from backend/docs/AUTH_TEST_PLAN.md. A failure
here means users can see each other's data; PR must not merge.

Architecture note
-----------------
These tests bypass the HTTP layer and exercise the storage-layer
owner filter directly by switching the ``user_context`` contextvar
between two users. The safety property under test is:

  After a repository write with user_id=A, a subsequent read with
  user_id=B must not return the row, and vice versa.

The HTTP layer is covered by test_auth_middleware.py, which proves
that a request cookie reaches the ``set_current_user`` call. Together
the two suites prove the full chain:

  cookie → middleware → contextvar → repository → isolation

Every test in this file opts out of the autouse contextvar fixture
(``@pytest.mark.no_auto_user``) so it can set the contextvar to the
specific users it cares about.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sinopharm.runtime.user_context import (
    reset_current_user,
    set_current_user,
)

USER_A = SimpleNamespace(id="user-a", email="a@test.local")
USER_B = SimpleNamespace(id="user-b", email="b@test.local")


async def _make_engines(tmp_path):
    """Initialize the shared engine against a per-test SQLite DB.

    Returns a cleanup coroutine the caller should await at the end.
    """
    from sinopharm.persistence.engine import close_engine, init_engine

    url = f"sqlite+aiosqlite:///{tmp_path / 'isolation.db'}"
    await init_engine("sqlite", url=url, sqlite_dir=str(tmp_path))
    return close_engine


def _as_user(user):
    """Context manager-like helper that set/reset the contextvar."""

    class _Ctx:
        def __enter__(self):
            self._token = set_current_user(user)
            return user

        def __exit__(self, *exc):
            reset_current_user(self._token)

    return _Ctx()


# ── TC-API-17 — threads_meta 隔离 +++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_thread_meta_cross_user_isolation(tmp_path):
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.thread_meta import ThreadMetaRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = ThreadMetaRepository(get_session_factory())

        # 用户 A 创建 a 会话。
        with _as_user(USER_A):
            await repo.create("t-alpha", display_name="A's private thread")

        # 用户 B 创建 a 会话。
        with _as_user(USER_B):
            await repo.create("t-beta", display_name="B's private thread")

        # 用户A必须只看到A's会话。
        with _as_user(USER_A):
            a_view = await repo.get("t-alpha")
            assert a_view is not None
            assert a_view["display_name"] == "A's private thread"

            # CRITICAL:用户A必须 NOT 参见B's 会话。
            leaked = await repo.get("t-beta")
            assert leaked is None, f"User A leaked User B's thread: {leaked}"

            # 搜索只应回A's会话。
            results = await repo.search()
            assert [r["thread_id"] for r in results] == ["t-alpha"]

        # B用户只须看到B'会话。
        with _as_user(USER_B):
            b_view = await repo.get("t-beta")
            assert b_view is not None
            assert b_view["display_name"] == "B's private thread"

            leaked = await repo.get("t-alpha")
            assert leaked is None, f"User B leaked User A's thread: {leaked}"

            results = await repo.search()
            assert [r["thread_id"] for r in results] == ["t-beta"]
    finally:
        await cleanup()


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_thread_meta_cross_user_mutation_denied(tmp_path):
    """User B cannot update or delete a thread owned by User A."""
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.thread_meta import ThreadMetaRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = ThreadMetaRepository(get_session_factory())

        with _as_user(USER_A):
            await repo.create("t-alpha", display_name="original")

        # 用户 B试图将A's会话重命名为-必须是一个"不".
        with _as_user(USER_B):
            await repo.update_display_name("t-alpha", "hacked")

        # 从A的角度验证行不变。
        with _as_user(USER_A):
            row = await repo.get("t-alpha")
            assert row is not None
            assert row["display_name"] == "original"

        # 用户 B 尝试删除 A' 会话 —— 必须是一个不开放的。
        with _as_user(USER_B):
            await repo.delete("t-alpha")

        # A's 会话仍然存在。
        with _as_user(USER_A):
            row = await repo.get("t-alpha")
            assert row is not None
    finally:
        await cleanup()


# ── TC-API-18)——运行隔离 Q.


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_runs_cross_user_isolation(tmp_path):
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.run import RunRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = RunRepository(get_session_factory())

        with _as_user(USER_A):
            await repo.put("run-a1", thread_id="t-alpha", status="success")
            await repo.put("run-a2", thread_id="t-alpha", status="pending")

        with _as_user(USER_B):
            await repo.put("run-b1", thread_id="t-beta")

        # A用户必须只看到A的运行。
        with _as_user(USER_A):
            r = await repo.get("run-a1")
            assert r is not None
            assert r["run_id"] == "run-a1"

            leaked = await repo.get("run-b1")
            assert leaked is None, "User A leaked User B's run"

            a_runs = await repo.list_by_thread("t-alpha")
            assert {r["run_id"] for r in a_runs} == {"run-a1", "run-a2"}

            # 从A的角度列出 B's会话:空
            empty = await repo.list_by_thread("t-beta")
            assert empty == []

        # B用户只看B的运行。
        with _as_user(USER_B):
            leaked = await repo.get("run-a1")
            assert leaked is None, "User B leaked User A's run"

            b_runs = await repo.list_by_thread("t-beta")
            assert [r["run_id"] for r in b_runs] == ["run-b1"]
    finally:
        await cleanup()


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_runs_cross_user_delete_denied(tmp_path):
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.run import RunRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = RunRepository(get_session_factory())

        with _as_user(USER_A):
            await repo.put("run-a1", thread_id="t-alpha")

        # 用户 B 试图删除 A 的运行 —— no-op.
        with _as_user(USER_B):
            await repo.delete("run-a1")

        # A的跑步还存在。
        with _as_user(USER_A):
            row = await repo.get("run-a1")
            assert row is not None
    finally:
        await cleanup()


# ── TC-API-19 — run_events 隔离( 4- 5)CRITICAL:内容泄露)  :


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_run_events_cross_user_isolation(tmp_path):
    """run_events holds raw conversation content — most sensitive leak vector."""
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.runtime.events.store.db import DbRunEventStore

    cleanup = await _make_engines(tmp_path)
    try:
        store = DbRunEventStore(get_session_factory())

        with _as_user(USER_A):
            await store.put(
                thread_id="t-alpha",
                run_id="run-a1",
                event_type="human_message",
                category="message",
                content="User A private question",
            )
            await store.put(
                thread_id="t-alpha",
                run_id="run-a1",
                event_type="ai_message",
                category="message",
                content="User A private answer",
            )

        with _as_user(USER_B):
            await store.put(
                thread_id="t-beta",
                run_id="run-b1",
                event_type="human_message",
                category="message",
                content="User B private question",
            )

        # A用户只看A的事件—— CRITICAL.
        with _as_user(USER_A):
            msgs = await store.list_messages("t-alpha")
            contents = [m["content"] for m in msgs]
            assert "User A private question" in contents
            assert "User A private answer" in contents
            # CRITICAL:用户B的内容不得出道。
            assert "User B private question" not in contents

            # 试图用猜测读取 B's会话 thread_id.
            leaked = await store.list_messages("t-beta")
            assert leaked == [], f"User A leaked User B's messages: {leaked}"

            leaked_events = await store.list_events("t-beta", "run-b1")
            assert leaked_events == [], "User A leaked User B's events"

            # count_messages 从A的角度来看,B's会话也必须为零。
            count = await store.count_messages("t-beta")
            assert count == 0

        # 用户B必须只看到B的事件。
        with _as_user(USER_B):
            msgs = await store.list_messages("t-beta")
            contents = [m["content"] for m in msgs]
            assert "User B private question" in contents
            assert "User A private question" not in contents
            assert "User A private answer" not in contents

            count = await store.count_messages("t-alpha")
            assert count == 0
    finally:
        await cleanup()


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_run_events_cross_user_delete_denied(tmp_path):
    """User B cannot delete User A's event stream."""
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.runtime.events.store.db import DbRunEventStore

    cleanup = await _make_engines(tmp_path)
    try:
        store = DbRunEventStore(get_session_factory())

        with _as_user(USER_A):
            await store.put(
                thread_id="t-alpha",
                run_id="run-a1",
                event_type="human_message",
                category="message",
                content="hello",
            )

        # 用户 B试图擦去A's 会话事件。
        with _as_user(USER_B):
            removed = await store.delete_by_thread("t-alpha")
            assert removed == 0, f"User B deleted {removed} of User A's events"

        # A的事件依然存在。
        with _as_user(USER_A):
            count = await store.count_messages("t-alpha")
            assert count == 1
    finally:
        await cleanup()


# ── TC-API- 20——反馈隔离


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_feedback_cross_user_isolation(tmp_path):
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.feedback import FeedbackRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = FeedbackRepository(get_session_factory())

        # 用户A提交正反馈。
        with _as_user(USER_A):
            a_feedback = await repo.create(
                run_id="run-a1",
                thread_id="t-alpha",
                rating=1,
                comment="A liked this",
            )

        # 用户B提交负面反馈。
        with _as_user(USER_B):
            b_feedback = await repo.create(
                run_id="run-b1",
                thread_id="t-beta",
                rating=-1,
                comment="B disliked this",
            )

        # 用户 A 必须只看到 A 的反馈。
        with _as_user(USER_A):
            retrieved = await repo.get(a_feedback["feedback_id"])
            assert retrieved is not None
            assert retrieved["comment"] == "A liked this"

            # CRITICAL:无法用id读取B的反馈。
            leaked = await repo.get(b_feedback["feedback_id"])
            assert leaked is None, "User A leaked User B's feedback"

            # list_by_run B跑必为空。
            empty = await repo.list_by_run("t-beta", "run-b1")
            assert empty == []

        # 用户 B 必须只看到 B 的反馈。
        with _as_user(USER_B):
            leaked = await repo.get(a_feedback["feedback_id"])
            assert leaked is None, "User B leaked User A's feedback"

            b_list = await repo.list_by_run("t-beta", "run-b1")
            assert len(b_list) == 1
            assert b_list[0]["comment"] == "B disliked this"
    finally:
        await cleanup()


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_feedback_cross_user_delete_denied(tmp_path):
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.feedback import FeedbackRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = FeedbackRepository(get_session_factory())

        with _as_user(USER_A):
            fb = await repo.create(run_id="run-a1", thread_id="t-alpha", rating=1)

        # 用户 B 试图删除 A 的反馈 —— 必须返回 False (no-op).
        with _as_user(USER_B):
            deleted = await repo.delete(fb["feedback_id"])
            assert deleted is False, "User B deleted User A's feedback"

        # A的反馈仍然可以检索。
        with _as_user(USER_A):
            row = await repo.get(fb["feedback_id"])
            assert row is not None
    finally:
        await cleanup()


# 退后: AUTO 哨兵没有背景的必须提高


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_repository_without_context_raises(tmp_path):
    """Defense-in-depth: calling repo methods without a user context errors."""
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.thread_meta import ThreadMetaRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = ThreadMetaRepository(get_session_factory())
        # 内容明确为“ pytest.mark.no_auto_user ”的未设置。
        with pytest.raises(RuntimeError, match="no user context is set"):
            await repo.get("anything")
    finally:
        await cleanup()


# 逃生舱口:明确 user_id=None 绕过过滤器(用于迁移)


@pytest.mark.anyio
@pytest.mark.no_auto_user
async def test_explicit_none_bypasses_filter(tmp_path):
    """Migration scripts pass user_id=None to see all rows regardless of owner."""
    from sinopharm.persistence.engine import get_session_factory
    from sinopharm.persistence.thread_meta import ThreadMetaRepository

    cleanup = await _make_engines(tmp_path)
    try:
        repo = ThreadMetaRepository(get_session_factory())

        # 种子数据作为两个不同的用户。
        with _as_user(USER_A):
            await repo.create("t-alpha")
        with _as_user(USER_B):
            await repo.create("t-beta")

        # 迁移式为:无上下文var,可明确 None 绕行。
        all_rows = await repo.search(user_id=None)
        thread_ids = {r["thread_id"] for r in all_rows}
        assert thread_ids == {"t-alpha", "t-beta"}

        # 与 None 明确获取的，也不适用过滤器。
        row_a = await repo.get("t-alpha", user_id=None)
        assert row_a is not None
        row_b = await repo.get("t-beta", user_id=None)
        assert row_b is not None
    finally:
        await cleanup()
