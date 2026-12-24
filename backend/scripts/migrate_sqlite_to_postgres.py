#!/usr/bin/env python3
"""将单机 SQLite 主库（sinopharm.db / deerflow.db）安全迁移至 PostgreSQL，并逐表核对行数。

用法示例:
    cd backend
    uv run python scripts/migrate_sqlite_to_postgres.py \
        --sqlite .deer-flow/data/sinopharm.db \
        --postgres postgresql://sinopharm:password@127.0.0.1:5432/sinopharm
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa


def normalize_sync_pg_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    return url


def run_alembic_upgrade(pg_url: str) -> None:
    backend_dir = Path(__file__).resolve().parent.parent
    alembic_ini = backend_dir / "packages/harness/sinopharm/persistence/migrations/alembic.ini"
    env = os.environ.copy()
    env["DEER_FLOW_DATABASE_BACKEND"] = "postgres"
    env["DEER_FLOW_DATABASE_POSTGRES_URL"] = pg_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(alembic_ini), "upgrade", "head"],
        cwd=str(backend_dir),
        env=env,
        check=True,
    )


def migrate(sqlite_path: Path, pg_url: str, *, batch_size: int = 1000, truncate_target: bool = False) -> None:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite 数据库文件不存在: {sqlite_path}")

    print(f"[1/4] 正在对目标 PostgreSQL 执行 Alembic upgrade head ...")
    run_alembic_upgrade(pg_url)

    src_engine = sa.create_engine(f"sqlite:///{sqlite_path.resolve()}")
    dst_engine = sa.create_engine(normalize_sync_pg_url(pg_url))

    src_meta = sa.MetaData()
    src_meta.reflect(bind=src_engine)
    dst_meta = sa.MetaData()
    dst_meta.reflect(bind=dst_engine)

    common_tables = [t for t in dst_meta.sorted_tables if t.name in src_meta.tables and t.name != "alembic_version"]
    print(f"[2/4] 发现 {len(common_tables)} 张业务/系统表待迁移。")

    with src_engine.connect() as src_conn, dst_engine.begin() as dst_conn:
        if truncate_target:
            for tbl in reversed(common_tables):
                dst_conn.execute(tbl.delete())

        for tbl in common_tables:
            src_tbl = src_meta.tables[tbl.name]
            shared_cols = [c.name for c in tbl.columns if c.name in src_tbl.c]
            if not shared_cols:
                continue
            select_stmt = sa.select(*(src_tbl.c[c] for c in shared_cols))
            result = src_conn.execute(select_stmt)
            copied = 0
            while True:
                chunk = result.fetchmany(batch_size)
                if not chunk:
                    break
                rows = [dict(zip(shared_cols, row)) for row in chunk]
                dst_conn.execute(tbl.insert(), rows)
                copied += len(rows)
            print(f"  - {tbl.name}: 已写入 {copied} 行")

    print("[3/4] 正在逐表校验源库与目标库行数 ...")
    mismatches = []
    with src_engine.connect() as src_conn, dst_engine.connect() as dst_conn:
        for tbl in common_tables:
            src_count = src_conn.execute(sa.select(sa.func.count()).select_from(src_meta.tables[tbl.name])).scalar_one()
            dst_count = dst_conn.execute(sa.select(sa.func.count()).select_from(tbl)).scalar_one()
            if src_count != dst_count:
                mismatches.append((tbl.name, src_count, dst_count))

    if mismatches:
        print("[ERROR] 以下表行数不一致：", file=sys.stderr)
        for name, sc, dc in mismatches:
            print(f"  - {name}: sqlite={sc}, postgres={dc}", file=sys.stderr)
        sys.exit(1)

    print(f"[4/4] 迁移校验全部通过！共 {len(common_tables)} 张表行数 100% 一致。")


def main() -> None:
    parser = argparse.ArgumentParser(description="将 SinopharmClaw SQLite 主库迁移至 PostgreSQL")
    parser.add_argument("--sqlite", required=True, help="源 SQLite 文件路径（如 sinopharm.db 或 deerflow.db）")
    parser.add_argument("--postgres", required=True, help="目标 PostgreSQL 连接串")
    parser.add_argument("--batch-size", type=int, default=1000, help="每批写入行数，默认 1000")
    parser.add_argument("--truncate-target", action="store_true", help="写入前先清空目标库业务表（用于重跑迁移）")
    args = parser.parse_args()
    migrate(Path(args.sqlite), args.postgres, batch_size=args.batch_size, truncate_target=args.truncate_target)


if __name__ == "__main__":
    main()
