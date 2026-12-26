"""Browser-facing APIs for user-owned IM channel bindings."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.channels.capabilities import supports_proactive_group_notifications, supports_proactive_notifications
from app.channels.runtime_config_store import (
    RuntimeConfigStore,
    apply_runtime_connection_config,
    merge_runtime_channel_configs,
    resolve_runtime_config_store,
)
from app.channels.wechat_qr_login import QRLoginError, WechatQRLogin
from app.gateway.deps import require_admin_user
from app.gateway.persistent_writes import run_drained_write
from sinopharm.config.channel_connections_config import ChannelConnectionsConfig
from sinopharm.config.deployment_config import multi_instance_declaration
from sinopharm.persistence.channel_connections import ChannelConnectionRepository
from sinopharm.persistence.engine import get_session_factory
from sinopharm.utils.file_io import await_drained

router = APIRouter(prefix="/api/channels", tags=["channel-connections"])
logger = logging.getLogger(__name__)

_STATE_TTL_SECONDS = 600
_MAX_PENDING_CONNECT_CODES_PER_PROVIDER = 5
_MASKED_CREDENTIAL_VALUE = "********"
_ADMIN_REQUIRED_DETAIL = "Admin privileges required to manage channel runtime credentials."


class ChannelCredentialFieldResponse(BaseModel):
    name: str
    label: str
    type: str = "text"
    required: bool = True


class ChannelProviderResponse(BaseModel):
    provider: str
    display_name: str
    enabled: bool
    configured: bool
    connectable: bool
    unavailable_reason: str | None = None
    auth_mode: str
    connection_status: str
    credential_fields: list[ChannelCredentialFieldResponse] = Field(default_factory=list)
    credential_values: dict[str, str] = Field(default_factory=dict)
    # 是否可以将任务列表更新推到此应用程序提供方执行
    # 主动推。 设置标签每张提供方纸牌随它一起被打出。
    proactive_notifications: bool = False
    proactive_group_notifications: bool = False


class ChannelProvidersResponse(BaseModel):
    enabled: bool
    providers: list[ChannelProviderResponse]


class ChannelConnectionResponse(BaseModel):
    id: str
    provider: str
    status: str
    external_account_id: str | None = None
    external_account_name: str | None = None
    workspace_id: str | None = None
    workspace_name: str | None = None
    scopes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChannelConnectionsResponse(BaseModel):
    connections: list[ChannelConnectionResponse]


class ChannelConnectResponse(BaseModel):
    provider: str
    mode: str
    url: str | None = None
    code: str
    instruction: str
    expires_in: int


class ChannelConnectRequest(BaseModel):
    group_name: str | None = Field(default=None, max_length=256)


class WechatQRLoginResponse(BaseModel):
    id: str
    status: Literal["pending", "scanned", "verification_required", "confirmed", "expired", "failed"]
    qrcode_content: str
    expires_in: int
    provider: ChannelProviderResponse | None = None
    error: Literal["network", "invalid_response", "verification_rejected", "verification_blocked", "already_bound"] | None = None


class WechatQRLoginPollRequest(BaseModel):
    verify_code: str | None = Field(default=None, pattern=r"^[0-9]{1,16}$")


class ChannelRuntimeConfigRequest(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


_PROVIDER_META: dict[str, dict[str, str]] = {
    "telegram": {"display_name": "Telegram", "auth_mode": "deep_link"},
    "slack": {"display_name": "Slack", "auth_mode": "binding_code"},
    "discord": {"display_name": "Discord", "auth_mode": "binding_code"},
    "feishu": {"display_name": "Feishu", "auth_mode": "binding_code"},
    "dingtalk": {"display_name": "DingTalk", "auth_mode": "binding_code"},
    "wechat": {"display_name": "WeChat", "auth_mode": "binding_code"},
    "wecom": {"display_name": "WeCom", "auth_mode": "binding_code"},
    "buzz": {"display_name": "Buzz", "auth_mode": "binding_code"},
    "qq": {"display_name": "QQ", "auth_mode": "binding_code"},
}

_CREDENTIAL_FIELDS: dict[str, tuple[dict[str, str], ...]] = {
    "telegram": (
        {"name": "bot_token", "label": "Bot token", "type": "password"},
        {"name": "bot_username", "label": "Bot username", "type": "text"},
    ),
    "slack": (
        {"name": "bot_token", "label": "Bot token", "type": "password"},
        {"name": "app_token", "label": "App token", "type": "password"},
    ),
    "discord": ({"name": "bot_token", "label": "Bot token", "type": "password"},),
    "feishu": (
        {"name": "app_id", "label": "App ID", "type": "text"},
        {"name": "app_secret", "label": "App secret", "type": "password"},
    ),
    "qq": (
        {"name": "app_id", "label": "App ID", "type": "text"},
        {"name": "client_secret", "label": "Client secret", "type": "password"},
    ),
    "dingtalk": (
        {"name": "client_id", "label": "Client ID", "type": "text"},
        {"name": "client_secret", "label": "Client secret", "type": "password"},
    ),
    "wechat": ({"name": "bot_token", "label": "Bot token", "type": "password"},),
    "wecom": (
        {"name": "bot_id", "label": "Bot ID", "type": "text"},
        {"name": "bot_secret", "label": "Bot secret", "type": "password"},
    ),
    "buzz": (
        {"name": "relay_url", "label": "Relay URL", "type": "text"},
        {"name": "private_key", "label": "Private key (hex or nsec)", "type": "password"},
    ),
}

_RUNTIME_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token",),
    "slack": ("bot_token", "app_token"),
    "discord": ("bot_token",),
    "feishu": ("app_id", "app_secret"),
    "dingtalk": ("client_id", "client_secret"),
    "qq": ("app_id", "client_secret"),
    "wechat": ("bot_token",),
    "wecom": ("bot_id", "bot_secret"),
    "buzz": ("relay_url", "private_key"),
}


def _get_user_id(request: Request) -> str:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return str(user.id)


def _get_app_config():
    from sinopharm.config.app_config import get_app_config

    return get_app_config()


async def _get_runtime_config_store(request: Request) -> RuntimeConfigStore:
    """The runtime config store, resolved once per process; every call on it blocks, so offload them."""
    store = getattr(request.app.state, "channel_runtime_config_store", None)
    if store is not None:
        return store
    # 解析从磁盘读取路径( 和 JSON 商店的文件);
    # 使其远离事件循环。 数据库库没有自己的状态。
    store = await asyncio.to_thread(resolve_runtime_config_store, _get_app_config(), cipher=getattr(request.app.state, "credentials_cipher", None))
    request.app.state.channel_runtime_config_store = store
    return store


async def _get_channel_connections_config(request: Request) -> ChannelConnectionsConfig:
    # 在每个请求上重新阅读，从未缓存于 app.state:
    # 另一个网关实例可能保存了自上一个请求以来的运行时
    # config e.g. Telegram username.
    config = getattr(request.app.state, "channel_connections_config", None)
    if not isinstance(config, ChannelConnectionsConfig):
        config = _get_app_config().channel_connections
    if not (config.enabled and config.telegram.enabled):
        # 只有Telegram深通的用户名来自运行时商店。
        return config
    return await asyncio.to_thread(apply_runtime_connection_config, config, store=await _get_runtime_config_store(request))


async def _get_channels_config(request: Request) -> dict[str, Any]:
    """``channels.*`` from config.yaml with the runtime config overlaid, read fresh for every request."""
    return await _load_channels_config(request, await _get_channel_connections_config(request))


async def _load_channels_config(request: Request, config: ChannelConnectionsConfig) -> dict[str, Any]:
    app_config = _get_app_config()
    extra = app_config.model_extra or {}
    channels_config = extra.get("channels")
    result = dict(channels_config) if isinstance(channels_config, dict) else {}
    await asyncio.to_thread(merge_runtime_channel_configs, result, config, store=await _get_runtime_config_store(request))
    if getattr(request.app.state, "gateway_role", "all") == "web":
        from app.channels.service import get_channel_service

        service = get_channel_service()
        if service is not None:
            await service.refresh_peer_status()
    return result


def _get_repository(request: Request, config: ChannelConnectionsConfig) -> ChannelConnectionRepository:
    repo = getattr(request.app.state, "channel_connection_repo", None)
    if isinstance(repo, ChannelConnectionRepository):
        return repo

    sf = get_session_factory()
    if sf is None:
        raise HTTPException(status_code=503, detail="Channel connection persistence is not available")

    # 在网关启动阶段（lifespan）从环境变量加载 SINOPHARM_CREDENTIALS_KEY。
    # 此处只复用已初始化的凭据加密器。
    repo = ChannelConnectionRepository(sf, cipher=getattr(request.app.state, "credentials_cipher", None))
    request.app.state.channel_connection_repo = repo
    return repo


def _provider_config(config: ChannelConnectionsConfig, provider: str):
    # 解析提供方配置只为已知提供方。 无限制的获取器会让一个请求提供的
    # 名称恰好与另一个配置属性相匹配 e.g. " 启用" / "
    # require_bound_identity " bul fields
    # 滑过404并返回一个非提供方值，而后调取者会将它贬低为提供方
    # 配置 AttributeError - > HTTP 500).
    if provider not in _PROVIDER_META:
        raise HTTPException(status_code=404, detail="Unknown channel provider")
    provider_config = getattr(config, provider, None)
    if provider_config is None:
        raise HTTPException(status_code=404, detail="Unknown channel provider")
    return provider_config


def _runtime_channel_configured(provider: str, channels_config: dict[str, Any]) -> bool:
    runtime_config = channels_config.get(provider)
    if not isinstance(runtime_config, dict) or not runtime_config.get("enabled", False):
        return False
    return all(str(runtime_config.get(key) or "").strip() for key in _RUNTIME_REQUIREMENTS[provider])


def _runtime_unavailable_reason(provider: str) -> str:
    meta = _PROVIDER_META.get(provider)
    display_name = meta["display_name"] if meta else provider
    return f"Enter the required {display_name} credentials to connect this channel."


def _runtime_not_running_reason(provider: str) -> str:
    meta = _PROVIDER_META.get(provider)
    display_name = meta["display_name"] if meta else provider
    return f"{display_name} channel is configured but is not running. Check the credentials and service logs."


def _runtime_channel_running(provider: str) -> bool | None:
    try:
        from app.channels.service import get_channel_service
    except Exception:
        logger.debug("Unable to inspect channel service status", exc_info=True)
        return None

    service = get_channel_service()
    if service is None:
        return None
    try:
        status = service.get_status()
    except Exception:
        logger.debug("Unable to read channel service status", exc_info=True)
        return None

    if not status.get("service_running"):
        return False
    channel_status = status.get("channels", {}).get(provider)
    if not isinstance(channel_status, dict):
        return None
    return bool(channel_status.get("running"))


async def _ensure_runtime_channel_ready_if_available(
    provider: str,
    channels_config: dict[str, Any],
) -> bool | None:
    runtime_config = channels_config.get(provider)
    if not isinstance(runtime_config, dict) or not runtime_config.get("enabled", False):
        return None

    try:
        from app.channels.service import get_channel_service
    except Exception:
        logger.debug("Unable to import channel service for readiness reconciliation", exc_info=True)
        return None

    service = get_channel_service()
    if service is None:
        return None

    ensure_channel_ready = getattr(service, "ensure_channel_ready", None)
    if ensure_channel_ready is None:
        return None

    try:
        return await ensure_channel_ready(provider, runtime_config)
    except Exception:
        logger.exception("Failed to reconcile runtime channel readiness")
        return False


def _provider_unavailable_reason(
    config: ChannelConnectionsConfig,
    channels_config: dict[str, Any],
    provider: str,
) -> str | None:
    provider_config = _provider_config(config, provider)
    if not provider_config.enabled:
        return None
    if not provider_config.configured:
        return _runtime_unavailable_reason(provider)
    if not _runtime_channel_configured(provider, channels_config):
        return _runtime_unavailable_reason(provider)
    if _runtime_channel_running(provider) is False:
        return _runtime_not_running_reason(provider)
    return None


def _provider_status(
    config: ChannelConnectionsConfig,
    channels_config: dict[str, Any],
    provider: str,
) -> tuple[dict[str, bool], str | None]:
    declared = config.provider_status(provider)
    unavailable_reason = _provider_unavailable_reason(config, channels_config, provider)
    configured = declared["configured"] and _runtime_channel_configured(provider, channels_config)
    return {"enabled": declared["enabled"], "configured": configured}, unavailable_reason


def _new_binding_code() -> str:
    return secrets.token_urlsafe(16)


async def _create_state(
    repo: ChannelConnectionRepository,
    *,
    owner_user_id: str,
    provider: str,
    metadata: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(UTC)
    state = _new_binding_code()
    # 原子删除过期后+计数+插入，这样连接一个所有者的
    # POST 无法每个都看到点 < 上限并全部插入到上限上。
    inserted = await repo.create_oauth_state_within_cap(
        owner_user_id=owner_user_id,
        provider=provider,
        state=state,
        expires_at=now + timedelta(seconds=_STATE_TTL_SECONDS),
        max_pending=_MAX_PENDING_CONNECT_CODES_PER_PROVIDER,
        now=now,
        metadata=metadata,
    )
    if not inserted:
        raise HTTPException(
            status_code=429,
            detail="Too many pending channel connection codes. Wait for existing codes to expire or use one of them.",
        )
    return state


def _connect_instruction(provider: str, code: str) -> str:
    if provider == "telegram":
        return f"Send /start {code} to the SinopharmClaw Telegram bot."
    meta = _PROVIDER_META.get(provider)
    if meta is None:
        raise HTTPException(status_code=404, detail="Unknown channel provider")
    return f"Send /connect {code} to the SinopharmClaw {meta['display_name']} bot."


def _connect_url(config: ChannelConnectionsConfig, provider: str, code: str) -> str | None:
    if provider == "telegram":
        provider_config = _provider_config(config, provider)
        return f"https://t.me/{provider_config.bot_username}?start={code}"
    if _PROVIDER_META.get(provider, {}).get("auth_mode") == "binding_code":
        return None
    raise HTTPException(status_code=404, detail="Unknown channel provider")


def _connection_updated_at(connection: dict[str, Any]) -> datetime:
    value = connection.get("updated_at")
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.min.replace(tzinfo=UTC)


def _newest_connection_by_provider(connections: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_provider: dict[str, dict[str, Any]] = {}
    for item in connections:
        existing = by_provider.get(item["provider"])
        if existing is None or _connection_updated_at(item) > _connection_updated_at(existing):
            by_provider[item["provider"]] = item
    return by_provider


def _credential_fields(provider: str) -> list[ChannelCredentialFieldResponse]:
    fields = _CREDENTIAL_FIELDS.get(provider)
    if fields is None:
        raise HTTPException(status_code=404, detail="Unknown channel provider")
    return [ChannelCredentialFieldResponse(**field) for field in fields]


def _credential_values(provider: str, channels_config: dict[str, Any]) -> dict[str, str]:
    runtime_config = channels_config.get(provider)
    if not isinstance(runtime_config, dict):
        return {}

    values: dict[str, str] = {}
    for field in _credential_fields(provider):
        value = str(runtime_config.get(field.name) or "").strip()
        if not value:
            continue
        values[field.name] = _MASKED_CREDENTIAL_VALUE if field.type == "password" else value
    return values


def _provider_response(
    config: ChannelConnectionsConfig,
    channels_config: dict[str, Any],
    provider: str,
    meta: dict[str, str],
    connection: dict[str, Any] | None = None,
) -> ChannelProviderResponse:
    from app.gateway.auth_disabled import is_auth_disabled

    status, unavailable_reason = _provider_status(config, channels_config, provider)
    if unavailable_reason is not None:
        # 已无法使用运行时提供方，因此一行被废弃的
        # "连接"行不得报告为连接。 其他状态
        # e.g. "被撤销") 保存下来，这样消费者
        # 仍然可以区分被撤销的约束与从未连接的约束。
        if connection and connection["status"] != "connected":
            connection_status = connection["status"]
        else:
            connection_status = "not_connected"
    elif connection:
        connection_status = connection["status"]
    elif is_auth_disabled() and status["configured"] and unavailable_reason is None:
        # Auth-disabled 本地模式将每个通道消息都传送给默认用户，因此一个已配置的运行中的通道不需要每个用户绑定。
        connection_status = "connected"
    else:
        connection_status = "not_connected"
    credential_values = _credential_values(provider, channels_config)
    if provider == "telegram" and not credential_values.get("bot_username"):
        bot_username = str(_provider_config(config, provider).bot_username or "").strip()
        if bot_username:
            credential_values["bot_username"] = bot_username
    return ChannelProviderResponse(
        provider=provider,
        display_name=meta["display_name"],
        enabled=status["enabled"],
        configured=status["configured"],
        connectable=status["enabled"] and status["configured"] and unavailable_reason is None,
        unavailable_reason=unavailable_reason,
        auth_mode=meta["auth_mode"],
        connection_status=connection_status,
        credential_fields=_credential_fields(provider),
        credential_values=credential_values,
        proactive_notifications=supports_proactive_notifications(provider),
        proactive_group_notifications=supports_proactive_group_notifications(provider),
    )


def _required_runtime_values(
    provider: str,
    values: dict[str, str],
    existing_config: dict[str, Any] | None = None,
) -> dict[str, str]:
    fields = _credential_fields(provider)
    cleaned: dict[str, str] = {}
    missing: list[str] = []
    existing_config = existing_config or {}
    for field in fields:
        raw_value = values.get(field.name, "")
        if field.type == "password" and raw_value == _MASKED_CREDENTIAL_VALUE:
            existing_value = str(existing_config.get(field.name) or "").strip()
            if existing_value:
                cleaned[field.name] = existing_value
                continue
        value = raw_value.strip() if isinstance(raw_value, str) else str(raw_value or "").strip()
        if field.required and not value:
            missing.append(field.label)
        cleaned[field.name] = value
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing required channel configuration: {', '.join(missing)}")
    return cleaned


async def _restart_runtime_channel_if_available(provider: str, runtime_config: dict[str, Any]) -> bool | None:
    try:
        from app.channels.service import get_channel_service
    except Exception:
        logger.exception("Failed to import channel service while configuring a runtime channel")
        return None

    service = get_channel_service()
    if service is None:
        return None
    return await service.configure_channel(provider, runtime_config)


async def _sync_runtime_channel_after_removal(provider: str, channels_config: dict[str, Any]) -> bool | None:
    try:
        from app.channels.service import get_channel_service
    except Exception:
        logger.exception("Failed to import channel service while disconnecting a runtime channel")
        return None

    service = get_channel_service()
    if service is None:
        return None

    runtime_config = channels_config.get(provider)
    if isinstance(runtime_config, dict) and runtime_config.get("enabled", False):
        return await service.configure_channel(provider, runtime_config)
    return await service.remove_channel(provider)


@router.get("/providers", response_model=ChannelProvidersResponse)
async def get_channel_providers(request: Request) -> ChannelProvidersResponse:
    config = await _get_channel_connections_config(request)
    channels_config = await _get_channels_config(request)
    repo = None
    if config.enabled:
        try:
            repo = _get_repository(request, config)
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
    owner_user_id = _get_user_id(request)
    connections = await repo.list_connections(owner_user_id) if repo is not None else []
    by_provider = _newest_connection_by_provider(connections)

    enabled_providers = [provider for provider in _PROVIDER_META if config.provider_status(provider)["enabled"]]
    # 准备状态调节是独立的，按提供方进行。
    # 同时运行，这样一个慢通道重启不会将整个
    # /providers 响应序列化。
    await asyncio.gather(
        *(_ensure_runtime_channel_ready_if_available(provider, channels_config) for provider in enabled_providers if _runtime_channel_configured(provider, channels_config)),
    )

    providers: list[ChannelProviderResponse] = []
    for provider in enabled_providers:
        connection = by_provider.get(provider)
        providers.append(_provider_response(config, channels_config, provider, _PROVIDER_META[provider], connection))
    return ChannelProvidersResponse(enabled=config.enabled, providers=providers)


@router.get("/connections", response_model=ChannelConnectionsResponse)
async def get_channel_connections(request: Request) -> ChannelConnectionsResponse:
    config = await _get_channel_connections_config(request)
    if not config.enabled:
        return ChannelConnectionsResponse(connections=[])
    repo = _get_repository(request, config)
    rows = await repo.list_connections(_get_user_id(request))
    connections = []
    for row in rows:
        if row.get("provider") == "wechat":
            # 旧的绑定将这个私人的路由符存储在元数据中。 新工作进程保留它加密。永远不要将遗留符符还给浏览器。
            row = {**row, "metadata": {key: value for key, value in (row.get("metadata") or {}).items() if key != "context_token"}}
        connections.append(ChannelConnectionResponse(**row))
    return ChannelConnectionsResponse(connections=connections)


@router.delete("/connections/{connection_id}", status_code=204)
async def disconnect_channel_connection(connection_id: str, request: Request) -> Response:
    config = await _get_channel_connections_config(request)
    if not config.enabled:
        raise HTTPException(status_code=400, detail="Channel connections are disabled")

    repo = _get_repository(request, config)
    disconnected = await repo.disconnect_connection(
        connection_id=connection_id,
        owner_user_id=_get_user_id(request),
    )
    if not disconnected:
        raise HTTPException(status_code=404, detail="Channel connection not found")
    return Response(status_code=204)


@router.delete("/{provider}/runtime-config", response_model=ChannelProviderResponse)
async def disconnect_channel_provider_runtime(provider: str, request: Request) -> ChannelProviderResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    if provider == "wechat":
        async with _get_wechat_qr_login(request).mutation():
            return await _disconnect_channel_provider_runtime(provider, request)
    return await _disconnect_channel_provider_runtime(provider, request)


async def _disconnect_channel_provider_runtime(provider: str, request: Request) -> ChannelProviderResponse:
    config = await _get_channel_connections_config(request)
    if not config.enabled:
        raise HTTPException(status_code=400, detail="Channel connections are disabled")

    provider_config = _provider_config(config, provider)
    if not provider_config.enabled:
        raise HTTPException(status_code=400, detail="Channel provider is not enabled")

    try:
        repo = _get_repository(request, config)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        repo = None

    current_channels_config = await _get_channels_config(request)
    candidate_channels_config = dict(current_channels_config)
    candidate_channels_config.pop(provider, None)

    stopped = await _sync_runtime_channel_after_removal(provider, candidate_channels_config)
    if stopped is False:
        display_name = _PROVIDER_META[provider]["display_name"]
        raise HTTPException(status_code=400, detail=f"Failed to stop {display_name} channel. Try again.")

    # 撤销 DB 连接行后， 执行存储/ 缓存仓库失败不能
    # 在存储器中离开存储器并缓存， 并说“ 断开连接 ”
    # DB 仍然持有“ 连接” 的行， 后期的重构将默默无声
    # reactivate.
    if repo is not None:
        await repo.disconnect_provider_connections(provider=provider)

    live_channels_config = await _commit_runtime_channel_config(request, provider, None)

    return _provider_response(config, live_channels_config, provider, _PROVIDER_META[provider])


@router.post("/{provider}/connect", response_model=ChannelConnectResponse)
async def connect_channel_provider(provider: str, request: Request, body: ChannelConnectRequest | None = None) -> ChannelConnectResponse:
    config = await _get_channel_connections_config(request)
    channels_config = await _get_channels_config(request)
    if not config.enabled:
        raise HTTPException(status_code=400, detail="Channel connections are disabled")

    provider_config = _provider_config(config, provider)
    if provider_config.enabled and _runtime_channel_configured(provider, channels_config):
        await _ensure_runtime_channel_ready_if_available(provider, channels_config)

    status, unavailable_reason = _provider_status(config, channels_config, provider)
    if not status["enabled"]:
        raise HTTPException(status_code=400, detail="Channel provider is not enabled")
    if unavailable_reason:
        raise HTTPException(status_code=400, detail=unavailable_reason)
    if not status["configured"]:
        raise HTTPException(status_code=400, detail="Channel provider is not configured")

    repo = _get_repository(request, config)
    group_name = body.group_name.strip() if body and body.group_name else ""
    if group_name and not supports_proactive_group_notifications(provider):
        raise HTTPException(status_code=422, detail="This channel does not support notification group names.")
    code = await _create_state(
        repo,
        owner_user_id=_get_user_id(request),
        provider=provider,
        metadata={"notification_group_name": group_name} if group_name else None,
    )
    return ChannelConnectResponse(
        provider=provider,
        mode=_PROVIDER_META[provider]["auth_mode"],
        url=_connect_url(config, provider, code),
        code=code,
        instruction=_connect_instruction(provider, code),
        expires_in=_STATE_TTL_SECONDS,
    )


@router.post("/{provider}/runtime-config", response_model=ChannelProviderResponse)
async def configure_channel_provider_runtime(
    provider: str,
    body: ChannelRuntimeConfigRequest,
    request: Request,
) -> ChannelProviderResponse:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    if provider == "wechat":
        async with _get_wechat_qr_login(request).mutation():
            return await _configure_channel_provider_runtime(provider, body, request)
    return await _configure_channel_provider_runtime(provider, body, request)


async def _configure_channel_provider_runtime(provider: str, body: ChannelRuntimeConfigRequest, request: Request) -> ChannelProviderResponse:
    config = await _get_channel_connections_config(request)
    if not config.enabled:
        raise HTTPException(status_code=400, detail="Channel connections are disabled")

    provider_config = _provider_config(config, provider)
    if not provider_config.enabled:
        raise HTTPException(status_code=400, detail="Channel provider is not enabled")

    channels_config = await _get_channels_config(request)
    existing = channels_config.get(provider)
    runtime_config = dict(existing) if isinstance(existing, dict) else {}
    values = _required_runtime_values(provider, body.values, runtime_config)
    runtime_config["enabled"] = True

    for key in _RUNTIME_REQUIREMENTS[provider]:
        runtime_config[key] = values[key]

    if provider == "telegram":
        # 深链用户名写入运行时通道配置（经 set_provider_config / apply_runtime_connection_config 生效），
        # 不直接修改 get_app_config() 缓存的配置实例。
        runtime_config["bot_username"] = values["bot_username"]

    return await _apply_runtime_channel_config(request, config, provider, runtime_config)


async def _commit_runtime_channel_config(
    request: Request,
    provider: str,
    runtime_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Persist one runtime config change, owned across cancellation, and return the config as now stored.

    The write bumps the provider's version in a database store, which is how
    the instance holding the provider's leader lease learns about it.
    """

    async def _commit() -> dict[str, Any]:
        store = await _get_runtime_config_store(request)
        if runtime_config is None:
            await run_drained_write("Disconnect channel runtime config", store.set_provider_disconnected, (), provider)
        else:
            await run_drained_write("Save channel runtime config", store.set_provider_config, (), provider, runtime_config)
        # 反读后， 反应也反映同时保存的兄弟姐
        # 妹提供方人) (在此或另一例子上)。
        return await _get_channels_config(request)

    return await await_drained(_commit())


