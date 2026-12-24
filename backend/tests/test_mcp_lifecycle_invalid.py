"""Invalid ``mcpLifecycle`` must abort lazy MCP initialization deterministically.

An unverifiable ledger can never be published, so a retry loop that keeps
re-running discovery is both a hang and a resource leak. These tests drive the
real ``get_cached_mcp_tools()`` entry in a subprocess (with a timeout) so a
regression cannot hang the pytest worker.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_CONFIG = {"mcpServers": {"A": {"enabled": True, "type": "stdio", "command": "npx"}}, "skills": {}}

# 发现前在不可核实的分类账上中止:假发现计数器必
# 须停留在0,并且必须退役一个已存在的可持久绑定。
_INVALID_PROGRAM = textwrap.dedent(
    """
    import json
    import os
    from pathlib import Path

    import sinopharm.mcp.tools as tools_module
    from sinopharm.mcp import cache as cache_module
    from sinopharm.mcp import session_pool as session_pool_module

    cfg = Path(os.environ["DEER_FLOW_EXTENSIONS_CONFIG_PATH"])
    pool = session_pool_module.get_session_pool()
    pool.ensure_binding("A", "durable-fp", domain="deployment")

    calls = {"n": 0}

    from sinopharm.mcp.client import build_servers_config
    from sinopharm.mcp.session_pool import normalized_connection_fingerprint
    from sinopharm.mcp.tools import ServerDiscoveryResult

    async def _fake_by_server(*, extensions_config, server_names=None, session_pool=None, personal_user_id=None):
        calls["n"] += 1
        groups = {}
        for name, connection in build_servers_config(extensions_config).items():
            binding = None
            if connection.get("transport", "stdio") == "stdio":
                binding = session_pool.ensure_binding(name, normalized_connection_fingerprint(connection), domain="deployment")
            groups[name] = ServerDiscoveryResult(tools=("should-not-publish",), pool=session_pool if binding is not None else None, binding=binding)
        return groups

    tools_module.get_mcp_tools_by_server = _fake_by_server

    result = cache_module.get_cached_mcp_tools()
    print(json.dumps({
        "result": len(result),
        "discovery_calls": calls["n"],
        "old_pool_retired": pool._retired,
        "pool_singleton_is_none": session_pool_module._pool is None,
    }))
    """
)

# 同一调用一旦分类账固定，必须恢复，而无需重启。
_RECOVERY_PROGRAM = textwrap.dedent(
    """
    import json
    import os
    from pathlib import Path

    import sinopharm.mcp.tools as tools_module
    from sinopharm.mcp import cache as cache_module

    cfg = Path(os.environ["DEER_FLOW_EXTENSIONS_CONFIG_PATH"])
    calls = {"n": 0}

    from sinopharm.mcp.client import build_servers_config
    from sinopharm.mcp.session_pool import normalized_connection_fingerprint
    from sinopharm.mcp.tools import ServerDiscoveryResult

    async def _fake_by_server(*, extensions_config, server_names=None, session_pool=None, personal_user_id=None):
        calls["n"] += 1
        groups = {}
        for name, connection in build_servers_config(extensions_config).items():
            binding = None
            if connection.get("transport", "stdio") == "stdio":
                binding = session_pool.ensure_binding(name, normalized_connection_fingerprint(connection), domain="deployment")
            groups[name] = ServerDiscoveryResult(tools=("tool",), pool=session_pool if binding is not None else None, binding=binding)
        return groups

    tools_module.get_mcp_tools_by_server = _fake_by_server

    first = cache_module.get_cached_mcp_tools()
    first_calls = calls["n"]

    cfg.write_text(os.environ["DEER_FLOW_VALID_CONFIG"], encoding="utf-8")
    second = cache_module.get_cached_mcp_tools()

    print(json.dumps({
        "first": len(first),
        "first_calls": first_calls,
        "second": len(second),
        "total_calls": calls["n"],
    }))
    """
)


def _run_program(program: str, cfg: Path) -> dict:
    env = os.environ.copy()
    env["DEER_FLOW_EXTENSIONS_CONFIG_PATH"] = str(cfg)
    env["DEER_FLOW_VALID_CONFIG"] = json.dumps(_CONFIG)
    try:
        completed = subprocess.run(
            [sys.executable, "-c", program],
            cwd=str(Path(__file__).resolve().parent.parent),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("get_cached_mcp_tools() did not terminate on an invalid mcpLifecycle")
    assert completed.returncode == 0, f"worker failed ({completed.returncode})\n--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    return json.loads(completed.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "ledger",
    [
        {"version": 2, "servers": {}},
        {"version": 1, "servers": {"A": "a" * 32 + "\n"}},
    ],
)
def test_invalid_lifecycle_aborts_lazy_initialization_without_discovery(ledger, tmp_path):
    cfg = tmp_path / "extensions_config.json"
    cfg.write_text(json.dumps({**_CONFIG, "mcpLifecycle": ledger}), encoding="utf-8")

    payload = _run_program(_INVALID_PROGRAM, cfg)

    assert payload["result"] == 0
    assert payload["discovery_calls"] == 0  # 发现从未输入
    assert payload["old_pool_retired"] is True  # stale 绑定物不重复使用
    assert payload["pool_singleton_is_none"] is True


def test_invalid_lifecycle_recovers_after_the_config_is_fixed(tmp_path):
    cfg = tmp_path / "extensions_config.json"
    cfg.write_text(json.dumps({**_CONFIG, "mcpLifecycle": {"version": 2, "servers": {}}}), encoding="utf-8")

    payload = _run_program(_RECOVERY_PROGRAM, cfg)

    assert payload["first"] == 0
    assert payload["first_calls"] == 0
    assert payload["second"] == 1  # 合法配置初始化( L)
    assert payload["total_calls"] == 1
