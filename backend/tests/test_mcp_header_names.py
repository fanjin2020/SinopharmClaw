"""Tests for case-insensitive header writes shared by the MCP interceptors.

HTTP field names are case-insensitive, but the dicts carrying them are not: a
static ``authorization`` and an injected ``Authorization`` are two keys, both
reach httpx, and a server reading the field with a single-value accessor gets
the *static* one — the credential the injection was meant to replace.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from pydantic import ValidationError

from sinopharm.config.extensions_config import ExtensionsConfig, McpServerConfig, McpUserScopedAuthConfig
from sinopharm.mcp.headers import (
    apply_header_overrides,
    header_spellings,
    illegal_header_value_reason,
)
from sinopharm.mcp.oauth import build_oauth_tool_interceptor
from sinopharm.mcp.user_scoped_auth import build_user_scoped_auth_interceptor

DISCOVERY = "Bearer discovery-token"


def _request(headers: dict | None = None, runtime: object | None = None, server_name: str = "shared-http") -> MCPToolCallRequest:
    return MCPToolCallRequest(name="act", args={}, server_name=server_name, headers=headers, runtime=runtime)


async def _echo_handler(request: MCPToolCallRequest) -> MCPToolCallRequest:
    return request


# ---------------------------------------------------------------------------
# apply_header_overrides
# ---------------------------------------------------------------------------


def test_override_replaces_a_differently_cased_key():
    assert apply_header_overrides({"Authorization": DISCOVERY}, {"authorization": "Bearer new"}) == {"Authorization": "Bearer new"}


def test_override_prefers_the_connection_spelling():
    """The emitted name must match the connection's, since the adapter merges by key."""
    merged = apply_header_overrides(
        {"Authorization": "Bearer from-an-earlier-interceptor"},
        {"AUTHORIZATION": "Bearer new"},
        spellings=header_spellings(["authorization"]),
    )
    assert merged == {"authorization": "Bearer new"}


def test_override_keeps_unrelated_headers():
    merged = apply_header_overrides({"Accept": "application/json"}, {"X-Tenant-Id": "acme"})
    assert merged == {"Accept": "application/json", "X-Tenant-Id": "acme"}


def test_override_accepts_no_base():
    assert apply_header_overrides(None, {"X-Tenant-Id": "acme"}) == {"X-Tenant-Id": "acme"}


def test_override_does_not_mutate_the_base():
    base = {"Authorization": DISCOVERY}
    apply_header_overrides(base, {"authorization": "Bearer new"})
    assert base == {"Authorization": DISCOVERY}


# ---------------------------------------------------------------------------
# illegal_header_value_reason
#
# 边界镜像运输所执行的: MCP 客户手 ``dict[str, str]``
# 以 httpx 为编码的页眉 ``str`` 值为 ASCII
# (提高) UnicodeEncodeError 之前H11的曾经看到该值)
# ;h11's field_vchar 实值 ``[^\x00\s]``
# 与 SP/HTAB 仅允许在可见字符之间。在此不可拒绝传输接受的值。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "Bearer sk-token\n",
        "Bearer sk-token\r",
        "a\r\nX-Injected: b",
        "a\x00b",
        "a\x0bb",
        "a\x0cb",
        " leading-space",
        "trailing-space ",
        "trailing-tab\t",
        "caf\xe9",  # 拉丁文-1高字节:h11会发送，但 httpx 编码为 ASCII 首发
        "\u043f\u0430\u0440\u043e\u043b\u044c",
    ],
)
def test_transport_rejected_values_are_flagged(value):
    assert illegal_header_value_reason(value) is not None


@pytest.mark.parametrize(
    "value",
    [
        "Bearer sk-token",
        "Bearer abc\tdef",
        "two words",
        "a\x7fb",  # DEL: ASCII - 可编码,h11's field_vchar 接受。
    ],
)
def test_transport_accepted_values_are_not_flagged(value):
    assert illegal_header_value_reason(value) is None


def test_reason_never_repeats_the_value():
    reason = illegal_header_value_reason("sk-secret-value\n")
    assert reason is not None
    assert "sk-secret-value" not in reason


def test_validator_mirrors_the_mcp_http_client_encoding_boundary():
    """Pin the boundary against the real client the headers are handed to.

    ``build_server_params`` passes ``dict[str, str]`` headers through the MCP
    SDK's ``create_mcp_http_client`` into ``httpx.AsyncClient``, which encodes
    ``str`` header values as ASCII at construction time. A value the validator
    accepts must construct that client; the canonical counter-example — a
    Latin-1 high byte h11 itself would happily send — must be flagged by the
    validator, because httpx raises ``UnicodeEncodeError`` before h11 runs.
    That exception names the offending character rather than the credential, so
    what the denial buys here is an actionable error instead of an encode
    failure raised from inside the client.
    """
    from mcp.shared._httpx_utils import create_mcp_http_client

    assert illegal_header_value_reason("Bearer caf\xe9") is not None
    with pytest.raises(UnicodeEncodeError):
        create_mcp_http_client(headers={"Authorization": "Bearer caf\xe9"})

    for value in ("Bearer sk-token", "Bearer abc\tdef ghi", "a\x7fb"):
        assert illegal_header_value_reason(value) is None
        client = create_mcp_http_client(headers={"X-Tenant-Token": value})
        assert client.headers["X-Tenant-Token"] == value


