"""CachedHistorySaver composition vs. the saver's own full walk."""

from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver

from deerflow.runtime.checkpoint_cache.memory import MemoryCheckpointHistoryCache
from deerflow.runtime.checkpointer.cached_saver import CachedHistorySaver

PREFIX = "ckpt-hist:v1:testdb"


class _DictSaver(BaseCheckpointSaver):
    """Minimal in-memory saver. Deliberately does NOT override the delta
    history methods, so the base class full parent-chain walk is the
    differential oracle."""

    def __init__(self) -> None:
        super().__init__()
        self.checkpoints: dict[str, tuple[CheckpointTuple, ...]] = {}
        self.tuple_reads = 0
        self.history_walks = 0

    def put_tuple(self, tup: CheckpointTuple) -> None:
        cid = tup.config["configurable"]["checkpoint_id"]
        self.checkpoints[cid] = (tup,)

    def get_tuple(self, config):
        self.tuple_reads += 1
        configurable = config["configurable"]
        cid = configurable.get("checkpoint_id")
        if cid is None:
            cid = next(reversed(self.checkpoints), None)
            if cid is None:
                return None
        stored = self.checkpoints.get(cid)
        return stored[0] if stored else None

    async def aget_tuple(self, config):
        return self.get_tuple(config)

    def get_delta_channel_history(self, *, config, channels):
        self.history_walks += 1
        return super().get_delta_channel_history(config=config, channels=channels)

    async def aget_delta_channel_history(self, *, config, channels):
        self.history_walks += 1
        return await super().aget_delta_channel_history(config=config, channels=channels)

    # 未用抽象表面。
    def list(self, config, *, filter=None, before=None, limit=None):
        yield from ()

    def put(self, config, checkpoint, metadata, new_versions):
        raise NotImplementedError

    def put_writes(self, config, writes, task_id, task_path=""):
        raise NotImplementedError

    def delete_thread(self, thread_id):
        raise NotImplementedError


def _cfg(thread: str, cid: str | None) -> dict:
    configurable: dict[str, Any] = {"thread_id": thread, "checkpoint_ns": ""}
    if cid is not None:
        configurable["checkpoint_id"] = cid
    return {"configurable": configurable}


def _tup(thread: str, cid: str, parent: str | None, *, channel_values: dict, writes: list) -> CheckpointTuple:
    config = _cfg(thread, cid)
    parent_config = _cfg(thread, parent) if parent else None
    checkpoint = {"v": 1, "id": cid, "channel_values": channel_values, "channel_versions": {}, "versions_seen": {}, "updated_at": None}
    return CheckpointTuple(config=config, checkpoint=checkpoint, metadata={}, parent_config=parent_config, pending_writes=list(writes))


def _chain(saver: _DictSaver, thread: str = "t1") -> list[str]:
    """c0(seed snapshot) -> c1(writes w1) -> c2(writes w2)."""
    saver.put_tuple(_tup(thread, "c0", None, channel_values={"messages": ["seed-msg"]}, writes=[]))
    saver.put_tuple(_tup(thread, "c1", "c0", channel_values={}, writes=[("task1", "messages", "w1")]))
    saver.put_tuple(_tup(thread, "c2", "c1", channel_values={}, writes=[("task2", "messages", "w2")]))
    return ["c0", "c1", "c2"]


def _wrap(saver: _DictSaver, cache) -> CachedHistorySaver:
    return CachedHistorySaver(saver, cache, key_prefix=PREFIX)


class _DeletableSaver(_DictSaver):
    """Functional delete/prune so purge behavior is observable."""

    def __init__(self) -> None:
        super().__init__()
        self.deleted_threads: list[str] = []
        self.deleted_run_ids: list[list[str]] = []
        self.pruned_threads: list[list[str]] = []

    def delete_for_runs(self, run_ids):
        self.deleted_run_ids.append(list(run_ids))

    async def adelete_for_runs(self, run_ids):
        self.deleted_run_ids.append(list(run_ids))

    def _drop(self, thread_id: str) -> None:
        self.deleted_threads.append(thread_id)
        self.checkpoints = {cid: stored for cid, stored in self.checkpoints.items() if stored[0].config["configurable"]["thread_id"] != thread_id}

    def delete_thread(self, thread_id):
        self._drop(thread_id)

    async def adelete_thread(self, thread_id):
        self._drop(thread_id)

    def prune(self, thread_ids, *, strategy="keep_latest"):
        self.pruned_threads.append(list(thread_ids))

    async def aprune(self, thread_ids, *, strategy="keep_latest"):
        self.pruned_threads.append(list(thread_ids))


