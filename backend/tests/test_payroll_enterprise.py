"""验证薪酬的明细、汇总和访问范围。"""

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from deerflow.persistence import bootstrap
from deerflow.tools.hr_database import HRDatabaseQuery
from deerflow.tools.hr_routing import decide_turn


@pytest.mark.parametrize("question,kind", [("请生成全年薪酬报告", "report"), ("12月年终奖发了多少钱", "data"), ("薪酬报告怎么写", "chat"), ("工资怎么算", "chat")])
def test_payroll_routing(question, kind):
    assert decide_turn(question).kind == kind


def test_simulation():
    from deerflow.persistence.organization.payroll import simulate_salary

    rows = list(simulate_salary(77, "主管"))
    assert len(rows) == 13 and rows == list(simulate_salary(77, "主管"))
    assert [(r[1], r[2]) for r in rows] == [(202600 + i, "regular") for i in range(1, 13)] + [(202612, "bonus")]
    for row in rows:
        assert sum(row[3:9]) == row[9] and row[9] - sum(row[10:18]) == row[18] > 0
    assert not any(rows[-1][3:8] + rows[-1][10:17])


@pytest.mark.asyncio
async def test_migration_and_payroll(tmp_path):
    import asyncio

    from app.gateway.data_sources.payroll import payroll_allowed, payroll_summary
    from deerflow.persistence.organization.payroll import payroll_records, simulate_salary

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pay.db'}")
    try:
        await asyncio.to_thread(bootstrap._upgrade, bootstrap._get_alembic_config(engine), "0056_hr_lookup_indexes")
        await bootstrap.bootstrap_schema(engine, backend="sqlite")
        async with engine.begin() as conn:
            assert await conn.scalar(sa.text("select count(*) from business_roles")) == 4
            assert not await payroll_allowed(conn, "missing")
            for i in [1, 2]:
                await conn.execute(
                    sa.text("insert into personnel_records (record_id,psncode,begindate,company_unit_id,department_unit_id,jobname) values (:i,:code,'2026-01-01',:org,:dept,'专员')"), dict(i=i, code=f"p{i}", org=f"c{i}", dept=f"d{i}")
                )
                await conn.execute(payroll_records.insert(), [dict(zip(payroll_records.c.keys(), row, strict=True)) for row in simulate_salary(i, "专员")])
            departments = sa.select(
                sa.literal("d1").label("id"),
                sa.literal("c1").label("company_id"),
                sa.literal("公司").label("company_name"),
                sa.literal("公司编码").label("company_code"),
                sa.literal("部门").label("name"),
                sa.literal("部门编码").label("code"),
            ).cte()
            report = await payroll_summary(conn, departments, HRDatabaseQuery(action="payroll"))
            assert report["totals"]["employees"] == 1 and report["totals"]["records"] == 13
            assert len(report["rows"]) == 13
            assert all(row["employees"] == 1 for row in report["rows"])
            dec = await payroll_summary(conn, departments, HRDatabaseQuery(action="payroll", pay_start=202612, pay_end=202612, pay_kind="bonus"))
            assert dec["totals"]["records"] == 1
            assert dec["totals"]["bonus"] == dec["totals"]["gross"]
    finally:
        await engine.dispose()
