"""用独立临时库复算模拟工资，既不连接业务库，也不输出人员明细。"""

import argparse
import asyncio
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from app.gateway.data_sources.payroll import payroll_summary
from deerflow.persistence.organization.payroll import payroll_records, simulate_salary


def verify(condition, reason):
    if not condition:
        raise ValueError(reason)


async def reconcile(folder: Path, employees: int):
    """按 50 家公司、每家 5 个部门分配职员。每批只保留 500 名员工的工资。"""
    engine = create_async_engine(sa.URL.create("sqlite+aiosqlite", database=str(folder / "check.sqlite")))
    dept = sa.table("departments", *(sa.column(c) for c in ("id", "company_id", "company_code", "company_name", "code", "name")))
    gross = net = tax = deductions = 0
    try:
        async with engine.begin() as db:
            await db.exec_driver_sql("PRAGMA cache_size=-8192")
            await db.exec_driver_sql("PRAGMA foreign_keys=ON")
            await db.exec_driver_sql("CREATE TABLE departments (id INTEGER PRIMARY KEY, company_id INTEGER, company_code TEXT,company_name TEXT,code TEXT,name TEXT)")
            await db.exec_driver_sql("CREATE TABLE personnel_records (record_id INTEGER PRIMARY KEY,psncode TEXT UNIQUE,company_unit_id INTEGER,department_unit_id INTEGER REFERENCES departments(id))")
            await db.exec_driver_sql("INSERT INTO departments VALUES(?,?,?,?,?,?)", [(i, i // 5, str(i // 5), f"测试单位{i // 5}", str(i), f"部门{i}") for i in range(250)])
            await db.run_sync(payroll_records.create)
            insert = "INSERT INTO payroll_records VALUES(" + ",".join("?" for _ in payroll_records.c) + ")"
            for start in range(1, employees + 1, 500):
                batch = range(start, min(employees + 1, start + 500))
                await db.exec_driver_sql("INSERT INTO personnel_records VALUES(?,?,?,?)", [(i, str(i), (i - 1) % 250 // 5, (i - 1) % 250) for i in batch])
                rows = []
                for i in batch:
                    slips = list(simulate_salary(i, ("专员", "主管", "经理")[i % 3]))
                    verify(len(slips) == 13 and [r[1:3] for r in slips] == [(202600 + m, "regular") for m in range(1, 13)] + [(202612, "bonus")], "单据期间或类型错误")
                    for row in slips:
                        # 独立用原始金额列复算，不调用报表中的任何求和方法。
                        earnings = sum(row[3:9])
                        funds = sum(row[10:17])
                        verify(row[0] == i and earnings == row[9] and earnings - funds - row[17] == row[18], "工资分项不平")
                        gross += earnings
                        net += row[18]
                        tax += row[17]
                        deductions += funds
                    rows.extend(slips)
                await db.exec_driver_sql(insert, rows)
            totals = {}
            for period in (202601, 202612):
                req = SimpleNamespace(pay_group="company", pay_kind="all", pay_start=period, pay_end=202612, offset=0, limit=50)
                report = await payroll_summary(db, dept, req)
                entry = report["totals"]
                verify(entry["employees"] == employees and entry["records"] == employees * (13 if period == 202601 else 2) and entry["bonus_records"] == employees, "工资单与人数不一致")
                verify(len(report["rows"]) == min(50, (employees + 4) // 5), "公司数不一致")
                totals[str(period)] = entry
            for key, value in dict(gross=gross, net=net, income_tax=tax, personal_funds=deductions).items():
                verify(Decimal(totals["202601"][key]) * 100 == value, f"{key} 年度合计差异")
            await verify_metric_totals(db, employees, gross, net)
            return {
                "指标复核": "年度应发、实发、十二月双单及单公司范围通过",
                "人数": employees,
                "单据数": totals["202601"]["records"],
                "十二月单据数": totals["202612"]["records"],
                "总收入分": gross,
                "个人缴费分": deductions,
                "所得税分": tax,
                "实发分": net,
                "差额分": gross - deductions - tax - net,
            }
    finally:
        await engine.dispose()


async def verify_metric_totals(db, employees, gross, net):
    """通过通用的外部业务库路径交叉验证，使用原始分值，和专用工资报表分别计算。"""
    from app.gateway.applications import analysis, catalog, metrics, periods, planner

    names = ["payroll_records", "personnel_records", "departments"]
    pub = await db.run_sync(lambda c: catalog._scan(c, names, None, {}, False))
    tables = pub["tables"]
    for t in names:
        tables[t].update(enabled=True, company_key="")
        for f in tables[t]["fields"].values():
            f["enabled"] = True
    tables["departments"].update(company_key="company_code", mode="code")
    pub["relations"] = [
        dict(left=left, column=col, right=right, target=key, enabled=True) for left, col, right, key in [("payroll_records", "record_id", "personnel_records", "record_id"), ("personnel_records", "department_unit_id", "departments", "id")]
    ]
    pub["metrics"] = metrics.validate(
        pub, [dict(name=name, table="payroll_records", field=key, operation=op, time_key="pay_month") for name, key, op in [("应发", "gross", "合计"), ("实发", "net", "合计"), ("单数", "record_id", "记录数")]], False
    )
    graph = metrics.Graph(pub["metrics"])
    source = dict(published=pub, config={"connection": "test"}, permissions=set(names), columns={("payroll_records", k): {"aggregate", "group"} for k in ("gross", "net", "record_id", "pay_month")})
    scope = {str(i): str(i) for i in range(50)}
    for name, token, expected in [("应发", "2026年", gross), ("实发", "2026年", net), ("单数", "202612", 2 * employees)]:
        period = periods.parse(token + "按公司")
        plan, _ = planner.build(source, [name], period)
        rows = await analysis.aggregate(db, None, source, graph.items[name], period, plan.group, None, scope)
        verify(sum(rows.values()) == expected and len(rows) == min(50, (employees + 4) // 5), "通用指标按公司对账失败")
        if name == "单数":
            limited = await analysis.aggregate(db, None, source, graph.items[name], period, plan.group, None, {"0": "0"})
            verify(limited == {"0": rows["0"]}, "单公司筛选与全量分组不一致")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True, help="临时盘目录，完整验收应预留足够空间")
    parser.add_argument("--employees", type=int, default=200000)
    args = parser.parse_args()
    if not 1 <= args.employees <= 200000:
        parser.error("人数应在 1 到 200000 之间")
    with TemporaryDirectory(dir=args.scratch, prefix="payroll-check-") as path:
        print(json.dumps(asyncio.run(reconcile(Path(path), args.employees)), ensure_ascii=False))