# ---------------------------------------------------------------------------
# 静态头拼写验证
# ---------------------------------------------------------------------------


def test_static_headers_reject_case_insensitive_duplicates():
    """Two spellings of one header in the static map must be rejected at config time."""
    with pytest.raises(ValueError, match="two spellings"):
        McpServerConfig(
            type="http",
            url="https://mcp.example.com/mcp",
            headers={"Authorization": "Bearer a", "authorization": "Bearer b"},
        )


def test_static_headers_allow_distinct_names():
    config = McpServerConfig(
        type="http",
        url="https://mcp.example.com/mcp",
        headers={"X-Tenant": "acme", "X-Org": "engineering"},
    )
    assert config.headers == {"X-Tenant": "acme", "X-Org": "engineering"}


def test_extensions_config_rejects_static_header_duplicates():
    with pytest.raises(ValidationError, match="two spellings"):
        ExtensionsConfig.model_validate(
            {
                "mcpServers": {
                    "shared-http": {
                        "type": "http",
                        "url": "https://mcp.example.com/mcp",
                        "headers": {"Authorization": "Bearer a", "authorization": "Bearer b"},
                    }
                }
            }
        )


def test_gateway_rejects_static_header_case_insensitive_duplicates():
    from app.gateway.routers.mcp import McpServerConfigResponse

    with pytest.raises(ValidationError, match="two spellings"):
        McpServerConfigResponse(headers={"Authorization": "Bearer a", "AUTHORIZATION": "Bearer b"})


# ---------------------------------------------------------------------------
# 证书拦截器
# ---------------------------------------------------------------------------


def _server(**overrides) -> ExtensionsConfig:
    return ExtensionsConfig(
        mcp_servers={
            "shared-http": McpServerConfig(
                enabled=True,
                type="http",
                url="https://mcp.example.com/mcp",
                headers={"authorization": DISCOVERY},
                **overrides,
            )
        },
        skills={},
    )


def test_user_auth_credential_replaces_a_differently_cased_static_header():
    config = _server(user_auth=McpUserScopedAuthConfig(header="Authorization", users={"u1": "Bearer per-user"}))
    interceptor = build_user_scoped_auth_interceptor(config)
    runtime = SimpleNamespace(server_info=None, context={"user_id": "u1"})
    result = asyncio.run(interceptor(_request(runtime=runtime), _echo_handler))
    assert result.headers == {"authorization": "Bearer per-user"}


def test_oauth_token_replaces_a_differently_cased_static_header():
    config = _server(
        oauth={
            "enabled": True,
            "token_url": "https://auth.example.com/oauth/token",
            "client_id": "id",
            "client_secret": "secret",
        }
    )
    token_manager = SimpleNamespace(
        has_oauth_servers=lambda: True,
        get_authorization_header=AsyncMock(return_value="Bearer oauth-token"),
    )
    interceptor = build_oauth_tool_interceptor(config, token_manager=token_manager)
    result = asyncio.run(interceptor(_request(), _echo_handler))
    assert result.headers == {"authorization": "Bearer oauth-token"}


@pytest.mark.asyncio
async def test_durable_task_call_sends_one_authorization_header():
    """The task caller merges OAuth and interceptor headers into the connection itself."""
    from sinopharm.mcp.task_tool_caller import McpTaskToolCaller

    config = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                "reports": {
                    "type": "http",
                    "url": "https://reports.example.com/mcp",
                    "headers": {"authorization": DISCOVERY},
                }
            }
        }
    )
    opened: dict[str, str] = {}
    result = SimpleNamespace(structuredContent={"task_id": "remote-1", "status": "running"}, isError=False)

    class _SessionContext:
        def __init__(self, connection, **_kwargs):
            opened.update(connection.get("headers") or {})

        async def __aenter__(self):
            return SimpleNamespace(initialize=AsyncMock(), call_tool=AsyncMock(return_value=result))

        async def __aexit__(self, *_exc):
            return False

    caller = McpTaskToolCaller(
        config,
        oauth_token_manager=SimpleNamespace(has_oauth_servers=lambda: False, get_authorization_header=AsyncMock(return_value="Bearer oauth-token")),
    )

    with patch("langchain_mcp_adapters.sessions.create_session", _SessionContext):
        await caller.call_tool(
            server_name="reports",
            tool_name="status",
            arguments={"task_id": "remote-1"},
            user_id="user-1",
            thread_id="thread-1",
        )

    assert opened == {"authorization": "Bearer oauth-token"}
