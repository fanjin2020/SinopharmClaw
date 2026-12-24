import asyncio
import weakref
from types import SimpleNamespace

import pytest

from sinopharm.runtime.events.store.db import DbRunEventStore


class _PausedDeleteSession:
    """Pause deletion on its first scalar (the retention change clock).

    The in-process thread lock must already be held before any database work.
    The database advisory fence is a no-op for this fake's SQLite dialect.
    """

    def __init__(self, scalar_started: asyncio.Event, allow_scalar: asyncio.Event) -> None:
        self._scalar_started = scalar_started
        self._allow_scalar = allow_scalar
        # 删除现在也分配了证据保留更改序列。
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get_bind(self):
        # 非波斯克勒SQL方言: ``_acquire_thread_mutation_fence``
        # 决不能在此出出咨询-锁 SQL ——过程内锁是唯一的栅栏。
        return None

    def begin(self):
        return self

    async def scalar(self, _stmt):
        self._scalar_started.set()
        await self._allow_scalar.wait()
        return 1

    async def execute(self, _stmt, _params=None):
        return None

    async def get(self, _model, _thread_id):
        return None

    def add(self, _obj) -> None:
        return None

    async def commit(self) -> None:
        return None


@pytest.mark.anyio
async def test_delete_waiter_handoff_keeps_one_write_lock_generation():
    scalar_started = asyncio.Event()
    allow_scalar = asyncio.Event()
    session = _PausedDeleteSession(scalar_started, allow_scalar)
    store = DbRunEventStore(lambda: session)

    old_lock = store._get_write_lock("t1")
    old_lock_ref = weakref.ref(old_lock)
    await old_lock.acquire()

    waiter_resolved = asyncio.Event()
    waiter_entered = asyncio.Event()
    release_waiter = asyncio.Event()

    async def queued_writer() -> None:
        lock = store._get_write_lock("t1")
        waiter_resolved.set()
        async with lock:
            waiter_entered.set()
            await release_waiter.wait()

    delete_task = asyncio.create_task(store.delete_by_thread("t1", user_id=None))
    await asyncio.sleep(0)

    # B1 合同:删除排在已存在的持
    # 有人后面，而不是与其同时运行。
    assert not scalar_started.is_set()
    assert not delete_task.done()

    waiter_task = asyncio.create_task(queued_writer())
    await waiter_resolved.wait()
    await asyncio.sleep(0)
    assert not waiter_entered.is_set()

    # 恢复删除，然后释放持有人。
    # asyncio.Lock.release 在队列服务员恢复前标记解
    # 锁，因此旧的执行可以将登记册条目驱逐出交接窗口。
    old_lock.release()
    del old_lock

    # 现在删除拥有同代，排
    # 队的编剧仍在等待后。
    await asyncio.wait_for(scalar_started.wait(), timeout=5)
    assert not waiter_entered.is_set()

    allow_scalar.set()
    await delete_task
    await waiter_entered.wait()

    try:
        # 服务员仍然拥有旧世代。 任何后期的作家都
        # 必须解决这个问题，而不是同时产生一代人。
        assert store._get_write_lock("t1") is old_lock_ref()
    finally:
        release_waiter.set()
        await waiter_task


@pytest.mark.anyio
async def test_delete_by_thread_waits_for_thread_write_lock():
    """Deletion must not enter its DB mutation while a writer holds the lock."""
    scalar_started = asyncio.Event()
    allow_scalar = asyncio.Event()
    allow_scalar.set()

    session = _PausedDeleteSession(scalar_started, allow_scalar)
    store = DbRunEventStore(lambda: session)

    lock = store._get_write_lock("t1")
    await lock.acquire()

    task = asyncio.create_task(store.delete_by_thread("t1", user_id=None))
    await asyncio.sleep(0)

    assert not scalar_started.is_set()
    assert not task.done()

    lock.release()

    assert await task == 1
    assert scalar_started.is_set()


@pytest.mark.anyio
async def test_delete_by_run_waits_for_thread_write_lock():
    """delete_by_run shares the same fence as delete_by_thread."""
    scalar_started = asyncio.Event()
    allow_scalar = asyncio.Event()
    allow_scalar.set()

    session = _PausedDeleteSession(scalar_started, allow_scalar)
    store = DbRunEventStore(lambda: session)

    lock = store._get_write_lock("t1")
    await lock.acquire()

    task = asyncio.create_task(store.delete_by_run("t1", "r1", user_id=None))
    await asyncio.sleep(0)

    assert not scalar_started.is_set()
    assert not task.done()

    lock.release()

    assert await task == 1
    assert scalar_started.is_set()
