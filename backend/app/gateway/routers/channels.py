"""Gateway router for IM channel management."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.gateway.deps import require_admin_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/channels", tags=["channels"])

_ADMIN_REQUIRED_DETAIL = "Admin privileges required to manage channel runtime workers."


class ChannelStatusResponse(BaseModel):
    service_running: bool
    channels: dict[str, dict]


class ChannelRestartResponse(BaseModel):
    success: bool
    message: str


@router.get("/", response_model=ChannelStatusResponse)
async def get_channels_status() -> ChannelStatusResponse:
    """Get the status of all IM channels."""
    from app.channels.service import get_channel_service

    service = get_channel_service()
    if service is None:
        return ChannelStatusResponse(service_running=False, channels={})
    refresh = getattr(service, "refresh_peer_status", None)
    if refresh is not None:
        await refresh()
    status = service.get_status()
    return ChannelStatusResponse(**status)


@router.post("/{name}/restart", response_model=ChannelRestartResponse)
async def restart_channel(name: str, request: Request) -> ChannelRestartResponse:
    """Restart a specific IM channel."""
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)

    from app.channels.service import get_channel_service

    service = get_channel_service()
    if service is None:
        raise HTTPException(status_code=503, detail="Channel service is not running")

    if getattr(service, "runs_transports", True) is False:
        return ChannelRestartResponse(success=False, message="当前 Web 实例只接收请求，尚不支持远程重启通道。请在持有连接的 Worker 上重启。")
    success = await service.restart_channel(name)
    if success:
        logger.info("Channel %s restarted successfully", name)
        return ChannelRestartResponse(success=True, message=f"Channel {name} restarted successfully")
    leader = service.leader_of(name) if hasattr(service, "leader_of") else None
    if isinstance(leader, str) and leader != getattr(service, "lease_owner_id", None):
        # 请求到达了其他实例，只有持有该通道租约的进程才能重启连接。
        logger.info("Channel %s restart declined: Gateway instance %s holds its leader lease", name, leader)
        return ChannelRestartResponse(success=False, message=f"Channel {name} is connected by another Gateway instance ({leader}); it can only be restarted there")
    logger.warning("Failed to restart channel %s", name)
    return ChannelRestartResponse(success=False, message=f"Failed to restart channel {name}")
