"""Tests for the Buzz connector's persistent replay guard (seen-event store)."""

import asyncio
import json

import pytest

pytest.importorskip("coincurve")

from app.channels import buzz_nostr
from app.channels.buzz import BuzzChannel
from app.channels.buzz_seen_events import MAX_IDS_PER_CHANNEL, BuzzSeenEventStore
from app.channels.message_bus import MessageBus

# Keypairs镜像测试/ test_buzz_channel.py:
# 入门事件是签名验证的，所以测试夹具作者必须是真正的键盘。
SK3_HEX = "0000000000000000000000000000000000000000000000000000000000000003"
PK3_HEX = "f9308a019258c31049344f85f89d5229b531c845836f99b08601f113bce036f9"
SK_OWNER = "0000000000000000000000000000000000000000000000000000000000000005"
OWNER = buzz_nostr.parse_private_key(SK_OWNER).pubkey_hex
CHANNEL = "136852ee-63e1-49c2-8927-413b5ee8e5f7"


def _event(*, sk=SK_OWNER, kind=9, content="@Sinopharm hello", channel=CHANNEL, mentions=(PK3_HEX,), reply_to=None, created_at=1700000100):
    tags = [["h", channel]]
    if reply_to:
        tags.append(["e", reply_to])
    tags.extend(["p", m] for m in mentions)
    return buzz_nostr.sign_event(buzz_nostr.parse_private_key(sk), kind, tags, content, created_at)


# --店----------------------------------------------------------------------------------------------------------------------------------------------------------------------------


def test_memory_only_store_records_without_touching_disk(tmp_path):
    store = BuzzSeenEventStore(None)
    store.record(CHANNEL, "e1")
    assert store.seen(CHANNEL, "e1")
    assert not store.seen(CHANNEL, "e2")
    assert list(tmp_path.iterdir()) == []  # 哪里都写不出来


def test_persistent_store_round_trips_across_instances(tmp_path):
    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)
    store.record(CHANNEL, "e1")
    store.record(CHANNEL, "e2")
    reloaded = BuzzSeenEventStore(path)
    assert reloaded.seen(CHANNEL, "e1") and reloaded.seen(CHANNEL, "e2")
    assert not reloaded.seen(CHANNEL, "e3")
    assert not reloaded.seen("other-channel", "e1")


def test_per_channel_id_cap_evicts_oldest(tmp_path):
    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)
    for i in range(MAX_IDS_PER_CHANNEL + 5):
        store.record(CHANNEL, f"id-{i}")
    assert not store.seen(CHANNEL, "id-0")
    assert store.seen(CHANNEL, f"id-{MAX_IDS_PER_CHANNEL + 4}")
    # 顽固的形态也尊重盖子。
    persisted = json.loads(path.read_text())
    assert len(persisted[CHANNEL]) == MAX_IDS_PER_CHANNEL


def test_corrupt_store_file_fails_open_to_empty(tmp_path):
    path = tmp_path / "seen.json"
    path.write_text("{not json", encoding="utf-8")
    store = BuzzSeenEventStore(path)
    assert not store.seen(CHANNEL, "e1")
    store.record(CHANNEL, "e1")  # 以翻写方式在下一张记录中恢复
    assert BuzzSeenEventStore(path).seen(CHANNEL, "e1")


def test_empty_event_id_is_never_seen_or_recorded(tmp_path):
    store = BuzzSeenEventStore(tmp_path / "seen.json")
    store.record(CHANNEL, "")
    assert not store.seen(CHANNEL, "")