def _thread_entries(cache: MemoryCheckpointHistoryCache, thread_id: str) -> int:
    stem = f"{PREFIX}:{thread_id}:"
    return sum(1 for key in cache._data if key.startswith(stem))


@pytest.mark.anyio
async def test_adelete_thread_purges_only_that_threads_cache_entries():
    inner = _DeletableSaver()
    _chain(inner, "t1")
    # _DictSaver键拖曳由 checkpoint_id 单独表示: t2需要不同的 cids.
    inner.put_tuple(_tup("t2", "u0", None, channel_values={"messages": ["seed2"]}, writes=[]))
    inner.put_tuple(_tup("t2", "u1", "u0", channel_values={}, writes=[("task1", "messages", "x1")]))
    cache = MemoryCheckpointHistoryCache(max_entries=32)
    saver = _wrap(inner, cache)
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    await saver.aget_delta_channel_history(config=_cfg("t2", "u1"), channels=["messages"])
    assert _thread_entries(cache, "t1") > 0
    assert _thread_entries(cache, "t2") > 0

    await saver.adelete_thread("t1")

    assert inner.deleted_threads == ["t1"]
    assert inner.get_tuple(_cfg("t1", "c2")) is None  # 真相来源消失
    assert _thread_entries(cache, "t1") == 0  # 已清理的剩余历史载荷
    assert _thread_entries(cache, "t2") > 0  # 其他会话未加调整


def test_sync_delete_thread_purges_cache_entries():
    inner = _DeletableSaver()
    _chain(inner, "t1")
    cache = MemoryCheckpointHistoryCache(max_entries=32)
    saver = _wrap(inner, cache)
    saver.get_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    assert _thread_entries(cache, "t1") > 0

    saver.delete_thread("t1")

    assert inner.deleted_threads == ["t1"]
    assert _thread_entries(cache, "t1") == 0


@pytest.mark.anyio
async def test_prune_purges_rewritten_threads_cache_entries():
    inner = _DeletableSaver()
    _chain(inner, "t1")
    cache = MemoryCheckpointHistoryCache(max_entries=32)
    saver = _wrap(inner, cache)
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    assert _thread_entries(cache, "t1") > 0

    await saver.aprune(["t1"], strategy="keep_latest")

    assert inner.pruned_threads == [["t1"]]
    # 连锁店被改写:前春秋历史不能停留。
    assert _thread_entries(cache, "t1") == 0


@pytest.mark.anyio
async def test_delete_for_runs_delegates_without_cache_purge():
    """Run-scoped deletes cannot be mapped to threads cheaply; documented
    behavior is delegation with LRU/TTL-bounded residual retention."""
    inner = _DeletableSaver()
    _chain(inner, "t1")
    cache = MemoryCheckpointHistoryCache(max_entries=32)
    saver = _wrap(inner, cache)
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    entries_before = cache.stats().entries

    await saver.adelete_for_runs(["run-1"])  # 碱基级无线_DictSaver

    assert inner.deleted_run_ids == [["run-1"]]
    assert cache.stats().entries == entries_before


class _RecordingSaver(_DictSaver):
    """Captures the config passed into each fallback walk."""

    def __init__(self) -> None:
        super().__init__()
        self.walk_configs: list[dict] = []

    def get_delta_channel_history(self, *, config, channels):
        self.walk_configs.append(config)
        return super().get_delta_channel_history(config=config, channels=channels)

    async def aget_delta_channel_history(self, *, config, channels):
        self.walk_configs.append(config)
        return await super().aget_delta_channel_history(config=config, channels=channels)


