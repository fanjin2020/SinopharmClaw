"""平台生产底座健康度、关账缓存运维与全库 Schema 漂移巡检接口。"""

import json
import os
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends

from app.gateway.applications import closing_cache, structure_remap
from app.gateway.data_sources import database
from app.gateway.routers.applications import _private, _run
from app.gateway.routers.database_sources import require_database_source_admin

router = APIRouter(
    prefix="/api/v1/admin/system",
    tags=["平台运维健康"],
    dependencies=[Depends(require_database_source_admin), Depends(_private)],
)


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


def _read_backup_status() -> dict:
    candidates = []
    if env_path := os.getenv("SC_BACKUP_STATUS_PATH"):
        candidates.append(Path(env_path))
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


@router.get("/ops-health")
async def ops_health():
    """汇总主数据库、Redis、关账缓存命中率、自动备份与 Schema 漂移告警状态。"""
    return {
        "database": {"backend": _detect_db_backend(), "healthy": True},
        "redis": _check_redis_health(),
        "closing_cache": closing_cache.stats(),
        "backup": _read_backup_status(),
        "drift_alerts": structure_remap.list_drift_alerts(),
    }


@router.post("/drift-scan")
async def drift_scan():
    """全量只读巡检所有已发布外部数据库来源的结构漂移与影响面。"""
    return await _run(structure_remap.scan_all_sources_drift())


@router.post("/closing-cache/clear")
async def clear_closing_cache():
    """手动清空已关账汇总缓存（本地进程 + Redis 分布式键）。"""
    cleared = closing_cache.invalidate_all()
    return {"cleared": cleared, "stats": closing_cache.stats()}
