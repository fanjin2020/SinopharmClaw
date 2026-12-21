"""登录来源与客户端地址共用的可信代理判断。"""

import asyncio
import logging
import os
import re
import socket
import time
from ipaddress import ip_address, ip_network

from fastapi import Request

logger = logging.getLogger(__name__)

PROXY_VERIFIED_STATE = "auth_proxy_verified"


# 代理地址每十秒重新读取，避免容器重启后继续信任旧地址。
_TRUSTED_PROXY_HOST_TTL_SECONDS = 10.0
_HOSTNAME_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
# 缓存空结果，并让同一个主机名的并发请求共用一次解析。
_trusted_proxy_host_cache: dict[str, tuple[float, frozenset]] = {}
_trusted_proxy_host_inflight: dict[str, asyncio.Task[frozenset]] = {}


def _is_hostname(entry: str) -> bool:
    """识别末段非数字的 RFC 1123 主机名，拒绝不完整的 IP 写法。"""
    labels = entry.split(".")
    return len(entry) <= 253 and all(_HOSTNAME_LABEL.fullmatch(label) for label in labels) and not labels[-1].isdigit()


def _trusted_proxies() -> tuple[list, list[str]]:
    """读取部署侧的代理 IP、网段和主机名清单。"""
    raw = os.getenv("AUTH_TRUSTED_PROXIES", "").strip()
    if not raw:
        return [], []
    nets = []
    hostnames = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            nets.append(ip_network(entry, strict=False))
        except ValueError:
            if _is_hostname(entry):
                hostnames.append(entry)
            else:
                logger.warning("AUTH_TRUSTED_PROXIES: ignoring invalid entry %r", entry)
    return nets, hostnames


async def _resolve_trusted_proxy_host(hostname: str) -> frozenset:
    """在事件循环执行器中解析代理主机名，缓存成功或失败结果。"""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        addresses = frozenset(ip_address(info[4][0]) for info in infos)
    except (OSError, ValueError) as exc:
        logger.warning("AUTH_TRUSTED_PROXIES: could not resolve %r (%s); not trusting it for %.0fs", hostname, exc, _TRUSTED_PROXY_HOST_TTL_SECONDS)
        addresses = frozenset()
    _trusted_proxy_host_cache[hostname] = (time.monotonic() + _TRUSTED_PROXY_HOST_TTL_SECONDS, addresses)
    return addresses


async def _trusted_proxy_host_addresses(hostname: str) -> frozenset:
    """共享正在进行的解析。单个请求取消时保留其他请求等待的任务。"""
    cached = _trusted_proxy_host_cache.get(hostname)
    if cached is not None and time.monotonic() < cached[0]:
        return cached[1]
    task = _trusted_proxy_host_inflight.get(hostname)
    if task is None:
        task = asyncio.get_running_loop().create_task(_resolve_trusted_proxy_host(hostname))
        _trusted_proxy_host_inflight[hostname] = task

        def _release(done: asyncio.Task[frozenset]) -> None:
            if _trusted_proxy_host_inflight.get(hostname) is done:
                del _trusted_proxy_host_inflight[hostname]

        task.add_done_callback(_release)
    return await asyncio.shield(task)


async def _is_trusted_proxy(peer_ip) -> bool:
    nets, hostnames = _trusted_proxies()
    if any(peer_ip in net for net in nets):
        return True
    for hostname in hostnames:
        if peer_ip in await _trusted_proxy_host_addresses(hostname):
            return True
    return False


async def trusted_peer(request: Request) -> bool:
    """只按服务端看到的直接连接地址认定代理。"""
    if not request.client:
        return False
    try:
        peer = ip_address(request.client.host)
    except ValueError:
        return False
    return await _is_trusted_proxy(peer)


async def get_client_ip(request: Request) -> str:
    """可信代理覆盖 X-Real-IP。直连、代理头缺失或格式异常时使用对端地址。"""
    peer = request.client.host if request.client else None
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip and "%" not in real_ip:
        try:
            client = ip_address(real_ip)
        except ValueError:
            pass
        else:
            if await trusted_peer(request):
                return str(client)
    return peer or "unknown"
