"""平台生产底座健康度、关账缓存运维、全库 Schema 漂移异步巡检、SSO 状态与飞书/企微运维告警 Webhook 接口。"""

import asyncio
import json
import logging
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.gateway.applications import closing_cache, structure_remap
from app.gateway.data_sources import database
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/system",
    tags=["平台运维健康"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
)

_async_jobs: list[dict] = []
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


def _check_redis_health() -> dict:
    url = (os.getenv("SC_CLOSING_CACHE_REDIS_URL") or os.getenv("SC_REDIS_URL") or "").strip()
    if not url:
        return {"configured": False, "healthy": False}
    client = closing_cache._get_redis()
    if client is None:
        return {"configured": True, "healthy": False}
    try:
        return {"configured": True, "healthy": bool(client.ping())}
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
    if backup_dir := os.getenv("SC_BACKUP_DIR"):
        candidates.append(Path(backup_dir) / "latest_backup.json")
    if home := os.getenv("SINOPHARM_HOME"):
        candidates.append(Path(home) / "backups" / "latest_backup.json")
    backup_dir = Path("/home/research/apps/sinopharm-hr/backups")
    if not backup_dir.is_dir():
        backup_dir = Path("/home/research/apps/deerflow-hr/backups")
    candidates.append(backup_dir / "latest_backup.json")
    candidates.append(Path.cwd() / ".sinopharm" / "backups" / "latest_backup.json")

    disk_target = next((p for p in (Path("/home/research/apps/sinopharm-hr"), Path("/home/research/apps/deerflow-hr")) if p.is_dir()), Path.cwd())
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
                return {
                    "available": True,
                    "ok": bool(data.get("ok")),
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
    host = parsed.netloc
    tail = url[-6:] if len(url) > 12 else ""
    return f"{parsed.scheme}://{host}/***{tail}" if host else "***"


def _load_alert_config() -> dict:
    global _alert_config_memory
    client = closing_cache._get_redis()
    if client is not None:
        try:
            raw = client.get("sc:ops:alert_webhook")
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


def _save_alert_config(cfg: dict) -> None:
    global _alert_config_memory
    _alert_config_memory = dict(cfg)
    raw = json.dumps(cfg, ensure_ascii=False)
    client = closing_cache._get_redis()
    if client is not None:
        try:
            client.set("sc:ops:alert_webhook", raw)
        except Exception:
            pass
    try:
        cfg_path = _alert_config_file()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(raw, encoding="utf-8")
        os.chmod(cfg_path, 0o600)
    except Exception:
        pass


def _public_alert_summary(cfg: dict) -> dict:
    return {
        "enabled": bool(cfg.get("enabled")),
        "channel": cfg.get("channel") or "feishu",
        "configured": bool(cfg.get("url")),
        "masked_url": _mask_url(cfg.get("url") or ""),
        "last_sent_at": cfg.get("last_sent_at"),
        "last_status": cfg.get("last_status"),
    }


def _build_webhook_payload(channel: str, title: str, content: str) -> dict:
    if channel == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{content}"}}
    if channel == "feishu":
        return {"msg_type": "text", "content": {"text": f"【{title}】\n{content}"}}
    return {"title": title, "content": content, "timestamp": datetime.now(UTC).isoformat()}


async def send_ops_alert(title: str, content: str, *, force: bool = False) -> dict:
    cfg = _load_alert_config()
    url = (cfg.get("url") or "").strip()
    if not url or (not force and not cfg.get("enabled")):
        return {"sent": False, "reason": "webhook_disabled_or_unconfigured"}
    channel = cfg.get("channel") or "feishu"
    payload = _build_webhook_payload(channel, title, content)
    now = datetime.now(UTC).isoformat()
    try:
        async with httpx.AsyncClient(timeout=8.0) as http:
            resp = await http.post(url, json=payload)
        ok = 200 <= resp.status_code < 300
        cfg["last_sent_at"] = now
        cfg["last_status"] = f"HTTP {resp.status_code}" if ok else f"失败 HTTP {resp.status_code}"
        _save_alert_config(cfg)
        return {"sent": ok, "status_code": resp.status_code}
    except Exception as exc:
        cfg["last_sent_at"] = now
        cfg["last_status"] = f"发送异常: {str(exc)[:80]}"
        _save_alert_config(cfg)
        return {"sent": False, "error": str(exc)[:200]}


class AlertWebhookUpdate(BaseModel):
    enabled: bool = False
    channel: Literal["feishu", "wecom", "generic"] = "feishu"
    url: str = Field(default="", max_length=1000)


@router.get("/ops-health")
async def ops_health():
    """汇总主数据库、Redis、关账缓存命中率、自动备份、SSO 状态、告警 Webhook、异步任务与 Schema 漂移告警。"""
    return {
        "database": {"backend": _detect_db_backend(), "healthy": True},
        "redis": _check_redis_health(),
        "sso": _detect_sso_status(),
        "closing_cache": closing_cache.stats(),
        "backup": _read_backup_status(),
        "alert_webhook": _public_alert_summary(_load_alert_config()),
        "async_jobs": _async_jobs[:10],
        "drift_alerts": structure_remap.list_drift_alerts(),
    }


@router.put("/alert-webhook")
async def update_alert_webhook(body: AlertWebhookUpdate):
    """配置飞书 / 企微 / 通用运维告警 Webhook（仅允许 https 或本机测试地址）。"""
    current = _load_alert_config()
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
    _save_alert_config(updated)
    return _public_alert_summary(updated)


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


async def _run_drift_scan_with_alert(job: dict | None = None) -> dict:
    try:
        res = await structure_remap.scan_all_sources_drift()
        if res.get("drifted", 0) > 0:
            drifted_items = [i for i in res.get("items", []) if i.get("status") == "drifted"]
            lines = [
                f"- {i.get('source_name')}：缺表 {len(i.get('missing_tables') or [])} / 缺列 {len(i.get('missing_columns') or [])}，影响 {len(i.get('impacted_metrics') or [])} 个指标、{len(i.get('impacted_skills') or [])} 个技能"
                for i in drifted_items[:10]
            ]
            await send_ops_alert(
                f"外库 Schema 漂移告警（{res['drifted']} 个数据源）",
                "\n".join(lines),
            )
        if job is not None:
            job["status"] = "completed"
            job["finished_at"] = datetime.now(UTC).isoformat()
            job["summary"] = f"共检 {res['scanned']} 个外库 · 正常 {res['clean']} · 漂移 {res['drifted']} · 异常 {res['errors']}"
        return res
    except Exception as exc:
        if job is not None:
            job["status"] = "failed"
            job["finished_at"] = datetime.now(UTC).isoformat()
            job["summary"] = str(exc)[:160]
        raise


@router.post("/drift-scan")
async def drift_scan(async_mode: bool = Query(default=False)):
    """全量只读巡检所有已发布外部数据库来源的结构漂移与影响面；支持后台异步执行并在漂移时自动推送告警。"""
    if async_mode:
        job = {
            "job_id": uuid.uuid4().hex[:12],
            "kind": "full_drift_scan",
            "status": "running",
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "summary": "正在后台巡检外库结构…",
        }
        _async_jobs.insert(0, job)
        del _async_jobs[20:]
        asyncio.create_task(_run_drift_scan_with_alert(job))
        return {"queued": True, "job": job}
    return await _run(_run_drift_scan_with_alert())


@router.post("/closing-cache/clear")
async def clear_closing_cache():
    """手动清空已关账汇总缓存（本地进程 + Redis 分布式键）。"""
    cleared = closing_cache.invalidate_all()
    return {"cleared": cleared, "stats": closing_cache.stats()}
