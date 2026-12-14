"""验证跨年薪酬只依据可见人员确定期间，跨库环境不混用数据标识。"""

from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.data_sources.payroll import payroll_summary
from deerflow.persistence.organization import details  # noqa: F401  注册任职表的组织外键
from deerflow.persistence.organization.payroll import payroll_records, simulate_salary
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.tools.hr_database import HRDatabaseQuery


@pytest.mark.parametrize("start,end", [(202600, 202612), (202613, 202702), (202701, 202612), (None, 202704), (202601, None)])
def test_reject_invalid_periods(start, end):
    with pytest.raises(ValidationError):
        HRDatabaseQuery(action="payroll", pay_start=start, pay_end=end)


@pytest.mark.asyncio
async def test_payroll_cutoff_and_scope(monkeypatch):
    monkeypatch.delenv("SC_PAYROLL_DATASET", raising=False)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as db:
            await db.run_sync(personnel_records.create)
            await db.run_sync(payroll_records.create)
            for record_id in [1, 2]:
                await db.execute(sa.text("INSERT INTO personnel_records (record_id, psncode, begindate, company_unit_id, department_unit_id) VALUES (:n,:code,'2026-01-01',:code,:code)"), {"n": record_id, "code": str(record_id)})
            for rid, month in [(1, 202612), (1, 202702), (2, 202809)]:
                row = dict(zip(payroll_records.c.keys(), next(iter(simulate_salary(rid, "主管"))), strict=True))
                await db.execute(payroll_records.insert().values(**{**row, "pay_month": month}))
            departments = sa.select(
                sa.literal("1").label("id"), sa.literal("1").label("company_id"), sa.literal("A").label("company_code"), sa.literal("甲").label("company_name"), sa.literal("D").label("code"), sa.literal("一部").label("name")
            ).cte()

            async def query(**options):
                return await payroll_summary(db, departments, HRDatabaseQuery(action="payroll", **options))

            report = await query()
            assert (report["pay_start"], report["pay_end"]) == (202701, 202702)
            assert report["missing_months"] == [202701] and report["totals"]["records"] == 1
            assert report["simulated"] is True
            report = await query(pay_start=202612, pay_end=202702, pay_group="company")
            assert report["totals"]["records"] == 2 and report["totals"]["employees"] == 1
            assert report["missing_months"] == [202701]
            absent = await query(pay_start=202809, pay_end=202809)
            assert "无" in absent["error"] and "totals" not in absent
            monkeypatch.setenv("SC_PAYROLL_DATASET", "official")
            result = await query()
            assert not result["simulated"] and "模拟" not in result["dataset"]
    finally:
        await engine.dispose()


def test_published_migrations_use_frozen_definitions():
    versions = Path(__file__).parents[1] / "packages/harness/deerflow/persistence/migrations/versions"
    for number in (f"{version:04}" for version in range(57, 64)):
        assert "from deerflow.persistence." not in next(versions.glob(number + "_*.py")).read_text(encoding="utf8")
