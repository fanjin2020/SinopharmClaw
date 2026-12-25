"""备份元数据与磁盘余量状态探测（仅依赖环境变量与运行时主目录，不含硬编码宿主路径）。"""

import json
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def _backup_candidates() -> tuple[list[Path], Path]:
    candidates: list[Path] = []
    if env_path := os.getenv("SC_BACKUP_STATUS_PATH"):
        candidates.append(Path(env_path))
    if directory := os.getenv("SC_BACKUP_DIR"):
        candidates.append(Path(directory) / "latest_backup.json")
    if home := os.getenv("SINOPHARM_HOME"):
        candidates.append(Path(home) / "backups" / "latest_backup.json")
    candidates.append(Path.cwd() / ".sinopharm" / "backups" / "latest_backup.json")

    disk_target = next(
        (Path(p) for p in (os.getenv("SC_BACKUP_DIR"), os.getenv("SINOPHARM_HOME")) if p and Path(p).exists()),
        Path.cwd(),
    )
    return candidates, disk_target


def read_backup_status() -> dict:
    """读取最近一次自动备份元数据并判定健康度（ok / failed / stale / unknown）。"""
    candidates, disk_target = _backup_candidates()
    disk_free_gb = None
    try:
        usage = shutil.disk_usage(disk_target)
        disk_free_gb = round(usage.free / (1024**3), 1)
    except OSError as exc:
        logger.debug("Disk usage probe failed: %s", type(exc).__name__)

    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            raw_stamp = data.get("timestamp")
            if not data.get("ok"):
                status = "failed"
            elif isinstance(raw_stamp, str) and raw_stamp.strip():
                stamp = datetime.fromisoformat(raw_stamp.replace("Z", "+00:00"))
                max_age = max(1, int(os.getenv("SC_BACKUP_MAX_AGE_HOURS", "36")))
                age = (datetime.now(UTC) - stamp).total_seconds()
                status = "stale" if age > max_age * 3600 else "ok" if age >= -300 else "unknown"
            else:
                status = "unknown"
            return {
                "available": True,
                "status": status,
                "ok": status == "ok",
                "last_backup_at": raw_stamp,
                "filename": data.get("filename"),
                "size_bytes": data.get("size_bytes"),
                "verified_tables": data.get("verified_tables"),
                "retention_days": data.get("retention_days"),
                "disk_free_gb": disk_free_gb,
            }
        except Exception as exc:
            logger.debug("Backup metadata read failed (%s): %s", path.name, type(exc).__name__)
            continue

    return {
        "available": False,
        "status": "unknown",
        "ok": False,
        "last_backup_at": None,
        "filename": None,
        "size_bytes": None,
        "verified_tables": None,
        "retention_days": None,
        "disk_free_gb": disk_free_gb,
    }
