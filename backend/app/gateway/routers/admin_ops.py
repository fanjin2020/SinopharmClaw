"""平台生产底座健康度、关账缓存运维、全库 Schema 漂移异步巡检、SSO 状态与飞书/企微运维告警 Webhook 接口。"""

import asyncio
import json
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.gateway.applications import closing_cache, ops_delivery, ops_jobs, structure_remap
from app.gateway.data_sources import database
from app.gateway.routers.applications import _private
from app.gateway.routers.database_sources import require_database_source_admin

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/system",
    tags=["平台运维健康"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
)

_alert_config_memory: dict | None = None


def _detect_db_backend() -> str:
    try:
        sf = database.require_session_factory()
        bind = getattr(sf, "kw", {}).get("bind")
        dialect = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect:
            return "postgres" if "postgres" in dialect else dialect
    except Exception:
        pass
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
    except Exception:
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


def _read_backup_status() -> dict:
    candidates = []
    if env_path := os.getenv("SC_BACKUP_STATUS_PATH"):
        candidates.append(Path(env_path))
    if directory := os.getenv("SC_BACKUP_DIR"):
        candidates.append(Path(directory) / "latest_backup.json")
    if home := os.getenv("SINOPHARM_HOME"):
        candidates.append(Path(home) / "backups" / "latest_backup.json")
    candidates.append(Path("/home/research/apps/deerflow-hr/backups/latest_backup.json"))
    candidates.append(Path.cwd() / ".sinopharm" / "backups" / "latest_backup.json")

    disk_target = Path("/home/research/apps/deerflow-hr") if Path("/home/research/apps/deerflow-hr").exists() else Path.cwd()
    disk_free_gb = None
    try:
        usage = shutil.disk_usage(disk_target)
        disk_free_gb = round(usage.free / (1024**3), 1)
    except Exception:
        pass

    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                stamp = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))
                max_age = max(1, int(os.getenv("SC_BACKUP_MAX_AGE_HOURS", "36")))
                age = (datetime.now(UTC) - stamp).total_seconds()
                status = "failed" if not data.get("ok") else "stale" if age > max_age * 3600 else "ok" if age >= -300 else "unknown"
                return {
                    "available": True,
                    "status": status,
                    "ok": status == "ok",
                    "last_backup_at": data.get("timestamp"),
                    "filename": data.get("filename"),
                    "size_bytes": data.get("size_bytes"),
                    "verified_tables": data.get("verified_tables"),
                    "retention_days": data.get("retention_days"),
                    "disk_free_gb": disk_free_gb,
                }
            except Exception:
                continue
    return {
        "available": False,
        "ok": False,
        "last_backup_at": None,
        "filename": None,
        "size_bytes": None,
        "verified_tables": None,
        "retention_days": None,
        "disk_free_gb": disk_free_gb,
    }


def _alert_config_file() -> Path:
    base = Path(os.getenv("SINOPHARM_HOME") or (Path.cwd() / ".sinopharm"))
    return base / "ops_alert_webhook.json"


def _mask_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname
    return f"{parsed.scheme}://{host}/***" if host else "***"


async def _legacy_alert_config() -> dict:
    global _alert_config_memory
    client = closing_cache._get_redis()
    if client is not None:
        try:
            raw = await client.get("sc:ops:alert_webhook")
            if raw:
                text = raw.decode() if isinstance(raw, bytes) else str(raw)
                _alert_config_memory = json.loads(text)
                return dict(_alert_config_memory)
        except Exception:
            pass
    if _alert_config_memory is not None:
        return dict(_alert_config_memory)
    cfg_path = _alert_config_file()
    if cfg_path.is_file():
        try:
            _alert_config_memory = json.loads(cfg_path.read_text(encoding="utf-8"))
            return dict(_alert_config_memory)
        except Exception:
            pass
    return {"enabled": False, "channel": "feishu", "url": "", "last_sent_at": None, "last_status": None}


async def _load_alert_config() -> dict:
    try:
        stored = await ops_delivery.load()
        return stored if stored is not None else await _legacy_alert_config()
    except Exception as exc:
        raise HTTPException(503, "告警配置暂不可用") from exc


async def _save_alert_config(cfg: dict) -> dict:
    try:
        return await ops_delivery.save(cfg)
    except Exception as exc:
        raise HTTPException(503, "告警配置未保存，请刷新后重试并核对主库与凭据配置") from exc


async def _record_receipt(cfg):
    try:
        await ops_delivery.receipt(cfg)
    except Exception as exc:
        logger.warning("告警回执未保存: %s", type(exc).__name__)


def _public_alert_summary(cfg: dict) -> dict:
    return {
        "enabled": bool(cfg.get("enabled")),
        "channel": cfg.get("channel") or "feishu",
        "configured": bool(cfg.get("url")),
        "masked_url": _mask_url(cfg.get("url") or ""),
        "last_sent_at": cfg.get("last_sent_at"),
        "last_attempt_at": cfg.get("last_attempt_at"),
        "last_status": cfg.get("last_status"),
    }


def _build_webhook_payload(channel: str, title: str, content: str) -> dict:
    if channel == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{content}"}}
    if channel == "feishu":
        return {"msg_type": "text", "content": {"text": f"【{title}】\n{content}"}}
    return {"title": title, "content": content, "timestamp": datetime.now(UTC).isoformat()}


def _webhook_accepted(channel: str, response: httpx.Response) -> bool:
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
    cfg = await _load_alert_config()
    url = (cfg.get("url") or "").strip()
    if not url or (not force and not cfg.get("enabled")):
        return {"sent": False, "reason": "webhook_disabled_or_unconfigured"}
    if not cfg.get("revision"):
        cfg = await _save_alert_config(cfg)
    channel = cfg.get("channel") or "feishu"
    payload = _build_webhook_payload(channel, title, content)
    now = datetime.now(UTC).isoformat()
    try:
        async with httpx.AsyncClient(timeout=8.0) as http:
            resp = await http.post(url, json=payload)
        ok = _webhook_accepted(channel, resp)
        cfg["last_attempt_at"] = now
        if ok:
            cfg["last_sent_at"] = now
        cfg["last_status"] = f"已接收 HTTP {resp.status_code}" if ok else f"平台未确认接收 HTTP {resp.status_code}"
        await _record_receipt(cfg)
        return {"sent": ok, "status_code": resp.status_code}
    except Exception as exc:
        cfg["last_attempt_at"] = now
        cfg["last_status"] = f"发送异常: {type(exc).__name__}"
        await _record_receipt(cfg)
        return {"sent": False, "error": "告警请求未能完成"}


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
    """配置飞书 / 企微 / 通用运维告警 Webhook（仅允许 https 或本机测试地址）。"""
    current = await _load_alert_config()
    new_url = body.url.strip() or current.get("url", "")
    if new_url:
        parsed = urlparse(new_url)
        allowed_scheme = parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"})
        if not allowed_scheme or not parsed.netloc:
            raise HTTPException(status_code=400, detail="告警 Webhook 仅支持有效的 https:// 地址")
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