@pytest.mark.anyio
async def test_composition_matches_full_walk_and_avoids_it():
    inner = _DictSaver()
    _chain(inner)
    cache = MemoryCheckpointHistoryCache(max_entries=16)
    saver = _wrap(inner, cache)

    # 冷:c1从快照母 C0 channel_values 出手作曲——无走道。
    h1 = await saver.aget_delta_channel_history(config=_cfg("t1", "c1"), channels=["messages"])
    assert h1["messages"]["writes"] == []
    assert h1["messages"]["seed"] == ["seed-msg"]
    assert inner.history_walks == 0

    # c2从缓存历史(c1)+c1的待发作:没有内行。
    # NOTE: 历史(c2)排除了c2' OWN 待写(它们属于下一个超步
    # 骤，按照 LangGraph 合同)——上行写作是c1'.
    h2 = await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    assert h2["messages"]["writes"] == [("task1", "messages", "w1")]
    assert h2["messages"]["seed"] == ["seed-msg"]
    assert inner.history_walks == 0  # 不变:组成，不是走

    # 分相道出神:与内救者自行出行全相同。
    oracle = _DictSaver()
    _chain(oracle)
    for cid in ("c0", "c1", "c2"):
        expected = await oracle.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        actual = await saver.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        assert actual == expected, cid


@pytest.mark.anyio
async def test_snapshot_parent_composes_without_parent_history_lookup():
    inner = _DictSaver()
    _chain(inner)
    # c3 直接在父 c1 上拥有 c0 式快照: 将 c1 重写为 channel_values.
    inner.put_tuple(_tup("t1", "c1b", "c0", channel_values={"messages": ["snap"]}, writes=[("t", "messages", "wx")]))
    inner.put_tuple(_tup("t1", "c2b", "c1b", channel_values={}, writes=[("t2", "messages", "wy")]))
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    h = await saver.aget_delta_channel_history(config=_cfg("t1", "c2b"), channels=["messages"])
    assert h["messages"] == {"writes": [("t", "messages", "wx")], "seed": ["snap"]}
    assert inner.history_walks == 0


@pytest.mark.anyio
async def test_root_checkpoint_history_is_empty_writes():
    inner = _DictSaver()
    _chain(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    h = await saver.aget_delta_channel_history(config=_cfg("t1", "c0"), channels=["messages"])
    assert h["messages"] == {"writes": []}
    assert "seed" not in h["messages"]


@pytest.mark.anyio
async def test_latest_config_caches_under_resolved_checkpoint_id():
    inner = _DictSaver()
    _chain(inner)
    cache = MemoryCheckpointHistoryCache(max_entries=16)
    saver = _wrap(inner, cache)
    await saver.aget_delta_channel_history(config=_cfg("t1", None), channels=["messages"])
    reads_after_first = inner.tuple_reads
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    # 第二通呼叫通过缓存的id解决:目标只有tuple,没有父调试。
    assert inner.tuple_reads == reads_after_first + 1


@pytest.mark.anyio
async def test_eviction_falls_back_to_walk_but_stays_correct():
    inner = _DictSaver()
    _chain(inner)
    cache = MemoryCheckpointHistoryCache(max_entries=1)
    saver = _wrap(inner, cache)
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])  # 冷: 回退走动
    await saver.aget_delta_channel_history(config=_cfg("t1", "c1"), channels=["messages"])  # Compose 人);驱逐c2 个入户
    h = await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])  # 通过缓存历史( c1) 重新编译
    assert h["messages"]["writes"] == [("task1", "messages", "w1")]
    assert h["messages"]["seed"] == ["seed-msg"]
    assert saver.stats()["full_walks"] == 0  # 冷读后通过递归 Compose 解决
    assert inner.history_walks == 0  # 决断永远不代表内行
    assert cache.stats().evictions >= 1


def test_sync_path_matches_async():
    inner = _DictSaver()
    _chain(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    h = saver.get_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])
    assert h["messages"]["writes"] == [("task1", "messages", "w1")]
    assert h["messages"]["seed"] == ["seed-msg"]


