"""Cross-worker (two-process) coverage for missed-history MCP ABA.

Problem this pins
-----------------
MCP reconciliation is *process-local*.  A Gateway worker installs a binding
epoch only for the transitions it personally observes.  A second worker sharing
the same ``extensions_config.json`` never runs that write, so the only thing it
can observe is the file it finds on its next staleness check.

A single process that commits A(v1) -> delete(A) -> A(v1) still advances A's
epoch: the committed planner compares each committed revision against the applied
baseline and therefore sees the intermediate delete.  That guarantee does not
survive across workers: W2's final file is equivalent to the revision W1 already
applied, so the read-side planner's "effective configuration unchanged" fast path
keeps A's old session.

This file is the end-to-end acceptance test for the shared ``mcpLifecycle``
generation ledger.  The writer is a real ``subprocess`` with its own
module globals, cache and session pool, committing through the same primitive the
Gateway routes use (``plan_mcp_lifecycle`` -> atomic write -> committed fence).
Asserting against one shared in-memory cache would not prove cross-process
behavior, so it is not done here.  No test-side token injection or explicit reset
is used to make these pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# 重新使用进程-局部的取用(配置编剧，录制会话，
# 假发现),所以读者状态的构建与同人套房完全相同。
from test_mcp_cache_reconciliation import (  # noqa: F401  (``reconciler`` fixture)
    _binding,
    _entry,
    _fingerprint,
    _initialize,
    _session_log,
    _stdio,
    _wait_until,
    _write_config,
    reconciler,
)

import sinopharm.mcp.cache as cache_module
from sinopharm.config.extensions_config import ExtensionsConfig
from sinopharm.mcp import session_pool as session_pool_module
from sinopharm.mcp.session_pool import MCPSessionPool, StaleMCPBindingError

# 其中一个网关工作进程在A删除后，用一个单独的翻译器将+相同的重置内容与共享配置进行对比。它打印了自己的时代，这样读者就可以在断言读者不这样做之前，证明作者真的退休。
_PEER_WORKER_PROGRAM = textwrap.dedent(
    """
    import copy
    import json
    import os
    from pathlib import Path

    from sinopharm.config.extensions_config import (
        ExtensionsConfig,
        atomic_write_extensions_config,
        extensions_config_file_lock,
        extensions_config_write_lock,
        reload_extensions_config,
        validate_raw_extensions_config,
    )
    from sinopharm.mcp import cache as cache_module
    from sinopharm.mcp import session_pool as session_pool_module
    from sinopharm.mcp.client import build_servers_config
    from sinopharm.mcp.lifecycle import LIFECYCLE_KEY, plan_mcp_lifecycle
    from sinopharm.mcp.session_pool import normalized_connection_fingerprint

    cfg = Path(os.environ["SINOPHARM_EXTENSIONS_CONFIG_PATH"])
    raw = json.loads(cfg.read_text(encoding="utf-8"))
    original_a = raw["mcpServers"]["A"]

    # W2 is a live worker: it already holds deployment bindings for A and B.
    pool = session_pool_module.get_session_pool()
    baseline = ExtensionsConfig.from_file(str(cfg))
    for name, connection in build_servers_config(baseline).items():
        pool.ensure_binding(
            name,
            normalized_connection_fingerprint(connection),
            domain="deployment",
        )
    cache_module.finish_mcp_reconciliation(
        cache_module.prepare_mcp_reconciliation(baseline, config_path=cfg)
    )
    a_epoch_baseline = pool._bindings[("deployment", "A")].epoch
    b_epoch_baseline = pool._bindings[("deployment", "B")].epoch


    def commit(previous, candidate):
        # Mirrors the controlled writer: validate the exact candidate, persist
        # config + ledger atomically, then install the fence under the config
        # write lock and finish teardown after releasing it.
        candidate[LIFECYCLE_KEY] = plan_mcp_lifecycle(previous, candidate)
        candidate_model = validate_raw_extensions_config(candidate)
        with extensions_config_write_lock, extensions_config_file_lock(cfg):
            atomic_write_extensions_config(cfg, candidate)
            reload_extensions_config(str(cfg))
            pending = cache_module.prepare_mcp_reconciliation(
                candidate_model, config_path=cfg
            )
        cache_module.finish_mcp_reconciliation(pending)


    # delete A (candidate is independent of the previous raw dict)
    previous = copy.deepcopy(raw)
    candidate = copy.deepcopy(raw)
    del candidate["mcpServers"]["A"]
    commit(previous, candidate)
    a_epoch_after_delete = pool._bindings[("deployment", "A")].epoch

    # identical re-add, same declaration order as the original file
    previous = copy.deepcopy(candidate)
    candidate = copy.deepcopy(candidate)
    candidate["mcpServers"] = {"A": original_a, **candidate["mcpServers"]}
    commit(previous, candidate)
    a_epoch_after_readd = pool._bindings[("deployment", "A")].epoch
    b_epoch_after_readd = pool._bindings[("deployment", "B")].epoch

    print(json.dumps({
        "a_epoch_baseline": a_epoch_baseline,
        "a_epoch_after_delete": a_epoch_after_delete,
        "a_epoch_after_readd": a_epoch_after_readd,
        "b_epoch_baseline": b_epoch_baseline,
        "b_epoch_after_readd": b_epoch_after_readd,
    }))
    """
)


# 第二名工作进程通过真实的网关变异路线(而不是计划/写出原始的),承担同样的 ABA,因此跨过程测试涵盖了完整的控制器协议:锁 -- > 读 -- > 候选 -- > 计划 -- > 验证
# -- > 写 -- > 承诺的栅栏。
_GATEWAY_WRITER_PROGRAM = textwrap.dedent(
    """
    import json
    import os
    from pathlib import Path

    from app.gateway.routers import mcp as mcp_router
    from app.gateway.routers.mcp import McpConfigUpdateRequest, McpServerConfigResponse
    from sinopharm.config.extensions_config import ExtensionsConfig
    from sinopharm.mcp import cache as cache_module
    from sinopharm.mcp import session_pool as session_pool_module
    from sinopharm.mcp.client import build_servers_config
    from sinopharm.mcp.session_pool import normalized_connection_fingerprint

    cfg = Path(os.environ["SINOPHARM_EXTENSIONS_CONFIG_PATH"])
    pool = session_pool_module.get_session_pool()
    baseline = ExtensionsConfig.from_file(str(cfg))
    for name, connection in build_servers_config(baseline).items():
        pool.ensure_binding(
            name,
            normalized_connection_fingerprint(connection),
            domain="deployment",
        )
    cache_module.finish_mcp_reconciliation(
        cache_module.prepare_mcp_reconciliation(baseline, config_path=cfg)
    )
    a_epoch_baseline = pool._bindings[("deployment", "A")].epoch
    b_epoch_baseline = pool._bindings[("deployment", "B")].epoch

    mcp_router._apply_mcp_server_delete("A")
    a_epoch_after_delete = pool._bindings[("deployment", "A")].epoch

    mcp_router._apply_mcp_servers_create(
        McpConfigUpdateRequest(
            mcp_servers={
                "A": McpServerConfigResponse(enabled=True, type="stdio", command="npx")
            }
        )
    )
    a_epoch_after_readd = pool._bindings[("deployment", "A")].epoch
    b_epoch_after_readd = pool._bindings[("deployment", "B")].epoch

    print(json.dumps({
        "a_epoch_baseline": a_epoch_baseline,
        "a_epoch_after_delete": a_epoch_after_delete,
        "a_epoch_after_readd": a_epoch_after_readd,
        "b_epoch_baseline": b_epoch_baseline,
        "b_epoch_after_readd": b_epoch_after_readd,
    }))
    """
)


def _run_worker(program: str, config_path: Path) -> dict:
    """Run one writer program in a second, independent interpreter."""
    env = os.environ.copy()
    env["SINOPHARM_EXTENSIONS_CONFIG_PATH"] = str(config_path)
    completed = subprocess.run(
        [sys.executable, "-c", program],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, f"peer worker failed ({completed.returncode})\n--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _run_peer_worker(config_path: Path) -> dict:
    """Commit delete(A) + identical re-add(A) through the plan/commit primitive."""
    return _run_worker(_PEER_WORKER_PROGRAM, config_path)


def _run_gateway_writer(config_path: Path) -> dict:
    """Commit delete(A) + identical re-add(A) through the real Gateway routes."""
    return _run_worker(_GATEWAY_WRITER_PROGRAM, config_path)


@pytest.mark.asyncio
async def test_peer_worker_delete_then_identical_readd_retires_only_that_server(
    reconciler,  # noqa: F811 - fixture imported from the sibling process-local suite
    monkeypatch,
    tmp_path,
):
    """A worker that never saw the delete must still retire A, and only A."""
    cfg = tmp_path / "extensions_config.json"
    pool = MCPSessionPool()
    session_pool_module._pool = pool
    log = _session_log()
    servers = {"A": _stdio("cmd-A"), "B": _stdio("cmd-B")}
    await _initialize(monkeypatch, cfg, servers, log)

    snapshot_before = cache_module._mcp_config_snapshot
    binding_a_before = _binding(pool, "A")
    binding_b_before = _binding(pool, "B")
    entry_b_before = _entry(pool, "B")

    peer = _run_peer_worker(cfg)

    # 精准: W2 真正将历史奉献给当地人， 并且让A退休。
    # 它的A通过墓碑和新的捆绑推进， 而B则未受任何影响。
    assert peer["a_epoch_after_delete"] > peer["a_epoch_baseline"]
    assert peer["a_epoch_after_readd"] > peer["a_epoch_after_delete"]
    assert peer["b_epoch_after_readd"] == peer["b_epoch_baseline"]

    # 精准:最终有效的 MCP 切片 W1 可以读取的是它已经应
    # 用的切片，然而文件(及其生命周期分类账)在它下面却被更改了。
    final_config = ExtensionsConfig.from_file(str(cfg))
    assert cache_module._effective_mcp_config_snapshot(final_config) == snapshot_before
    assert cache_module._get_config_signature(cfg) != cache_module._config_signature

    # 合同:观察共享的生命周期历史 A(新纪元，
    # 旧会话结束)同时保留B的绑定/会话完整。
    changed = cache_module.refresh_mcp_cache_if_active()
    assert changed is True

    binding_a_after = _binding(pool, "A")
    assert binding_a_after is not binding_a_before
    assert binding_a_after.epoch > binding_a_before.epoch

    assert _binding(pool, "B") is binding_b_before
    assert _entry(pool, "B") is entry_b_before

    await _wait_until(lambda: log["exited"].get("cmd-A") == 1)
    assert log["exited"].get("cmd-B") is None

    # 幂等性:指使被记录在应用修订中，因此再次
    # 观察同代是一发 force_rebind.
    assert cache_module.refresh_mcp_cache_if_active() is False
    assert _binding(pool, "A") is binding_a_after


@pytest.mark.asyncio
async def test_real_gateway_writer_delete_then_identical_readd_is_consumed_cross_process(
    reconciler,  # noqa: F811 - fixture imported from the sibling process-local suite
    monkeypatch,
    tmp_path,
):
    """The real Gateway delete/create writers must produce a cross-process-consumable ABA."""
    cfg = tmp_path / "extensions_config.json"
    pool = MCPSessionPool()
    session_pool_module._pool = pool
    log = _session_log()
    # 初始顺序为B,A,因为真实的创建路由附加了结
    # 尾处的再加A,然后再再复制这个准确的宣布命令。
    servers = {"B": _stdio("cmd-B"), "A": _stdio("npx")}
    await _initialize(monkeypatch, cfg, servers, log)

    snapshot_before = cache_module._mcp_config_snapshot
    binding_a_before = _binding(pool, "A")
    binding_b_before = _binding(pool, "B")
    entry_b_before = _entry(pool, "B")

    peer = _run_gateway_writer(cfg)

    assert peer["a_epoch_after_delete"] > peer["a_epoch_baseline"]
    assert peer["a_epoch_after_readd"] > peer["a_epoch_after_delete"]
    assert peer["b_epoch_after_readd"] == peer["b_epoch_baseline"]

    final_config = ExtensionsConfig.from_file(str(cfg))
    assert cache_module._effective_mcp_config_snapshot(final_config) == snapshot_before

    assert cache_module.refresh_mcp_cache_if_active() is True
    binding_a_after = _binding(pool, "A")
    assert binding_a_after is not binding_a_before
    assert _binding(pool, "B") is binding_b_before
    assert _entry(pool, "B") is entry_b_before
    await _wait_until(lambda: log["exited"].get("npx") == 1)
    assert log["exited"].get("cmd-B") is None

    assert cache_module.refresh_mcp_cache_if_active() is False
    assert _binding(pool, "A") is binding_a_after


@pytest.mark.asyncio
async def test_durable_only_without_baseline_is_retired_conservatively(
    reconciler,  # noqa: F811 - fixture imported from the sibling process-local suite
    monkeypatch,
    tmp_path,
):
    """No published cache and no applied baseline -> conservative deployment rebind."""
    cfg = tmp_path / "extensions_config.json"
    servers = {"A": _stdio("cmd-A"), "B": _stdio("cmd-B")}
    _write_config(cfg, servers)
    monkeypatch.setenv("SINOPHARM_EXTENSIONS_CONFIG_PATH", str(cfg))

    pool = MCPSessionPool()
    session_pool_module._pool = pool
    durable_a = pool.ensure_binding("A", _fingerprint(servers, "A"), domain="deployment")
    durable_b = pool.ensure_binding("B", _fingerprint(servers, "B"), domain="deployment")

    # 仅限持久后台任务:国家存在，但没有公布任何出版物，也没有记录过任何适用的订正。
    assert cache_module._cache_initialized is False
    assert cache_module._applied_mcp_revision is None

    peer = _run_peer_worker(cfg)
    assert peer["a_epoch_after_readd"] > peer["a_epoch_after_delete"] > peer["a_epoch_baseline"]

    # 没有可信的基线，因此整个部署域被保守
    # 地重新被吸取(个人状态未受影响);对于
    # 这第一点观察，选择性保存没有被声称。
    assert cache_module.refresh_mcp_cache_if_active() is True
    rebound_a = _binding(pool, "A")
    rebound_b = _binding(pool, "B")
    assert rebound_a is not durable_a and rebound_a.epoch > durable_a.epoch
    assert rebound_b is not durable_b and rebound_b.epoch > durable_b.epoch
    assert cache_module._applied_mcp_revision is not None
    assert cache_module._cache_initialized is False

    with pytest.raises(StaleMCPBindingError):
        await pool.get_session("A", "u:t", servers["A"], binding=durable_a)

    # 保守的再接力安装了稳定的基线:现在同样的
    # 修订是不开放的，而不是在每个刷新上重置。
    assert cache_module.refresh_mcp_cache_if_active() is False
