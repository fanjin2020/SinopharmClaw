"""公司与发布字段的二维试算，以及按当前授权精确定位部门。"""

import asyncio
import csv
import io
from dataclasses import dataclass
from decimal import localcontext
from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.gateway.applications import analysis, catalog, disclosure, metric_read, metrics, periods, planner, runtime
from app.gateway.data_sources import database
from app.gateway.operations import window
from app.gateway.organization.controls import audit
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit

COMPANIES = 12
DEPARTMENTS = 128
CELLS = 240
QUERY_BUDGET = 96


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: str = Field(min_length=1, max_length=100)
    start: int = Field(ge=190001, le=219912)
    end: int = Field(ge=190001, le=219912)
    comparison: Literal["", "同比", "环比"] = ""
    companies: list[str] = Field(default_factory=list, max_length=COMPANIES)
    dimension_table: str = Field(default="", max_length=255)
    dimension_field: str = Field(default="", max_length=255)
    department: str = Field(default="", max_length=36)
    export: bool = False

    @model_validator(mode="after")
    def bounds(self):
        if self.start % 100 not in range(1, 13) or self.end % 100 not in range(1, 13) or self.end < self.start:
            raise ValueError("请核对查询起止年月")
        if len(set(self.companies)) != len(self.companies) or any(not company or len(company) > 36 for company in self.companies):
            raise ValueError("请从当前组织目录选择公司")
        if bool(self.dimension_table) != bool(self.dimension_field) or self.department and (self.dimension_field or len(self.companies) != 1):
            raise ValueError("请选择一个二维字段或单家公司的部门")
        return self


@dataclass(frozen=True)
class Read:
    plan: planner.Plan
    scope: dict
    company: str = ""


def approved_field(tables, table, key):
    t = tables.get(table, {})
    field = t.get("fields", {}).get(key, {})
    return bool(field.get("enabled") and field.get("breakdown") and not field.get("sensitive") and field.get("minimum", 1) == 1 and key not in (t.get("company_key"), t.get("dept_key")))


async def department_nodes(db, company, authorized, parent=None):
    base = sa.select(Unit.id, Unit.code, Unit.name, Unit.parent_id).where(Unit.company_id == company, Unit.active.is_(True), Unit.kind == "department")
    tree_mode = False
    if parent:
        rows = (await db.execute(base.where(Unit.parent_id == parent).order_by(Unit.id).limit(DEPARTMENTS + 1))).all()
        if len(rows) > DEPARTMENTS:
            raise ValueError("当前层级子部门数量超过单级上限")
        tree_mode = True
    else:
        rows = (await db.execute(base.order_by(Unit.id).limit(DEPARTMENTS + 1))).all()
        if len(rows) > DEPARTMENTS:
            # 超过 128 个部门的大型公司自动切换为组织树逐级展开模式，先返回一级部门
            rows = (
                await db.execute(
                    base.where(sa.or_(Unit.parent_id == company, Unit.parent_id.is_(None))).order_by(Unit.id).limit(DEPARTMENTS + 1)
                )
            ).all()
            if len(rows) > DEPARTMENTS:
                raise ValueError("一级部门节点超过单级上限")
            tree_mode = True
    node_ids = [key for key, *_ in rows]
    has_child_ids = set()
    if node_ids:
        has_child_ids = set(
            await db.scalars(
                sa.select(Unit.parent_id)
                .where(Unit.company_id == company, Unit.parent_id.in_(node_ids), Unit.active.is_(True), Unit.kind == "department")
                .distinct()
            )
        )
    allowed = [
        {"id": key, "code": code, "name": name, "parent_id": pid, "has_children": key in has_child_ids}
        for key, code, name, pid in rows
        if key in authorized or key in has_child_ids
    ]
    return rows, allowed, tree_mode


async def visible_source(db, uid, aid, sid):
    policy = await runtime._policy(db, uid, aid)
    rows = metric_read.source_options(policy, sid)
    row = next((row for row in rows if row["id"] == sid), None)
    if row is None:
        raise PermissionError
    return row, policy[1]


