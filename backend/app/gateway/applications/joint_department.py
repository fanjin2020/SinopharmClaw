"""限定已审核期间、法人与稳定部门主键的联合取数。"""

import sqlalchemy as sa
from pydantic import Field, model_validator

from app.gateway.applications import api_catalog, catalog, disclosure, metrics
from app.gateway.applications.contracts import Name, Strict
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit


def valid_month(value):
    return 190001 <= value <= 219912 and 1 <= value % 100 <= 12


class Alignment(Strict):
    company_id: Name
    start: int = Field(strict=True)
    end: int = Field(strict=True)

    @model_validator(mode="after")
    def check_dates(self):
        if not valid_month(self.start) or not valid_month(self.end) or self.start > self.end:
            raise ValueError("请核对部门映射的有效起止年月")
        return self


async def directory(db, company_id):
    company = (await db.execute(sa.select(Unit.code, Unit.name).where(Unit.id == company_id, Unit.kind == "company", Unit.active.is_(True)))).one_or_none()
    if company is None:
        raise ValueError("对齐法人已停用或不存在")
    roster = (await db.execute(sa.select(Unit.id, Unit.code, Unit.name, Unit.parent_id, Unit.set_id).where(Unit.company_id == company_id, Unit.kind == "department", Unit.active.is_(True)).order_by(Unit.id))).all()
    if not roster:
        raise ValueError("对齐法人没有启用部门")
    return company.code, roster, digest([tuple(company), [tuple(node) for node in roster]])


def checked_tables(row, name, company_id, company_code, roster):
    if row["kind"] != "database" or row["config"].get("connection") == "system-hr":
        raise ValueError("部门对齐只支持已发布显式部门映射的外部数据库")
    published = row["published"]
    graph = metrics.Graph(published["metrics"])
    if name not in graph.items:
        raise ValueError("部门对齐的输入指标尚未发布")
    company_map = row["config"].get("company_map") or {}
    if len({value.strip().casefold() for value in company_map.values()}) != len(company_map):
        raise ValueError("来源法人映射存在重复编码")
    api_catalog.translate(row, {company_id: company_code})
    required = set()
    for key in graph.leaves(name):
        metric = graph.items[key]
        anchor, edges = catalog.scope_path(published["tables"], published["relations"], metric.table, metric.route)
        table = published["tables"][anchor]
        dept = table.get("dept_key")
        if edges or table["mode"] != "code" or not dept or dept == table["company_key"] or not metric.time_key:
            raise ValueError("部门对齐要求指标表直接使用法人及部门编码并具有期间字段")
        mapping = table.get("dept_map") or {}
        expected = [str(mapping.get(node.id, "")).strip().casefold() for node in roster]
        if mapping.keys() != {node.id for node in roster} or not all(expected) or len(set(expected)) != len(expected):
            raise ValueError("各来源须对同一法人完整配置一对一部门映射")
        fields = table["fields"]
        uses = {metric.field, metric.time_key, dept, table["company_key"], *(f.field for f in metric.filters)}
        if disclosure.minimum(row, [fields[field] for field in uses]) > 1:
            raise ValueError("受保护指标未开放部门联合试算")
        required.update(((anchor, dept, "group"), (anchor, table["company_key"], "aggregate")))
    return required


async def approval(db, body, snapshots):
    from . import federation, service

    alignment = body.department_alignment
    code, roster, roster_stamp = await directory(db, alignment.company_id)
    sources = {}
    for item in body.parts:
        row = await service.source_row(db, item.app_id, item.source_id)
        checked_tables(row, item.metric, alignment.company_id, code, roster)
        stamp = federation.dependency_stamp(row, [p.metric for p in body.parts if p.source_id == item.source_id])
        if stamp != snapshots[item.source_id]:
            service.conflict()
        sources[item.source_id] = stamp
    return {"roster": roster_stamp, "sources": sources}


def authorized_scope(row, part, selected, code, roster, versions, *, comparison=False, snapshot=""):
    from .federation import published_stamp

    company_id, dept_id = selected
    if dept_id not in row["_department_ids"]:
        raise PermissionError("当前账号没有指定部门的数据权限")
    # 联合规划已重新计算并核对新版依赖签名，部门审批还需与其绑定。
    current = snapshot if snapshot.startswith("joint-v2:") else published_stamp(row)
    if current != versions.get(part.source_id):
        raise ValueError("部门对齐的来源版本变化，请重新审核发布")
    fields = checked_tables(row, part.metric, company_id, code, roster)
    if comparison:
        graph = metrics.Graph(row["published"]["metrics"])
        names = [part.metric, *graph.leaves(part.metric)]
        if any(graph.items[name].aggregation and graph.items[name].aggregation.time != "禁止" for name in names):
            raise ValueError("该比较口径要求关账确认，当前未配置部门级关账")
    grants = [(use, row["columns"].get((table, field), set())) for table, field, use in fields]
    if not all(use in actions for use, actions in grants):
        raise PermissionError("当前账号缺少已发布组织字段所需的汇总或分组权限")
    # 仅使用选定部门，无论操作者是否拥有更宽的授权。过滤条件仍由底层绑定参数生成。
    narrowed = {
        **row,
        "_department_ids": frozenset((dept_id,)),
        "_department_map": {company_id: [(node.id, node.code) for node in roster]},
        "_partial_companies": frozenset((company_id,)),
    }
    return narrowed, all("export" in actions for _, actions in grants)
