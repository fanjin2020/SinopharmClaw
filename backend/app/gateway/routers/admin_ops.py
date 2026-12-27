"""平台生产底座健康度、关账缓存运维、全库 Schema 漂移异步巡检、SSO 状态与运维告警接口。"""

import asyncio
import logging
import os
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.gateway.applications import (
    closing_cache,
    ops_backup,
    ops_delivery,
    ops_jobs,
    ops_webhook,
    structure_remap,
)
from app.gateway.data_sources import database
from app.gateway.request_telemetry import resolve_gateway_role
from app.gateway.routers.applications import _private
from app.gateway.routers.database_sources import require_database_source_admin

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/system",
    tags=["平台运维健康"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
)

# 兼容既有测试与外部引用的符号转发
_alert_config_memory: dict | None = None
_read_backup_status = ops_backup.read_backup_status
_mask_url = ops_webhook.mask_url
_build_webhook_payload = ops_webhook.build_webhook_payload
_webhook_accepted = ops_webhook.webhook_accepted
_public_alert_summary = ops_webhook.public_alert_summary
_save_alert_config = ops_webhook.save_alert_config
_record_receipt = ops_webhook.record_receipt
send_ops_alert = ops_webhook.send_ops_alert


def _detect_db_backend() -> str:
    try:
        sf = database.require_session_factory()
        bind = getattr(sf, "kw", {}).get("bind")
        dialect = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect:
            return "postgres" if "postgres" in dialect else dialect
    except Exception as exc:
        logger.debug("Database dialect detection failed: %s", type(exc).__name__)
    return "unknown"


async def _check_database_health() -> dict:
    backend = _detect_db_backend()
    try:
        async with asyncio.timeout(2):
            async with database.require_session_factory()() as db:
                await db.execute(sa.text("SELECT 1"))
    except Exception as exc:
        logger.warning("Database health probe failed: %s", type(exc).__name__)
        return {"backend": backend, "healthy": False}
    return {"backend": backend, "healthy": True}


async def _check_redis_health() -> dict:
    url = (os.getenv("SC_CLOSING_CACHE_REDIS_URL") or os.getenv("SC_REDIS_URL") or "").strip()
    if not url:
        return {"configured": False, "healthy": False}
    client = closing_cache._get_redis()
    if client is None:
        return {"configured": True, "healthy": False}
    try:
        return {"configured": True, "healthy": bool(await client.ping())}
    except Exception as exc:
        logger.warning("Redis health probe failed: %s", type(exc).__name__)
        return {"configured": True, "healthy": False}


def _detect_sso_status() -> dict:
    providers: list[str] = []
    if os.getenv("OIDC_ISSUER_URL") and os.getenv("OIDC_CLIENT_ID"):
        providers.append(os.getenv("OIDC_PROVIDER_NAME") or "OIDC")
    if os.getenv("AUTH_OAUTH_GITHUB_CLIENT_ID") or os.getenv("OAUTH_GITHUB_CLIENT_ID"):
        providers.append("GitHub OAuth")
    if os.getenv("FEISHU_APP_ID") or os.getenv("LARK_APP_ID"):
        providers.append("飞书")
    if os.getenv("WECOM_CORP_ID"):
        providers.append("企业微信")
    return {
        "oidc_configured": bool(os.getenv("OIDC_ISSUER_URL") and os.getenv("OIDC_CLIENT_ID")),
        "providers": providers,
        "local_login_enabled": os.getenv("AUTH_LOCAL_DISABLED") != "1",
    }


async def _load_alert_config() -> dict:
    # 同步内存缓存覆盖（兼容既有测试 monkeypatch）
    ops_webhook._alert_config_memory = _alert_config_memory
    cfg = await ops_webhook.load_alert_config()
    return cfg


class AlertWebhookUpdate(BaseModel):
    enabled: bool = False
    channel: Literal["feishu", "wecom", "generic"] = "feishu"
    url: str = Field(default="", max_length=1000)