async def _apply_runtime_channel_config(request: Request, config: ChannelConnectionsConfig, provider: str, runtime_config: dict[str, Any]) -> ChannelProviderResponse:
    # 拒绝在开始任何活动之前:商
    # 店无法持续到凭据年的运输,
    if not (await _get_runtime_config_store(request)).can_store_credentials:
        raise HTTPException(
            status_code=503,
            detail="Channel credentials cannot be stored: the credentials encryption key (SINOPHARM_CREDENTIALS_KEY) is unavailable. Check the Gateway logs, or configure the channel in config.yaml.",
        )
    started = await _restart_runtime_channel_if_available(provider, runtime_config)
    if started is False:
        display_name = _PROVIDER_META[provider]["display_name"]
        raise HTTPException(status_code=400, detail=f"Failed to start {display_name} channel. Check the values and try again.")

    live_channels_config = await _commit_runtime_channel_config(request, provider, runtime_config)

    return _provider_response(config, live_channels_config, provider, _PROVIDER_META[provider])


def _get_wechat_qr_login(request: Request) -> WechatQRLogin:
    manager = getattr(request.app.state, "wechat_qr_login", None)
    if manager is None:
        manager = WechatQRLogin()
        request.app.state.wechat_qr_login = manager
    return manager


async def _require_wechat_qr_login(request: Request) -> ChannelConnectionsConfig:
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    config = await _get_channel_connections_config(request)
    if not config.enabled or not config.wechat.enabled:
        raise HTTPException(status_code=400, detail="WeChat channel connections are disabled")
    # QR 会话和突变锁在一个过程中进行。当请求可以降落在不同工作进程身上时，在会话进入前拒绝每个 QR 路线。
    # WEB_CONCURRENCY 是未提供工作进程计数的乌维克回退。
    # 空白值表示"unset",如 Compose 命令的 ${GATEWAY_WORKERS:-1}处理。
    try:
        workers = int(os.environ.get("GATEWAY_WORKERS") or os.environ.get("WEB_CONCURRENCY") or "1")
    except ValueError:
        workers = 0
    # 复制品 Kubernetes 各经营一名工作进程。他们宣布为同龄人。
    if workers != 1 or multi_instance_declaration(_get_app_config()) is not None:
        raise HTTPException(
            status_code=503,
            detail=(
                "WeChat QR login requires a single Gateway worker. Set GATEWAY_WORKERS=1 (or WEB_CONCURRENCY=1 when using Uvicorn directly), "
                "run one Gateway instance without deployment.multi_instance / SINOPHARM_MULTI_INSTANCE, or enter a bot token manually."
            ),
        )
    return config