def test_unwritable_path_fails_open(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("")  # 存储需要父目录的文件
    store = BuzzSeenEventStore(blocker / "seen.json")
    store.record(CHANNEL, "e1")  # 写入失败， 登录， 没有加薪
    assert store.seen(CHANNEL, "e1")  # 记忆状态仍然有效


# --接通集成 --------------------------------------------------------------------------------------------------------------------------------------------------------------------------


def _started_with_store(store: BuzzSeenEventStore):
    ch = BuzzChannel(
        bus=MessageBus(),
        config={
            "relay_url": "wss://buzz.example.com",
            "private_key": SK3_HEX,
            "allowed_users": [OWNER],
            "seen_event_store": store,
        },
    )
    ch._keys = buzz_nostr.parse_private_key(SK3_HEX)
    captured = []

    async def publish(msg):
        captured.append(msg)

    ch._publish = publish
    return ch, captured


def _dispatch(ch, ev):
    asyncio.run(ch.handle_relay_frame(json.dumps(["EVENT", "sub1", ev])))


def test_redelivered_event_is_dropped_within_one_process(tmp_path):
    ch, captured = _started_with_store(BuzzSeenEventStore(tmp_path / "seen.json"))
    ev = _event()
    _dispatch(ch, ev)
    assert len(captured) == 1
    _dispatch(ch, ev)  # 中继重放同一事件(包括 `since` )
    assert len(captured) == 1


def test_redelivered_event_is_dropped_across_restart(tmp_path):
    """The bug: a relay reconnect after a gateway restart re-answered the last message."""
    path = tmp_path / "seen.json"
    ev = _event()
    store1 = BuzzSeenEventStore(path)
    ch1, captured1 = _started_with_store(store1)
    _dispatch(ch1, ev)
    assert len(captured1) == 1
    store1.flush()  # 同步测试等同于 BuzzChannel.stop () 为 flush ()

    # 模拟重启: 一个新通道实例， 新存储对象， 相同文件。
    ch2, captured2 = _started_with_store(BuzzSeenEventStore(path))
    _dispatch(ch2, ev)
    assert captured2 == []


def test_new_event_at_same_created_at_is_still_processed(tmp_path):
    """Dedupe is by id only: a same-second new event must never be skipped."""
    ch, captured = _started_with_store(BuzzSeenEventStore(tmp_path / "seen.json"))
    _dispatch(ch, _event(content="@Sinopharm first", created_at=1700000100))
    _dispatch(ch, _event(content="@Sinopharm second", created_at=1700000100))
    assert len(captured) == 2


def test_older_created_at_new_event_is_still_processed(tmp_path):
    """A clock-skewed author's new event (older timestamp) must never be skipped."""
    ch, captured = _started_with_store(BuzzSeenEventStore(tmp_path / "seen.json"))
    _dispatch(ch, _event(content="@Sinopharm newer", created_at=1700000200))
    _dispatch(ch, _event(content="@Sinopharm older-clock", created_at=1700000100))
    assert len(captured) == 2


def test_dropped_event_is_not_recorded_and_stays_replayable(tmp_path):
    """Only fully processed events are recorded — a gated drop must not poison the id."""
    store = BuzzSeenEventStore(tmp_path / "seen.json")
    ch, captured = _started_with_store(store)
    ev = _event(content="no mention here", mentions=())  # 掉入了标注的门
    _dispatch(ch, ev)
    assert captured == []
    assert not store.seen(CHANNEL, str(ev["id"]))


def test_replayed_connect_is_not_reprocessed(tmp_path):
    """A replayed /connect must not be re-answered with 'code invalid or expired'."""
    store = BuzzSeenEventStore(tmp_path / "seen.json")
    ch, captured = _started_with_store(store)
    replies = []

    async def fake_bind(code, author, channel_id):
        replies.append(code)

    ch._bind_connection = fake_bind
    ch._connection_repo = object()  # /connect is only consulted when connections are configured
    ev = _event(sk=SK_OWNER, content="/connect abc123", mentions=(PK3_HEX,))
    _dispatch(ch, ev)
    assert replies == ["abc123"]
    _dispatch(ch, ev)  # replay
    assert replies == ["abc123"]


def test_default_config_uses_memory_only_store():
    """Direct construction (no service wiring) must not persist anywhere."""
    ch = BuzzChannel(
        bus=MessageBus(),
        config={"relay_url": "wss://buzz.example.com", "private_key": SK3_HEX, "allowed_users": [OWNER]},
    )
    assert isinstance(ch._seen_events, BuzzSeenEventStore)
    assert ch._seen_events._path is None


def test_channel_cap_evicts_least_recently_recorded(tmp_path):
    from app.channels.buzz_seen_events import MAX_CHANNELS

    store = BuzzSeenEventStore(tmp_path / "seen.json")
    for i in range(MAX_CHANNELS):
        store.record(f"chan-{i}", f"id-{i}")
    # 触摸最古老的通道，这样 LRU 订购 move_to_end 保护它。
    store.record("chan-0", "id-0b")
    store.record("chan-new", "id-new")  # 将地图逐一溢出
    assert store.seen("chan-0", "id-0")  # 刷新 - > 幸存
    assert store.seen("chan-new", "id-new")
    assert not store.seen("chan-1", "id-1")  # 最新使用最少的被拆迁者坚
    # 持不变的形式也尊重盖子。
    persisted = json.loads((tmp_path / "seen.json").read_text())
    assert len(persisted) == MAX_CHANNELS
    assert "chan-1" not in persisted


def test_saves_are_coalesced_under_a_running_loop(tmp_path):
    """One timer (and at most one file write) per burst, not one write per record."""
    from app.channels import buzz_seen_events

    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)
    saves = []
    original_write_snapshot = store._write_snapshot

    def counting_write_snapshot(payload):
        saves.append(1)
        return original_write_snapshot(payload)

    store._write_snapshot = counting_write_snapshot

    async def burst():
        for i in range(50):
            store.record(CHANNEL, f"id-{i}")
        assert saves == []  # 尚未写入 : 循环中待取写回
        assert store._flush_handle is not None
        await asyncio.sleep(buzz_seen_events.FLUSH_DELAY_SECONDS + 0.1)

    asyncio.run(burst())
    assert len(saves) == 1
    persisted = json.loads(path.read_text())
    assert len(persisted[CHANNEL]) == 50