async def options(uid, aid, sid, company=None, parent=None):
    async with database.require_session_factory()() as db:
        row, companies = await visible_source(db, uid, aid, sid)
        if company:
            if row["kind"] != "database" or company not in {key for key, _, _ in companies}:
                raise PermissionError
            _, departments, tree_mode = await department_nodes(db, company, row["_department_ids"], parent=parent)
            return {"departments": departments, "tree_mode": tree_mode, "parent": parent or ""}
        tables = row["published"]["tables"]
        dimensions = [
            {"table": table, "field": key, "label": f"{t['label']} · {field['label']}"}
            for table, t in sorted(tables.items())
            if table in row["permissions"]
            for key, field in sorted(t["fields"].items())
            if approved_field(tables, table, key) and "group" in row["columns"].get((table, key), ())
        ]
    allowed = await metric_read.describe(uid, aid, sid)
    definitions = next((item["metrics"] for item in allowed["sources"] if item["id"] == sid), [])
    return {
        "metrics": [m for m in definitions if any(k["requires_period"] for k in m["scope_options"])],
        "companies": [{"id": key, "code": code, "name": name} for key, code, name in sorted(companies, key=lambda x: (x[1], x[0]))],
        "dimensions": dimensions,
        "drill": row["kind"] == "database",
    }


async def authorized(db, uid, row, body, period, scope, group):
    checked = await planner.authorized(db, uid, row, (body.metric,), period, scope, group=group, monthly=True)
    if not isinstance(checked, tuple):
        raise PermissionError
    return checked[1]


def department_rights(row, plan):
    tables = row["published"]["tables"]
    system = row["config"].get("connection") == "system-hr"
    export = True
    for metric, threshold, _ in disclosure.plan_leaves(row, plan):
        anchor, path = catalog.scope_path(tables, row["published"]["relations"], metric.table, metric.route)
        if threshold > 1:
            raise PermissionError
        if system:
            if "personnel_records" not in {metric.table, *(edge["right"] for edge in path)}:
                raise PermissionError
            use = ("personnel_records", "department_unit_id")
        else:
            use = (anchor, tables[anchor].get("dept_key"))
        grants = row["columns"].get(use, ())
        field = tables[use[0]]["fields"].get(use[1], {})
        if not field.get("enabled") or disclosure.minimum({}, [field]) > 1 or "group" not in grants:
            raise PermissionError
        export &= "export" in grants
    return export


async def prepare(db, uid, aid, sid, body):
    row, available = await visible_source(db, uid, aid, sid)
    if body.metric not in {m["name"] for m in row["published"].get("metrics", ())}:
        raise PermissionError
    all_companies = {key: code for key, code, _ in available}
    if set(body.companies) - all_companies.keys():
        raise PermissionError
    scope = {key: all_companies[key] for key in sorted(body.companies or list(all_companies))}
    if not scope or len(scope) > COMPANIES:
        raise ValueError("请显式选择最多十二家公司")
    if len(set(scope.values())) != len(scope):
        raise PermissionError
    period = periods.Period(body.start, periods.shift(body.end, 1), body.comparison)
    if period.length > 12:
        raise ValueError("二维试算最多覆盖十二个月")
    export = True
    department = None
    if body.dimension_field:
        if not approved_field(row["published"]["tables"], body.dimension_table, body.dimension_field):
            raise PermissionError
        plan = await authorized(db, uid, row, body, period, scope, "公司")
        export = plan.export
        readings = []
        for company, code in scope.items():
            limited = {company: code}
            plan = await authorized(db, uid, row, body, period, limited, body.dimension_field)
            if any(dim is None or tuple(dim[:2]) != (body.dimension_table, body.dimension_field) or len(dim) != 3 for dim in plan.dimensions.values()):
                raise PermissionError
            readings.append(Read(plan, limited, code))
    elif body.department:
        if row["kind"] != "database":
            raise PermissionError
        company, code = next(iter(scope.items()))
        # O(1) 精准定位目标部门节点，不再受全公司 128 部门总数上限限制
        target = (
            await db.execute(
                sa.select(Unit.id, Unit.code, Unit.name).where(
                    Unit.id == body.department,
                    Unit.company_id == company,
                    Unit.active.is_(True),
                    Unit.kind == "department",
                )
            )
        ).first()
        if target is None or target[0] not in row["_department_ids"]:
            raise PermissionError
        department = {"id": target[0], "code": target[1], "name": target[2]}
        company_plan = await authorized(db, uid, row, body, period, scope, "公司")
        export = department_rights(row, company_plan) and company_plan.export
        row = {**row, "_department_ids": frozenset({body.department}), "_partial_companies": frozenset({company}), "_department_map": {company: [(target[0], target[1])]}}
        plan = await authorized(db, uid, row, body, period, scope, "")
        readings = [Read(plan, scope, code)]
    else:
        plan = await authorized(db, uid, row, body, period, scope, "公司")
        readings = [Read(plan, scope)]
    required = sum(len(read.plan.required) for read in readings) * period.length * (2 if body.comparison else 1)
    if required > QUERY_BUDGET:
        raise ValueError("二维查询超出预算，请减少公司或期间")
    export &= all(read.plan.export for read in readings)
    if body.export and not export:
        raise PermissionError
    # 每个基础查询也限制单元格数，避免整张宽表读取后才拒绝输出。
    return {**row, "_breakdown_limit": CELLS}, readings, department, export


