"""Exercise the real migrations and backup script on disposable PostgreSQL (Linux only)."""

import asyncio
import os
import pwd
import subprocess
import tempfile
from pathlib import Path

from alembic import command
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine

from sinopharm.persistence import bootstrap

SCRIPTS = Path(__file__).resolve().parent
BASE = "0078_application_governance"
JOBS = "0079_ops_jobs"
HEAD = "0083_billing_evidence"


def rehearsal(work: Path):
    account = pwd.getpwnam("nobody") if os.geteuid() == 0 else pwd.getpwuid(os.geteuid())
    identity = {}
    if os.geteuid() == 0:
        os.chown(work, account.pw_uid, account.pw_gid)
        identity = dict(user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
    env.update(PGHOST=str(work), PGUSER=account.pw_name, PGDATABASE="postgres", LANG="C", SC_BACKUP_DIR=str(work / "backup"))

    def run(*args, server=False, **kwargs):
        return subprocess.run(args, cwd=work, env=env, check=True, timeout=120, text=True, **(identity if server else {}), **kwargs)

    def sql(statement, db="postgres"):
        return run("psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", statement, stdout=subprocess.PIPE).stdout.strip()

    run("initdb", "-D", "pg", "--no-locale", "-E", "UTF8", server=True, stdout=subprocess.DEVNULL)
    run("pg_ctl", "-D", "pg", "-l", "server.log", "-o", f"-k {work} -h ''", "-w", "start", server=True)
    try:
        url = URL.create("postgresql+asyncpg", username=account.pw_name, database="postgres", query={"host": str(work)})
        engine = create_async_engine(url)
        cfg = bootstrap._get_alembic_config(engine)
        asyncio.run(engine.dispose())
        version = "SELECT version_num FROM alembic_version"

        def verify(condition, message):
            if not condition:
                raise RuntimeError(message)

        def protected(target, current):
            try:
                command.downgrade(cfg, target)
            except RuntimeError as exc:
                if "防止降级丢失数据" not in str(exc):
                    raise
            else:
                raise RuntimeError("Nonempty downgrade was not rejected")
            verify(sql(version) == current, "Migration revision changed after rejection")

        bootstrap._upgrade(cfg, BASE)
        sql("INSERT INTO system_applications(id,name,description,keywords,enabled,revision) VALUES ('sample','rehearsal','','[]',true,7)")
        bootstrap._upgrade(cfg, JOBS)
        bootstrap._upgrade(cfg, HEAD)
        command.downgrade(cfg, BASE)
        verify(sql(version) == BASE, "Empty downgrade failed")
        bootstrap._upgrade(cfg, JOBS)
        sql("INSERT INTO sc_ops_jobs(job_id,kind,status,submitted_at,attempt) VALUES ('sample','full_drift_scan','completed',1,1)")
        protected(BASE, JOBS)
        bootstrap._upgrade(cfg, HEAD)
        sql("INSERT INTO sc_ops_outbox(job_id,status,payload,due,attempt) VALUES ('sample','pending','{}',1,0)")
        protected(JOBS, HEAD)
        run("bash", str(SCRIPTS / "backup_postgres.sh"))
        (archive,) = (work / "backup").glob("*.dump")
        run("createdb", "restored")
        run("pg_restore", "--single-transaction", "--no-owner", "--no-privileges", "--exit-on-error", "-d", "restored", str(archive))
        tables = "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
        names = sql(tables)
        verify(names == sql(tables, "restored"), "Restored table inventory mismatch")
        for db in ("postgres", "restored"):
            verify(sql(version, db) == HEAD, "Unexpected migration revision")
            verify(sql("SELECT revision FROM system_applications WHERE id='sample' AND name='rehearsal'", db) == "7", "Application mismatch")
            linked = "SELECT count(*) FROM sc_ops_jobs j JOIN sc_ops_outbox o USING(job_id) WHERE j.status='completed' AND o.status='pending'"
            verify(sql(linked, db) == "1", "Task linkage mismatch")
        print(f"RECOVERY_OK: PostgreSQL {sql('SHOW server_version')}, {len(names.splitlines())} tables, {HEAD}, both downgrade guards")
    finally:
        run("pg_ctl", "-D", "pg", "-m", "fast", "-w", "stop", server=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sc-pg-", dir="/tmp") as directory:
        rehearsal(Path(directory))