def test_flush_persists_pending_records_and_is_idempotent(tmp_path):
    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)

    async def record_only():
        store.record(CHANNEL, "e1")
        assert not path.exists()  # 仍在连接窗口内

    asyncio.run(record_only())
    store.flush()
    assert BuzzSeenEventStore(path).seen(CHANNEL, "e1")
    mtime = path.stat().st_mtime_ns
    store.flush()  # 无污秽 - > 没有重写
    assert path.stat().st_mtime_ns == mtime


def test_failed_save_leaves_no_tmp_files(tmp_path, monkeypatch):
    """A persistent write failure must not accumulate *.tmp files (ChannelStore parity)."""
    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("app.channels.buzz_seen_events.json.dump", boom)
    for i in range(3):
        store.record(CHANNEL, f"id-{i}")  # 同步上下文 - > 每张记录尝试保存
    assert not path.exists()
    assert [p.name for p in tmp_path.iterdir()] == []  # 无 *.tmp 垃圾
    monkeypatch.undo()
    store.record(CHANNEL, "id-3")  # 恢复: 下一冲坚持所有东西
    assert json.loads(path.read_text())[CHANNEL] == ["id-0", "id-1", "id-2", "id-3"]


def test_channel_stop_flushes_pending_records(tmp_path):
    """A clean stop must not lose records still inside the coalescing window."""
    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)
    ch, captured = _started_with_store(store)
    ev = _event()

    async def dispatch_then_stop():
        await ch.handle_relay_frame(json.dumps(["EVENT", "sub1", ev]))
        assert not path.exists()  # 尚未写回
        ch._running = True  # stop() 是从未启动的通道上的禁播
        ch.bus.subscribe_outbound(ch._on_outbound)
        await ch.stop()

    asyncio.run(dispatch_then_stop())
    assert len(captured) == 1
    assert BuzzSeenEventStore(path).seen(CHANNEL, str(ev["id"]))


@pytest.mark.parametrize("custom_path", [None, "/custom/seen.json"])
def test_service_wiring_injects_persistent_store_path(tmp_path, monkeypatch, custom_path):
    """The _start_channel wiring is what makes real deployments durable — a
    silent regression there would revert to memory-only with all unit tests green."""
    from app.channels.service import ChannelService

    captured_config = {}

    class StubChannel:
        def __init__(self, bus, config):
            captured_config.update(config)
            self.is_running = True

        async def start(self):
            pass

    class StubPaths:
        base_dir = str(tmp_path)

    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: StubPaths())
    monkeypatch.setattr("sinopharm.reflection.resolve_class", lambda path, base_class=None: StubChannel)

    service = ChannelService(channels_config={})
    service._running = True  # _start_channel只能由运行中的服务机构接收
    config = {"relay_url": "wss://x", "private_key": SK3_HEX}
    if custom_path is not None:
        config["seen_event_store_path"] = custom_path
    started = asyncio.run(service._start_channel("buzz", config))
    assert started
    expected = custom_path or str(tmp_path / "channels" / "buzz_seen_events.json")
    assert captured_config["seen_event_store_path"] == expected


def test_stale_timer_from_closed_loop_does_not_block_rescheduling(tmp_path):
    """A pending flush timer pinned to a since-closed loop must not stop the
    store from scheduling on a new loop (it would silently stop persisting)."""
    from app.channels import buzz_seen_events

    path = tmp_path / "seen.json"
    store = BuzzSeenEventStore(path)

    async def record_and_abandon():
        store.record(CHANNEL, "e1")  # 调度一个时间器在 THIS 循环...

    asyncio.run(record_and_abandon())  # 时间点燃前关闭的
    assert store._flush_handle is not None  # 被打碎的手柄能活过循环

    async def record_on_new_loop():
        store.record(CHANNEL, "e2")
        assert store._flush_loop is asyncio.get_running_loop()
        await asyncio.sleep(buzz_seen_events.FLUSH_DELAY_SECONDS + 0.1)

    asyncio.run(record_on_new_loop())
    persisted = json.loads(path.read_text())
    assert persisted[CHANNEL] == ["e1", "e2"]  # 这两张唱片都录入了磁盘
