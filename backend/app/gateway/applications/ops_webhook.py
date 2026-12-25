"""运维告警 Webhook 校验（SSRF 防护）、载荷格式化与可靠投递服务。"""

import asyncio
import ipaddress
import json
import logging
import os
import socket
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from app.gateway.applications import closing_cache, ops_delivery

logger = logging.getLogger(__name__)

_alert_config_memory: dict | None = None


def _allow_local_http() -> bool:
    return os.getenv("SC_OPS_WEBHOOK_ALLOW_HTTP_LOCALHOST") == "1"


def _is_disallowed_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_webhook_url(url: str) -> None:
    """严格校验告警 Webhook URL，防范内网探测与 SSRF（默认禁止 http 与内网/环回 IP）。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip()
    if not host or not parsed.netloc:
        raise HTTPException(status_code=400, detail="告警 Webhook 仅支持有效的 https:// 地址")

    is_local_test = parsed.scheme == "http" and host in {"127.0.0.1", "localhost"} and _allow_local_http()
    if parsed.scheme != "https" and not is_local_test:
        raise HTTPException(status_code=400, detail="告警 Webhook 仅支持有效的 https:// 地址")

    if is_local_test:
        return

    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="告警 Webhook 地址不允许包含内嵌凭据")

    # 字面量 IP 直接校验
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _is_disallowed_ip(host):
            raise HTTPException(status_code=400, detail="告警 Webhook 不允许指向内网或环回地址")
        return

    # 域名解析校验：仅在解析结果全部为非内网地址时放行；若本机无法解析域名（离线单测环境）则跳过 DNS 阻断
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return
    for info in infos:
        resolved_ip = info[4][0]
        if _is_disallowed_ip(resolved_ip):
            raise HTTPException(status_code=400, detail="告警 Webhook 域名解析指向内网或环回地址，已拦截")


def alert_config_file() -> Path:
    base = Path(os.getenv("SINOPHARM_HOME") or (Path.cwd() / ".sinopharm"))
    return base / "ops_alert_webhook.json"


def mask_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname
    return f"{parsed.scheme}://{host}/***" if host else "***"


async def legacy_alert_config() -> dict:
    global _alert_config_memory
    client = closing_cache._get_redis()
    if client is not None:
        try:
            raw = await client.get("sc:ops:alert_webhook")
            if raw:
                text = raw.decode() if isinstance(raw, bytes) else str(raw)
                _alert_config_memory = json.loads(text)
                return dict(_alert_config_memory)
        except Exception as exc:
            logger.debug("Legacy Redis alert webhook read failed: %s", type(exc).__name__)
    if _alert_config_memory is not None:
        return dict(_alert_config_memory)
    cfg_path = alert_config_file()
    if cfg_path.is_file():
        try:
            _alert_config_memory = json.loads(cfg_path.read_text(encoding="utf-8"))
            return dict(_alert_config_memory)
        except Exception as exc:
            logger.debug("Legacy file alert webhook read failed: %s", type(exc).__name__)
    return {"enabled": False, "channel": "feishu", "url": "", "last_sent_at": None, "last_status": None}


async def load_alert_config(*, fallback=legacy_alert_config) -> dict:
    try:
        stored = await ops_delivery.load()
        return stored if stored is not None else await fallback()
    except Exception as exc:
        raise HTTPException(503, "告警配置暂不可用") from exc


async def save_alert_config(cfg: dict) -> dict:
    try:
        return await ops_delivery.save(cfg)
    except Exception as exc:
        raise HTTPException(503, "告警配置未保存，请刷新后重试并核对主库与凭据配置") from exc


async def record_receipt(cfg: dict) -> None:
    try:
        await ops_delivery.receipt(cfg)
    except Exception as exc:
        logger.warning("告警回执未保存: %s", type(exc).__name__)


def public_alert_summary(cfg: dict) -> dict:
    return {
        "enabled": bool(cfg.get("enabled")),
        "channel": cfg.get("channel") or "feishu",
        "configured": bool(cfg.get("url")),
        "masked_url": mask_url(cfg.get("url") or ""),
        "last_sent_at": cfg.get("last_sent_at"),
        "last_attempt_at": cfg.get("last_attempt_at"),
        "last_status": cfg.get("last_status"),
    }


def build_webhook_payload(channel: str, title: str, content: str) -> dict:
    if channel == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{content}"}}
    if channel == "feishu":
        return {"msg_type": "text", "content": {"text": f"【{title}】\n{content}"}}
    return {"title": title, "content": content, "timestamp": datetime.now(UTC).isoformat()}


def webhook_accepted(channel: str, response: httpx.Response) -> bool:
    if not response.is_success:
        return False
    if channel == "generic":
        return True
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    code = body.get("errcode") if channel == "wecom" else body.get("code", body.get("StatusCode"))
    return type(code) is int and code == 0


async def send_ops_alert(title: str, content: str, *, force: bool = False) -> dict:
    cfg = await load_alert_config()
    url = (cfg.get("url") or "").strip()
    if not url or (not force and not cfg.get("enabled")):
        return {"sent": False, "reason": "webhook_disabled_or_unconfigured"}
    try:
        await asyncio.to_thread(validate_webhook_url, url)
    except HTTPException:
        return {"sent": False, "error": "告警目标地址未通过安全校验"}
    if not cfg.get("revision"):
        cfg = await save_alert_config(cfg)
    channel = cfg.get("channel") or "feishu"
    payload = build_webhook_payload(channel, title, content)
    now = datetime.now(UTC).isoformat()
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as http:
            resp = await http.post(url, json=payload)
        ok = webhook_accepted(channel, resp)
        cfg["last_attempt_at"] = now
        if ok:
            cfg["last_sent_at"] = now
        cfg["last_status"] = f"已接收 HTTP {resp.status_code}" if ok else f"平台未确认接收 HTTP {resp.status_code}"
        await record_receipt(cfg)
        return {"sent": ok, "status_code": resp.status_code}
    except Exception as exc:
        cfg["last_attempt_at"] = now
        cfg["last_status"] = f"发送异常: {type(exc).__name__}"
        await record_receipt(cfg)
        return {"sent": False, "error": "告警请求未能完成"}