@router.get("/ops-health")
async def ops_health():
    """汇总主数据库、Redis、关账缓存命中率、自动备份、SSO 状态、告警 Webhook、异步任务与 Schema 漂移告警。"""
    db_health = await _check_database_health()
    jobs_status = "unavailable"
    recent_jobs = []
    if db_health["healthy"]:
        try:
            async with asyncio.timeout(2):
                recent_jobs = await ops_jobs.recent()
            jobs_status = "available"
        except Exception as exc:
            logger.warning("Operations job status unavailable: %s", type(exc).__name__)
    alert = {**_public_alert_summary({}), "available": False}
    if db_health["healthy"]:
        try:
            async with asyncio.timeout(2):
                alert = {**_public_alert_summary(await _load_alert_config()), "available": True}
        except (TimeoutError, HTTPException):
            logger.warning("Alert settings unavailable")
    return {
        "gateway_role": resolve_gateway_role(),
        "database": db_health,
        "redis": await _check_redis_health(),
        "sso": _detect_sso_status(),
        "closing_cache": closing_cache.stats(),
        "backup": await asyncio.to_thread(_read_backup_status),
        "alert_webhook": alert,
        "async_jobs": recent_jobs,
        "async_jobs_status": jobs_status,
        "drift_alerts": await structure_remap.list_drift_alerts(),
    }


@router.put("/alert-webhook")
async def update_alert_webhook(body: AlertWebhookUpdate):
    """配置飞书 / 企微 / 通用运维告警 Webhook（严格 SSRF 校验）。"""
    current = await _load_alert_config()
    new_url = body.url.strip() or current.get("url", "")
    if new_url:
        await asyncio.to_thread(ops_webhook.validate_webhook_url, new_url)
    updated = {
        **current,
        "enabled": body.enabled,
        "channel": body.channel,
        "url": new_url,
    }
    return _public_alert_summary(await _save_alert_config(updated))


@router.post("/alert-webhook/test")
async def test_alert_webhook():
    """立即向已配置的运维告警群发送一条测试通知。"""
    result = await send_ops_alert(
        "国药云智运维告警测试",
        "如果您在群内看到此消息，说明飞书/企微运维告警通道已配置成功。后续检测到外库 Schema 漂移或底座异常时将自动推送提醒。",
        force=True,
    )
    if not result.get("sent"):
        raise HTTPException(status_code=400, detail=result.get("error") or result.get("reason") or "告警发送失败")
    return result


async def notify_drift(res: dict) -> dict:
    if review := res.get("review"):
        remaining = review["remaining_seconds"]
        availability = "尚未发布" if remaining is None else "核验已过期" if not remaining else f"剩余约 {remaining // 3600} 小时"
        content = f"核验编号 {review['reference']}，连续失败 {review['failures']} 次（{review['category']}），{availability}。请在应用的数据连接中按核验编号检查并重试。"
        return await send_ops_alert("来源核验异常", content)
    lines = [f"巡检任务：{res['job_id']}"]
    for item in res["items"]:
        lines.append(f"- {item['source_name']}：缺表 {item['missing_tables']} / 缺列 {item['missing_columns']}，影响 {item['impacted_metrics']} 个指标、{item['impacted_skills']} 个技能")
    return await send_ops_alert(f"外库 Schema 漂移告警（{res['drifted']} 个数据源）", "\n".join(lines))


@router.post("/drift-scan", status_code=202)
async def drift_scan(async_mode: bool = Query(default=True, deprecated=True)):
    """提交或复用持久化巡检。旧参数已废弃，两种值均返回 202 和任务对象。"""
    job, created = await ops_jobs.submit()
    return {"queued": created, "job": job}


@router.get("/drift-scan/{job_id}")
async def drift_scan_status(job_id: str):
    rows = await ops_jobs.recent(job_id) if len(job_id) == 32 else []
    if not rows:
        raise HTTPException(status_code=404, detail="未找到巡检任务")
    return rows[0]


@router.post("/drift-scan/{job_id}/retry-alert", status_code=202)
async def retry_drift_alert(job_id: str):
    cfg = await _load_alert_config()
    if not cfg.get("enabled") or not cfg.get("url"):
        raise HTTPException(409, "请先配置并启用告警通道")
    if len(job_id) != 32 or not await ops_delivery.retry_failed(job_id):
        raise HTTPException(409, "仅可重发已失败且尚未重新排队的告警")
    return {"job_id": job_id, "queued": True}


@router.post("/closing-cache/clear")
async def clear_closing_cache():
    """手动清空已关账汇总缓存（本地进程 + Redis 分布式键）。"""
    result = await closing_cache.invalidate_all(detailed=True)
    return {**result, "stats": closing_cache.stats()}