@pytest.mark.anyio
async def test_cold_resolve_never_delegates_to_inner_history():
    """Cold reads compose recursively (or walk themselves via aget_tuple):
    the inner saver's own history method is never called, so a 'latest'
    config cannot be re-resolved mid-resolution (the old pinned race is gone
    by construction)."""
    inner = _RecordingSaver()
    _chain(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    h = await saver.aget_delta_channel_history(config=_cfg("t1", None), channels=["messages"])
    assert h["messages"]["writes"] == [("task1", "messages", "w1")]
    assert h["messages"]["seed"] == ["seed-msg"]
    assert inner.walk_configs == [], "resolution must not delegate to the inner history walk"


def test_sync_cold_resolve_never_delegates_to_inner_history():
    inner = _RecordingSaver()
    _chain(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    h = saver.get_delta_channel_history(config=_cfg("t1", None), channels=["messages"])
    assert h["messages"]["writes"] == [("task1", "messages", "w1")]
    assert inner.walk_configs == []


@pytest.mark.anyio
async def test_recursive_resolve_caches_intermediate_levels():
    """Cold short chains resolve by recursive compose: every intermediate
    level is computed once and cached, later reads hit directly."""
    inner = _DictSaver()
    _chain(inner)
    inner.put_tuple(_tup("t1", "c3", "c2", channel_values={}, writes=[("task3", "messages", "w3")]))
    oracle = _DictSaver()
    _chain(oracle)
    oracle.put_tuple(_tup("t1", "c3", "c2", channel_values={}, writes=[("task3", "messages", "w3")]))
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))

    await saver.aget_delta_channel_history(config=_cfg("t1", "c3"), channels=["messages"])
    reads_after_cold = inner.tuple_reads

    for cid in ("c0", "c1", "c2", "c3"):
        expected = await oracle.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        actual = await saver.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        assert actual == expected, cid
    # 现在每个关卡都暖和:每个读取成本都精确地讲是目标拖拉。
    assert inner.tuple_reads - reads_after_cold == 4


@pytest.mark.anyio
async def test_deep_cold_chain_delegates_one_inner_walk_at_depth_limit():
    """A cold chain deeper than the compose budget resolves the deepest
    reached level with ONE inner fast-path walk (2 SQL), caches every level
    above it, and leaves deeper ancestors cold until asked."""
    inner = _DictSaver()
    # 深度为 12 的链 c0(seed) ← c1 ← … ← c11 超出预算。
    inner.put_tuple(_tup("t1", "c0", None, channel_values={"messages": ["seed-msg"]}, writes=[]))
    for i in range(1, 12):
        inner.put_tuple(_tup("t1", f"c{i}", f"c{i - 1}", channel_values={}, writes=[("task", "messages", f"w{i}")]))
    oracle = _DictSaver()
    oracle.put_tuple(_tup("t1", "c0", None, channel_values={"messages": ["seed-msg"]}, writes=[]))
    for i in range(1, 12):
        oracle.put_tuple(_tup("t1", f"c{i}", f"c{i - 1}", channel_values={}, writes=[("task", "messages", f"w{i}")]))
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=64))

    h = await saver.aget_delta_channel_history(config=_cfg("t1", "c11"), channels=["messages"])
    assert saver.stats()["full_walks"] == 1
    assert inner.history_walks == 1  # 正好一个快速的步行
    assert h["messages"]["writes"] == [("task", "messages", f"w{i}") for i in range(1, 11)]
    assert h["messages"]["seed"] == ["seed-msg"]

    reads_after_cold = inner.tuple_reads
    for cid in [f"c{i}" for i in range(12)]:
        expected = await oracle.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        actual = await saver.aget_delta_channel_history(config=_cfg("t1", cid), channels=["messages"])
        assert actual == expected, cid
    # 寒后发热为:c2..c11. 读取:c0=1 (根，无父母); 发热为:c.
    # c1=2(目标+快照母体c0);c2..c11=每只一。
    assert inner.tuple_reads - reads_after_cold == 13


