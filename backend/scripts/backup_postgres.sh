#!/usr/bin/env bash
# 国药云智 PostgreSQL 自动定时备份与完整性校验脚本
# 用法:
#   SC_PG_CONTAINER=sinopharm-postgres SC_PG_USER=sinopharm SC_PG_DB=sinopharm \
#     SC_BACKUP_DIR=/home/research/apps/sinopharm-hr/backups bash backup_postgres.sh
# 或通过 PGHOST/PGPORT/PGUSER/PGDATABASE/PGPASSWORD 直连 pg_dump。
set -euo pipefail

DEFAULT_BACKUP_DIR=/home/research/apps/sinopharm-hr/backups
if [[ ! -d "$DEFAULT_BACKUP_DIR" && -d /home/research/apps/deerflow-hr/backups ]]; then
    DEFAULT_BACKUP_DIR=/home/research/apps/deerflow-hr/backups
fi
BACKUP_DIR="${SC_BACKUP_DIR:-$DEFAULT_BACKUP_DIR}"
RETENTION_DAYS="${SC_BACKUP_RETENTION_DAYS:-7}"
CONTAINER="${SC_PG_CONTAINER:-}"
PG_USER="${SC_PG_USER:-${PGUSER:-sinopharm}}"
PG_DB="${SC_PG_DB:-${PGDATABASE:-sinopharm}}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

STAMP=$(date -u +"%Y%m%d_%H%M%S")
ISO_NOW=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
FILENAME="sinopharm_${STAMP}.dump"
TARGET="$BACKUP_DIR/$FILENAME"
TMP_TARGET="${TARGET}.tmp"

STATUS_TMP=$(mktemp "$BACKUP_DIR/.backup-status.XXXXXX")

cleanup() {
  rc=$?
  trap - EXIT
  rm -f "$TMP_TARGET"
  if [ "$rc" -ne 0 ]; then
    if printf '{"ok":false,"timestamp":"%s","error":"backup_or_verification_failed"}\n' "$ISO_NOW" > "$STATUS_TMP"; then
      chmod 644 "$STATUS_TMP"
      mv -f "$STATUS_TMP" "$BACKUP_DIR/latest_backup.json"
    fi
  fi
  rm -f "$STATUS_TMP"
  exit "$rc"
}
trap cleanup EXIT

if [ -n "$CONTAINER" ]; then
  docker exec "$CONTAINER" pg_dump -U "$PG_USER" -d "$PG_DB" -Fc --compress=6 > "$TMP_TARGET"
  TABLE_LIST=$(docker exec -i "$CONTAINER" pg_restore --list < "$TMP_TARGET")
else
  pg_dump -U "$PG_USER" -d "$PG_DB" -Fc --compress=6 -f "$TMP_TARGET"
  TABLE_LIST=$(pg_restore --list "$TMP_TARGET")
fi
VERIFIED_LINES=$(awk '/TABLE DATA/ {count++} END {print count+0}' <<< "$TABLE_LIST")

SIZE_BYTES=$(stat -c%s "$TMP_TARGET" 2>/dev/null || wc -c < "$TMP_TARGET")
if [ "$SIZE_BYTES" -lt 1024 ] || [ "$VERIFIED_LINES" -lt 1 ]; then
  echo "ERROR: backup verification failed (size=$SIZE_BYTES, tables=$VERIFIED_LINES)" >&2
  exit 1
fi

mv "$TMP_TARGET" "$TARGET"
chmod 600 "$TARGET"

# 滚动清理超出保留天数的历史备份
find "$BACKUP_DIR" -maxdepth 1 -name "sinopharm_*.dump" -type f -mtime +"$RETENTION_DAYS" -delete || true

# 写入无敏感信息的最新备份元数据供管理后台健康卡片读取
cat > "$STATUS_TMP" <<EOF
{
  "ok": true,
  "timestamp": "$ISO_NOW",
  "filename": "$FILENAME",
  "size_bytes": $SIZE_BYTES,
  "verified_tables": $VERIFIED_LINES,
  "retention_days": $RETENTION_DAYS
}
EOF
chmod 644 "$STATUS_TMP"
mv -f "$STATUS_TMP" "$BACKUP_DIR/latest_backup.json"

echo "BACKUP_OK file=$FILENAME size_bytes=$SIZE_BYTES verified_tables=$VERIFIED_LINES"
