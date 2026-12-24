"""Stable installation references and agent tool selection, not an authorization system."""

from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sinopharm.config.extensions_config import ExtensionsConfig
from sinopharm.tools.mcp_metadata import get_mcp_source, is_mcp_tool


def installation_id(server_name: str, server: Mapping[str, Any]) -> str:
    metadata = server.get("capability")
    if isinstance(metadata, dict) and isinstance(metadata.get("id"), str) and metadata["id"]:
        return metadata["id"]
    # 现有配置在 a GET 期间不重写而被采用。名称
    # 是现有的不可变现运行时密钥。 未来保存保留此身份。
    return str(uuid5(NAMESPACE_URL, f"deerflow:mcp:{server_name}"))


def ambiguous_installation_ids(servers: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Count disabled entries too: enabling one must never widen another selection."""
    seen: set[str] = set()
    ambiguous: set[str] = set()
    for name, server in servers.items():
        identity = installation_id(name, server)
        if identity in seen:
            ambiguous.add(identity)
        seen.add(identity)
    return ambiguous


def filter_mcp_plugins(tools: list[Any], selected: list[str] | None, config: ExtensionsConfig) -> list[Any]:
    if selected is None:
        return tools
    ambiguous = ambiguous_installation_ids({name: server.model_dump() for name, server in config.mcp_servers.items()})
    wanted = set(selected) - ambiguous
    servers = {name for name, server in config.get_enabled_mcp_servers().items() if installation_id(name, server.model_dump()) in wanted}
    return [tool for tool in tools if not is_mcp_tool(tool) or (get_mcp_source(tool) or {}).get("server_name") in servers]