def cells(data, period, metric, company, *, monthly, department=None):
    out = []
    for current in period.months() if monthly else [period]:
        values = data[(current.start, current.end)][metric]
        earlier = current.baseline() if current.comparison else None
        prior = data[(earlier.start, earlier.end)][metric] if earlier else {}
        keys = sorted(values.keys() | prior.keys(), key=lambda k: (k is not None, str(k)))
        for k in keys:
            value, base = values.get(k), prior.get(k)
            with localcontext() as ctx:
                ctx.prec = 38
                rate = (value - base) / base * 100 if value is not None and base is not None and base > 0 else None
            out.append(
                {
                    "company": company or str(k),
                    "group": department["name"] if department else "未记录" if company and k is None else str(k) if company else "",
                    "period": current.label,
                    "value": str(value) if value is not None else None,
                    "baseline_period": earlier.label if earlier else "",
                    "baseline": str(base) if base is not None else None,
                    "change": str(rate) if rate is not None else None,
                }
            )
    return out


def csv_text(rows, metric, unit):
    def label(value):
        text = " ".join(str(value).split())
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(("公司编码", "分组", "期间", "指标", "单位", "结果", "基期", "基期值", "变化率（%）"))
    for row in rows:
        writer.writerow((label(row["company"]), label(row["group"]), row["period"], label(metric), label(unit), row["value"] or "不可计算", row["baseline_period"], row["baseline"] or "不可计算", row["change"] or ""))
    return buffer.getvalue()


async def run(uid, aid, sid, body):
    factory = database.require_session_factory()
    async with asyncio.timeout(15) as deadline:
        async with factory() as db:
            row, reads, department, export = await prepare(db, uid, aid, sid, body)
            stamp = metric_read.signature(row), row.get("_department_map"), row.get("_partial_companies")
            secret = await db.scalar(sa.select(app_sources.c.secret).where(app_sources.c.id == sid, app_sources.c.app_id == aid))
        output = []
        with window.query(deadline):
            for read in reads:
                data = await analysis.collect({**row, "secret": secret}, read.plan, read.scope)
                output.extend(cells(data, read.plan.period, body.metric, read.company, monthly=read.plan.monthly, department=department))
                if len(output) > CELLS:
                    raise ValueError("二维结果超过二百四十个单元格")
        async with factory.begin() as db:
            current, latest, node, may_export = await prepare(db, uid, aid, sid, body)
            if (metric_read.signature(current), current.get("_department_map"), current.get("_partial_companies")) != stamp or (latest, node, may_export) != (reads, department, export):
                raise PermissionError
            if body.export:
                await audit(db, "二维指标导出", sid, actor_id=uid, app_id=aid, source_id=sid)
    unit = metrics.Graph(row["published"]["metrics"]).items[body.metric].unit
    if body.export:
        return {"csv": csv_text(output, body.metric, unit)}
    return {"data": output, "unit": unit, "export_allowed": export}
