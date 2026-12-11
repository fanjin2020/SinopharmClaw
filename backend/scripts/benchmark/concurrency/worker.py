#!/usr/bin/env python3
"""A worker running as its own separate OS process -- its own engine/connection,
sharing nothing with the parent process or other workers, to simulate real
Gateway workers (separate processes, not asyncio tasks inside one process).

Connects DIRECTLY via SQLAlchemy (bypassing init_engine_from_config's
Alembic schema-state bootstrap, which costs ~8.5s per call regardless of
backend -- a real, separately-disclosed cost, but not what this benchmark
measures. The schema is already bootstrapped once by the orchestrator's
seed_baseline() before any worker starts, so a worker attaching directly is
exactly what a warm Gateway worker process does after its own one-time
startup, and isolates DB lock/throughput behavior from Python/import
cold-start cost).

Each worker does a fixed mix of reads (get_user_by_email) and writes
(create_user) against the SAME shared users table, and prints one JSON line
to stdout (latency + success/error per op), collected by the orchestrator
(run_concurrency_bench.py) afterward.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

# 脚本/本克马克/通币/ worker.py ->后端/是3个
# 级别上，与 run_concurrency_bench.py
# 相同(它使这个文件作为子进程产出,cwd已经被设定为
# BACKEND_DIR,但这个文件也可以自行运行/进口，因此它从中
# 产生自己的 sys.path 条目，而不是依赖母的cwd).
BACKEND_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.gateway.auth.models import User  # noqa: E402
from app.gateway.auth.repositories.sqlite import SQLiteUserRepository  # noqa: E402
from deerflow.config.database_config import DatabaseConfig  # noqa: E402

# 一定是完全相同的绝对路径 run_concurrency_bench.py
# 's seed_baseline ()计算
# SQLITE_BENCH_DIR -- DatabaseConfig 解决了
# 一位亲戚 sqlite_dir 与 CALLER 's CWD
# 的相对关系，所以只要引用脚本，就默默地将锯子和工人指向不同的目录。
# 后端/( 种子从援引者本身的 CWD 中进行程序运行 );
# 工人产卵时的产卵量为cwd= BACKEND_DIR,不一定匹配。
SQLITE_BENCH_DIR = str(BACKEND_DIR / ".deer-flow" / "bench_data")

# 每条应用程序的每个连接 PRAGMA SQLite 连接(鹿流/持久性
# /engine.py::_enable_sqlite_wal).
# journal_mode 一直这样 WAL 顺便从锯木机的引擎中取出但同步和同步
# foreign_keys 连接:没有这种连接，工人将运行于 SQLite
# 's 同步=FULL / foreign_keys=OFF 默认及其写入
# 路径比模拟的部署要支付不同的(重)每
# 个承诺的fsync成本。与该听众手动
# 同步，只有这四行，两个站点相互引用。
_APP_SQLITE_PRAGMAS = (
    "PRAGMA journal_mode=WAL;",
    "PRAGMA synchronous=NORMAL;",
    "PRAGMA foreign_keys=ON;",
    "PRAGMA busy_timeout=30000;",
)


def read_count(n_ops: int, read_ratio: float) -> int:
    """Exact number of reads out of n_ops -- round() rather than int()'s
    truncation-toward-zero, so the documented default (n_ops=50,
    read_ratio=0.7) yields 35 reads, not 34."""
    return round(n_ops * read_ratio)


def is_read_op(i: int, n_ops: int, n_reads: int) -> bool:
    """Whether op index i (0-based) is a read, given exactly n_reads reads
    spread evenly across n_ops slots.

    The previous check, `(i % 100) < int(read_ratio * 100)`, assumed n_ops
    was always >= 100: for the documented/default n_ops=50 (or any n_ops <=
    100), i % 100 == i, so every op satisfies i < read_ratio*100 up to i=69
    and every op after that fails it -- meaning the entire 50-op run was
    either all reads or all writes depending on read_ratio, never the
    claimed mixed workload.

    This instead uses modular (Bresenham-style) spacing: stepping i*n_reads
    through n_ops slots visits exactly n_reads distinct residues below
    n_reads, evenly distributed rather than clustered at the front, and
    produces precisely n_reads True values across the n_ops calls for any
    n_ops/n_reads pair.
    """
    if n_ops <= 0 or n_reads <= 0:
        return False
    if n_reads >= n_ops:
        return True
    return (i * n_reads) % n_ops < n_reads


def make_session_factory(backend: str, pg_url: str, pg_schema: str):
    """Build engine + session factory directly, without the Alembic
    bootstrap dance -- caller guarantees the schema already exists.

    pg_schema is the SAME disposable per-run schema the orchestrator's
    seed_baseline() already bootstrapped -- never "public" -- so a worker
    attaching directly lands in the right namespace instead of falling
    back to whatever the connection's default search_path happens to be.
    """
    if backend == "sqlite":
        cfg = DatabaseConfig(backend="sqlite", sqlite_dir=SQLITE_BENCH_DIR)
        url = cfg.app_sqlalchemy_url
        engine = create_async_engine(url, connect_args={"timeout": 30})

        @event.listens_for(engine.sync_engine, "connect")
        def _match_app_sqlite_pragmas(dbapi_conn, _record):  # noqa: ARG001 — SQLAlchemy contract
            cursor = dbapi_conn.cursor()
            try:
                for pragma in _APP_SQLITE_PRAGMAS:
                    cursor.execute(pragma)
            finally:
                cursor.close()
    else:
        cfg = DatabaseConfig(backend="postgres", postgres_url=pg_url, postgres_schema=pg_schema)
        url = cfg.app_sqlalchemy_url
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": pg_schema}})
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def run_worker(backend: str, worker_id: int, n_ops: int, read_ratio: float, known_emails: list[str], pg_url: str, pg_schema: str):
    t_conn0 = time.perf_counter()
    engine, sf = make_session_factory(backend, pg_url, pg_schema)
    # 现在强迫真正的物理连接(不是懒惰),所以 conn_time
    # 反映了工人第一次 DB 往返的实际成本，与第一次要求的
    # 工人网关一样。输入空 AsyncSession 就是检查
    # 连接 NOT -- -- SQLAlchemy在第一次声明
    # 执行之前保持懒惰 -- -- 因此这必须运行一个实际操作。
    # 轻量级查询， 不只是 `async with sf(): pass`,
    # 或以下循环中第一次一次性操作， 默默地吸收了连接- 建
    # 立成本而不是 conn_time (16名工人的真实扭曲: 这16
    # 名冷的第一操作员是1600-op样本的1%, 可以扭曲所报的)
    # p99).
    async with sf() as session:
        await session.execute(text("SELECT 1"))
    conn_time = time.perf_counter() - t_conn0
    repo = SQLiteUserRepository(sf)

    # 信号准备就绪，然后在触摸操作回路定时器前挡住管弦
    # 乐器的起动信号。没有这个，每个工人在 ITS
    # OWN 进口+连接完成后立即开始定时回路。 因此，
    # 管弦乐器 wall_time (在任何工人被产卵
    # 之前开始)包括N相交的启动过程费用，早期工人运行
    # 这使得每个工人都跨越同一起始线，因此 wall_time
    # 衡量实际同时执行，而不是启动skew(见
    # run_workers ()
    # run_concurrency_bench.py 中的另一半握手)。
    print("READY", flush=True)
    sys.stdin.readline()
    # 时间只为操作阶段。 管弦乐手的壁上钟在通讯( ) 返回后被
    # 采样， 因此它也覆盖了这个工人的 engine.dispose
    # ( ), 结果序列化和 stdout 转移 -- 撕裂，
    # 而不是争论。 管弦乐手使用最大 ops_elapsed_s
    # 来代替工人( 全部由同一 GO ) 作为吞吐量窗口。
    t_ops0 = time.perf_counter()

    results = []
    n_reads = read_count(n_ops, read_ratio)
    for i in range(n_ops):
        is_read = is_read_op(i, n_ops, n_reads)
        t0 = time.perf_counter()
        ok = True
        err = None
        try:
            if is_read:
                email = known_emails[(worker_id * n_ops + i) % len(known_emails)]
                await repo.get_user_by_email(email)
            else:
                u = User(
                    id=uuid4(),
                    email=f"bench_w{worker_id}_{i}_{uuid4().hex[:8]}@conc-bench-teste.com",
                    password_hash="h",
                    system_role="user",
                    created_at=datetime.now(UTC),
                    oauth_provider=None,
                    oauth_id=None,
                    needs_setup=False,
                    token_version=0,
                )
                await repo.create_user(u)
        except Exception as e:
            ok = False
            err = f"{type(e).__name__}: {str(e)[:200]}"
        elapsed = time.perf_counter() - t0
        results.append({"op": "read" if is_read else "write", "ok": ok, "err": err, "latency_s": elapsed})

    ops_elapsed = time.perf_counter() - t_ops0
    await engine.dispose()
    return {
        "worker_id": worker_id,
        "conn_time_s": conn_time,
        "ops_elapsed_s": ops_elapsed,
        "results": results,
    }


def main():
    backend = sys.argv[1]
    worker_id = int(sys.argv[2])
    n_ops = int(sys.argv[3])
    read_ratio = float(sys.argv[4])
    known_emails = sys.argv[5].split(",")
    pg_url = sys.argv[6] if len(sys.argv) > 6 else ""
    pg_schema = sys.argv[7] if len(sys.argv) > 7 else ""

    out = asyncio.run(run_worker(backend, worker_id, n_ops, read_ratio, known_emails, pg_url, pg_schema))
    print(json.dumps(out))


if __name__ == "__main__":
    main()
