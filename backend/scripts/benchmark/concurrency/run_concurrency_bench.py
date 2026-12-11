#!/usr/bin/env python3
"""Real concurrency benchmark: N SEPARATE OS processes (subprocess.Popen,
not asyncio.gather, not threading) hitting the SAME users table at the same
time, comparing SQLite vs Postgres at 2/4/8/16 workers.

This tests exactly the scenario DeerFlow's own docs describe
(CONFIGURATION.md line 325): "Multi-worker deployments (GATEWAY_WORKERS > 1)
must use the Postgres database backend... SQLite silently ignores row-level
locks" -- multiple Gateway PROCESSES, each with its own connection, not
multiple async tasks inside ONE process (which a prior single-process
benchmark already showed has no problem).

Usage:
    uv run python scripts/benchmark/concurrency/run_concurrency_bench.py \
        --backend sqlite --workers 2,4,8,16 --ops-per-worker 50 --read-ratio 0.7

    uv run python scripts/benchmark/concurrency/run_concurrency_bench.py \
        --backend postgres --workers 2,4,8,16 --ops-per-worker 50 --read-ratio 0.7 \
        --pg-url postgresql+asyncpg://deerflow_test:deerflow_test_pw@localhost/deerflow_test
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

# 脚本/基准/货币/ run_concurrency_bench.py
# - >后端/是上行3个级别并发 - >基准 - >脚本
# - >后端). 衍生自此文件的自有位置，不是硬码，所以所记录的。
# `uv run python scripts/benchmark/concurrency/run_concurrency_bench.py`
# 命令从任何检查中都起作用，而不仅仅是在特定的固定路径上。
BACKEND_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BACKEND_DIR))

# checkpoint_bench_common.py 是一个兄弟会的脚本文件夹，
# 不是包(参见自己的docstring)——相同 sys.path ——插入-当
# 时的进口模式 bench_channels.py / bench_production.py
# 已经用于它，在这里再使用如此百分位()有一条正确的执行而不是两条。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "checkpoint"))
from checkpoint_bench_common import percentile  # noqa: E402

WORKER_SCRIPT = Path(__file__).parent / "worker.py"
# 绝对路径，由播种者(此文档)和每个工人过程共享(worker.py's
# make_session_factory).
# DatabaseConfig.sqlite_dir 解析相对字符串对齐 CALLER's CWD,
# 而不是此文件的位置 -- -- 传递字面意思 ". deer-flow/
# "bench_data" 指管弦乐团(从任何援引的地方跑来)和工人
# (与cwd相生=(阴阳相生).BACKEND_DIR)
# 可以默默地解决两个不同的目录，只要从外部后端引用这个脚本
# /,工人就会指向一个 DB 种子从未创建(或已经创建)
# removed).
SQLITE_BENCH_DIR = str(BACKEND_DIR / ".deer-flow" / "bench_data")
# 管弦乐手本身已经运行在正确的解释器下 `uv run python...`,
# 根据文件本身的用法docstring上)
# ——为工人重新使用，而不是用第二个硬码的 venv 路
# 径，默默地假设鹿流被检查出 /opt/deer-flow.
PYTHON = [sys.executable]


async def seed_baseline(backend: str, pg_url: str, pg_schema: str, n_users: int = 100) -> list[str]:
    """Populate a known baseline BEFORE the concurrent run starts -- worker
    reads target these known emails (not ones the workers themselves are
    creating), so read and write paths don't depend on each other within
    the same run."""
    from app.gateway.auth.models import User
    from app.gateway.auth.repositories.sqlite import SQLiteUserRepository
    from deerflow.config.database_config import DatabaseConfig
    from deerflow.persistence.engine import close_engine, get_session_factory, init_engine_from_config

    if backend == "sqlite":
        sqlite_dir = Path(SQLITE_BENCH_DIR)
        if sqlite_dir.exists():
            shutil.rmtree(sqlite_dir)
        cfg = DatabaseConfig(backend="sqlite", sqlite_dir=SQLITE_BENCH_DIR)
    else:
        # pg_schema 是这个基准运行(见主())的一个独特的、
        # 可支配的计数方案——从不“公开”,也不使用任何实际部署可能已经
        # 使用的计数方案。 init_engine_from_config
        # 自动创建了它，并给它打上针子 search_path,因
        # 此下面的每个表(包括 DELETE 重复的工人计数重新播种。
        # 被设定为这个运行的自己丢弃的命名空间。
        cfg = DatabaseConfig(backend="postgres", postgres_url=pg_url, postgres_schema=pg_schema)

    await init_engine_from_config(cfg)
    sf = get_session_factory()
    repo = SQLiteUserRepository(sf)
    if backend == "postgres":
        # 清理工人先前的排行，以免他们通过迭代
        # WITHIN 积累——这里安全，因为它被
        # (通过 search_path )扩展到
        # 这个跑步本身的孤立计划，从不共享/生产。
        from sqlalchemy import text

        from deerflow.persistence.engine import get_engine

        engine = get_engine()
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM users"))
    emails = []
    for i in range(n_users):
        email = f"baseline_{i}@conc-bench-teste.com"
        u = User(id=uuid4(), email=email, password_hash="h", system_role="user", created_at=datetime.now(UTC), oauth_provider=None, oauth_id=None, needs_setup=False, token_version=0)
        await repo.create_user(u)
        emails.append(email)
    await close_engine()
    return emails


async def drop_isolated_schema(pg_url: str, pg_schema: str) -> None:
    """Drop this run's disposable Postgres schema (and everything in it) once
    every worker-count sweep has finished. Only ever targets the unique
    per-run schema main() generated -- never "public" or a caller-supplied
    name, so there's nothing here that can reach into a real deployment's
    namespace even if --pg-url points at one."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from deerflow.config.database_config import DatabaseConfig

    cfg = DatabaseConfig(backend="postgres", postgres_url=pg_url, postgres_schema=pg_schema)
    engine = create_async_engine(cfg.app_sqlalchemy_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{pg_schema}" CASCADE'))
    finally:
        await engine.dispose()


def run_workers(backend: str, n_workers: int, ops_per_worker: int, read_ratio: float, known_emails: list[str], pg_url: str, pg_schema: str):
    emails_arg = ",".join(known_emails)
    procs = []  # 列表 worker_id,Popen) -- worker_id 一
    # 直保留，因此，坠机工人的诊断可以归结为下面的右位码，而不是占位符
    # " worker_id ": None: 每一个被撞倒的工人都得分。
    for wid in range(n_workers):
        cmd = PYTHON + [str(WORKER_SCRIPT), backend, str(wid), str(ops_per_worker), str(read_ratio), emails_arg, pg_url, pg_schema]
        p = subprocess.Popen(cmd, cwd=str(BACKEND_DIR), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        procs.append((wid, p))

    # 开始屏障:等待每个工人打印 READY (连
    # 接建立， 就在它自己定时的循环之前 --
    # -- 见 worker.py否则，早期工人会比
    # 那些仍在开始的工人先跑，而不是在受控制的N-
    # 工人争议计量中跑出。 GO 和委员会最后行动
    # 吞吐量窗口是其中的最大值(见摘要);交错
    # Python-startup + connection cost stays out of it (conn_time_s measures
    # 打印前发生事故的工人 READY 关闭其
    # stdout,因此读行()返回“”而不是挂起。
    # 下面的回路报告，同一工人通过非零回路码坠入。
    for _wid, p in procs:
        p.stdout.readline()

    for _wid, p in procs:
        try:
            p.stdin.write("GO\n")
            p.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass  # 工人已经退出了 — 没有什么可以放出 Do NOT 关闭
        # p.stdin 这里: p.communicate 冲出并关闭
        # 它， 和第二个关闭， 冲出后会变成一个未被找到的
        # ValueError (“I/O操作在封闭文件中” )。 工人读取的正
        # 是一行(上面的 GO ), 所以冲出就是它所需要的所有释放。

    worker_outputs = []
    for wid, p in procs:
        stdout, stderr = p.communicate()
        if p.returncode != 0:
            # 即刻被浮出水面(不只是嵌入摘要 JSON ),所以
            # 一次相撞事件是实时可见的，不仅仅是有人读取
            # crashed_workers 后从最后报告中被发现。
            print(f"--- worker {wid} crashed (exit {p.returncode}): {stderr[-2000:]} ---", file=sys.stderr)
            worker_outputs.append({"worker_id": wid, "crashed": True, "stderr": stderr[-2000:], "results": []})
            continue
        try:
            worker_outputs.append(json.loads(stdout.strip().splitlines()[-1]))
        except Exception as e:
            msg = f"parse error: {e}; stdout={stdout[-500:]}; stderr={stderr[-500:]}"
            print(f"--- worker {wid} produced unparseable output: {msg} ---", file=sys.stderr)
            worker_outputs.append({"worker_id": wid, "crashed": True, "stderr": msg, "results": []})
    return worker_outputs


def summarize(worker_outputs, n_workers: int, ops_per_worker: int) -> dict:
    all_results = []
    crashed = 0
    crashed_worker_errors = []
    ops_windows = []
    for w in worker_outputs:
        if w.get("crashed"):
            crashed += 1
            crashed_worker_errors.append({"worker_id": w.get("worker_id"), "stderr": w.get("stderr")})
            continue
        all_results.extend(w["results"])
        if "ops_elapsed_s" in w:
            ops_windows.append(w["ops_elapsed_s"])

    # 所有非被挤压的工人都由同样的 GO 释放，因此
    # 工人的操作阶段所经过的最慢是每个工人争吵的窗口。
    # 使用它(而不是管弦乐手的后通信()墙上钟)使
    # 每个工人 engine.dispose ()+
    # 结果序列化+ stdout 转移出吞吐量数字。
    ops_window = max(ops_windows) if ops_windows else 0.0

    total_ops = len(all_results)
    errors = [r for r in all_results if not r["ok"]]
    latencies = sorted(r["latency_s"] for r in all_results)
    err_types = {}
    for r in errors:
        key = r["err"].split(":")[0] if r["err"] else "unknown"
        err_types[key] = err_types.get(key, 0) + 1

    def pct(p):
        # p是0.1分数，此处(0.50/0.95/0.99);
        # checkpoint_bench_common 百分位数()为0.100,并且已
        # 经纠正了最近一个分数的插值((n-1) *%/100,而不是直接用作
        # 指数的英寸(n*p) -- -- 即一个分数的出出p95/p99,对
        # 于任何20个或更小的值样本，以及对于文件记录的数值，都达到了最大值。
        # 百相相相违。
        if not latencies:
            return None
        return percentile(latencies, p * 100)

    return {
        "n_workers": n_workers,
        "ops_per_worker": ops_per_worker,
        "expected_total_ops": n_workers * ops_per_worker,
        "completed_ops": total_ops,
        "crashed_workers": crashed,
        "crashed_worker_errors": crashed_worker_errors,
        "errors": len(errors),
        "error_types": err_types,
        "ops_window_s": round(ops_window, 3),
        "throughput_ops_per_s": round(total_ops / ops_window, 2) if ops_window > 0 else None,
        "latency_p50_ms": round(pct(0.50) * 1000, 3) if pct(0.50) is not None else None,
        "latency_p95_ms": round(pct(0.95) * 1000, 3) if pct(0.95) is not None else None,
        "latency_p99_ms": round(pct(0.99) * 1000, 3) if pct(0.99) is not None else None,
        "latency_max_ms": round(latencies[-1] * 1000, 3) if latencies else None,
    }


def summary_indicates_failure(summary: dict) -> bool:
    """True if this worker-count sweep's summary represents a broken run,
    not a real measurement:

    - a crashed worker, or fewer completed results than expected without a
      crash -- an all-crashed sweep still produces a well-formed-looking
      summary (crashed_workers: N, completed_ops: 0,
      throughput_ops_per_s: 0.0);
    - any failed op (errors > 0). This benchmark's conclusions rest on
      "0 errors on both backends"; a sweep where every op completed but
      raised (e.g. writes hitting OperationalError) has completed_ops ==
      expected and 0 crashes, so it would otherwise pass as a clean
      measurement. The error breakdown stays in the printed JSON either
      way -- this only stops the exit code from calling it clean."""
    return summary["crashed_workers"] > 0 or summary["completed_ops"] != summary["expected_total_ops"] or summary.get("errors", 0) > 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", required=True, choices=["sqlite", "postgres"])
    ap.add_argument("--workers", required=True, help="comma-separated list, e.g. 2,4,8,16")
    ap.add_argument("--ops-per-worker", type=int, default=50)
    ap.add_argument("--read-ratio", type=float, default=0.7)
    ap.add_argument("--pg-url", default="")
    ap.add_argument("--baseline-users", type=int, default=100)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.backend == "postgres" and not args.pg_url:
        ap.error("--pg-url is required for --backend postgres")

    worker_counts = [int(x) for x in args.workers.split(",")]
    all_summaries = []
    # 一次扫荡，每个工人坠毁的地方仍然产生一个精细的总结 crashed_workers,
    # completed_ops:0, throughput_ops_per_s:
    # 0.0)——退出0,因为这个操作使一个断了的运行无
    # 法从真实(如果平稳)的测量到检查退出代码的任何事物，
    # 让一个垃圾--out文件坐在真实文件旁边，与真实文
    # 件相同。跟踪整个工人统计扫描，而不仅仅是最后一个重
    # 复，所以中间一个坏 n_workers 值不会得到
    # 被后来成功者所掩盖
    had_failure = False

    # 一种一次性的 ENTIRE 引用(在下面工人统计
    # 的扫描中重复使用，在结束的时候就放弃一次) --
    # --pg-url接受任意的数据库 URL,因此，
    # 这绝不能触及“公共”或任何可能使用的命名空间。
    # seed_baseline / run_workers / worker.py 在后端忽略了它。
    pg_schema = f"bench_{uuid4().hex[:12]}" if args.backend == "postgres" else ""

    try:
        for n_workers in worker_counts:
            print(f"--- seeding baseline ({args.backend}, {args.baseline_users} users{f', schema={pg_schema}' if pg_schema else ''}) ---", file=sys.stderr)
            emails = asyncio.run(seed_baseline(args.backend, args.pg_url, pg_schema, args.baseline_users))

            print(f"--- running {n_workers} workers ({args.backend}, {args.ops_per_worker} ops/worker) ---", file=sys.stderr)
            worker_outputs = run_workers(args.backend, n_workers, args.ops_per_worker, args.read_ratio, emails, args.pg_url, pg_schema)
            summary = summarize(worker_outputs, n_workers, args.ops_per_worker)
            summary["backend"] = args.backend
            all_summaries.append(summary)
            print(json.dumps(summary, indent=2), file=sys.stderr)
            if summary_indicates_failure(summary):
                had_failure = True
    finally:
        if pg_schema:
            print(f"--- dropping isolated schema {pg_schema} ---", file=sys.stderr)
            asyncio.run(drop_isolated_schema(args.pg_url, pg_schema))

    result = {"backend": args.backend, "read_ratio": args.read_ratio, "runs": all_summaries}
    output = json.dumps(result, indent=2)
    if args.out:
        Path(args.out).write_text(output)
    # 无条件打印，失败与否——断开跑道的诊断
    # crashed_worker_errors,不匹配的操作计数)正是调
    # 试它所需要的，所以 JSON 在下面的出站代码能够使任何
    # 出站 stdout 在非零出站时都失去它之前就出站了。
    print(output)

    if had_failure:
        sys.exit(1)


if __name__ == "__main__":
    main()