@router.post("/wechat/qr-login", response_model=WechatQRLoginResponse)
async def start_wechat_qr_login(request: Request, response: Response) -> dict[str, Any]:
    await _require_wechat_qr_login(request)
    channels = await _get_channels_config(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return await _get_wechat_qr_login(request).start(str(_get_user_id(request)), channels.get("wechat") or {})
    except QRLoginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post("/wechat/qr-login/{session_id}/poll", response_model=WechatQRLoginResponse)
async def poll_wechat_qr_login(session_id: str, request: Request, response: Response, body: WechatQRLoginPollRequest | None = None) -> dict[str, Any]:
    config = await _require_wechat_qr_login(request)
    response.headers["Cache-Control"] = "no-store"

    async def apply(credentials: dict[str, str]) -> dict[str, Any]:
        channels = await _get_channels_config(request)
        runtime_config = dict(channels.get("wechat") or {})
        runtime_config.update(credentials)
        runtime_config["enabled"] = True
        provider = await _apply_runtime_channel_config(request, config, "wechat", runtime_config)
        return provider.model_dump()

    try:
        return await _get_wechat_qr_login(request).poll(str(_get_user_id(request)), session_id, apply, verify_code=body.verify_code if body else None)
    except QRLoginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.delete("/wechat/qr-login/{session_id}", status_code=204)
async def cancel_wechat_qr_login(session_id: str, request: Request) -> Response:
    await _require_wechat_qr_login(request)
    try:
        await _get_wechat_qr_login(request).cancel(str(_get_user_id(request)), session_id)
    except QRLoginError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