@pytest.mark.anyio
async def test_stats_expose_composition_counters():
    inner = _DictSaver()
    _chain(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    await saver.aget_delta_channel_history(config=_cfg("t1", "c2"), channels=["messages"])  # 冷:递归性 Compose ×2,取暖c1+c2
    await saver.aget_delta_channel_history(config=_cfg("t1", "c1"), channels=["messages"])  # 直接命中 (warmed) Compose:增加
    # c3(父母为c2,不是快照) AFTER 冷读-c3
    # 不是缓存而是历史(c2),所以c3作曲时没有走行。
    inner.put_tuple(_tup("t1", "c3", "c2", channel_values={}, writes=[("task3", "messages", "w3")]))
    h3 = await saver.aget_delta_channel_history(config=_cfg("t1", "c3"), channels=["messages"])
    assert h3["messages"]["writes"] == [("task1", "messages", "w1"), ("task2", "messages", "w2")]
    stats = saver.stats()
    assert stats["full_walks"] == 0
    assert stats["compose_hits"] == 3  # c1级+ C2级(冷)+克3级
    assert stats["hits"] >= 1


# ----------------------------------------------------------------------
# 出道出道写出命令: Compose 道要与内行出道者所持的"出道"
# task_id,"出道"(idx)等命令一致，而不能与"入道"("出道")相通。
#
# 这些用的是 REAL InMemorySaver (不是_DictSaver):
# 底等三角地行走返回时按存储顺序写出，但 InMemorySaver本地覆盖类型
# a 检查点'' 作者: (task_id, idx) (中文(简体) ).
# CheckpointTuple.pending_writes,缓存由它组成，它保持
# 到货顺序。一个粉丝出局的超步附加几个频道的写作到一个频道检查点当他们出来的时候,
# 联合国 task_id 顺序(按任意顺序完成的并行任务),从
# 原始构造 pending_writes 除非缓存重新建立
# task_id, idx) 顺序。 _DictSaver 无法捕捉
# 到这一点(它的行走是未分类的基础执行),所以回归就在这里存在。
# ----------------------------------------------------------------------

_FANOUT_CHANNEL = "messages"


def _seed_fanout_thread(saver: InMemorySaver) -> dict:
    """Build root -> snapshot(c1, two out-of-order fan-out writes) -> c2 target.

    c1 carries ``channel_values[messages]`` (a snapshot seed) AND two writes for
    ``messages`` deliberately inserted in DESCENDING task_id order (``task-b``
    before ``task-a``). Materializing c2 composes THROUGH c1, exercising
    ``_channel_writes`` on c1's ``pending_writes``. Returns c2's config.
    """
    thread_id = f"fanout-{uuid4().hex}"
    base = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}

    cfg0 = saver.put(base, empty_checkpoint(), {}, {})

    c1 = empty_checkpoint()
    c1["channel_values"] = {_FANOUT_CHANNEL: ["seed"]}
    c1["channel_versions"] = {_FANOUT_CHANNEL: "1"}
    cfg1 = saver.put(cfg0, c1, {}, {_FANOUT_CHANNEL: "1"})
    # 到达令是故意 task_id 命令的倒置。
    saver.put_writes(cfg1, [(_FANOUT_CHANNEL, ["fan-b"])], "task-b")
    saver.put_writes(cfg1, [(_FANOUT_CHANNEL, ["fan-a"])], "task-a")

    return saver.put(cfg1, empty_checkpoint(), {}, {})


def _write_task_ids(history: dict[str, Any]) -> list[str]:
    return [w[0] for w in history[_FANOUT_CHANNEL]["writes"]]


@pytest.mark.anyio
async def test_fanout_compose_matches_inner_canonical_order():
    """Composed fan-out history must equal the inner saver's native walk,
    ordered by task_id, regardless of the writes' arrival order."""
    oracle = InMemorySaver()
    oracle_cfg = _seed_fanout_thread(oracle)
    expected = await oracle.aget_delta_channel_history(config=oracle_cfg, channels=[_FANOUT_CHANNEL])
    assert _write_task_ids(expected) == ["task-a", "task-b"]  # 犬科命令

    inner = InMemorySaver()
    cfg = _seed_fanout_thread(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    composed = await saver.aget_delta_channel_history(config=cfg, channels=[_FANOUT_CHANNEL])

    assert _write_task_ids(composed) == _write_task_ids(expected)
    assert composed[_FANOUT_CHANNEL]["writes"] == expected[_FANOUT_CHANNEL]["writes"]


def test_sync_fanout_compose_matches_inner_canonical_order():
    """Sync twin: the sync compose path must preserve the same canonical order."""
    oracle = InMemorySaver()
    oracle_cfg = _seed_fanout_thread(oracle)
    expected = oracle.get_delta_channel_history(config=oracle_cfg, channels=[_FANOUT_CHANNEL])
    assert _write_task_ids(expected) == ["task-a", "task-b"]

    inner = InMemorySaver()
    cfg = _seed_fanout_thread(inner)
    saver = _wrap(inner, MemoryCheckpointHistoryCache(max_entries=16))
    composed = saver.get_delta_channel_history(config=cfg, channels=[_FANOUT_CHANNEL])

    assert _write_task_ids(composed) == _write_task_ids(expected)
    assert composed[_FANOUT_CHANNEL]["writes"] == expected[_FANOUT_CHANNEL]["writes"]
