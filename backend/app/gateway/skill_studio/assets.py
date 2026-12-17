"""将审核后的逻辑资产编译成只读计划，全部步骤授权完成后才可以访问业务源。"""

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import analysis, catalog, federation, metrics, periods, planner, service
from app.gateway.operations import window
from app.gateway.organization.result_scope import current, digest
from deerflow.persistence.intelligence import joint_rules
from deerflow.persistence.studio import assets

from .access import deny, log, policy, session
from .contracts import Step, Trial


def stale():
    raise HTTPException(409, "资产或数据源口径已变更，请复核映射并重新试跑。")


def check_source(row):
    from app.gateway.dispatching.runtime import source_kind

    if not row or not row["published"] or not row["enabled"] or source_kind(row) not in ("database", "api") or not catalog.fresh_enough(row):
        stale()


async def joint(db, app, key):
    row = (await db.execute(sa.select(joint_rules).where(joint_rules.c.app_id == app, joint_rules.c.id == key))).mappings().first()
    if not row or not row["published"]:
        stale()
    return row


async def mapping(db, app, spec):
    if spec.joint_id:
        row = await joint(db, app, spec.joint_id)
        rule = row["published"]["rule"]
        return {"joint_id": row["id"], "unit": rule["unit"], "signature": digest(row["published"])}
    row = await service.source_row(db, app, spec.source_id)
    check_source(row)
    pub = row["published"]
    graph = metrics.Graph(pub.get("metrics", []))
    if spec.metric not in graph.items:
        stale()
    for leaf in graph.leaves(spec.metric):
        metric = graph.items[leaf]
        if not metric.time_key:
            raise HTTPException(422, "当前工坊仅开放有明确期间字段的指标。")
        system = row["config"].get("connection") == "system-hr"
        fields = pub["tables"][metric.table]["fields"]
        if spec.person_key and (system or not fields.get(spec.person_key, {}).get("enabled")):
            raise HTTPException(422, "请指定经过审核并启用的人员键。系统人力表使用内置人员键。")
        if spec.minimum_people > 1 and not spec.person_key and not (system and metric.table in ("personnel_records", "payroll_records")):
            raise HTTPException(422, "来源没有受信任的人员去重键，不能以行数替代人数。")
        _, edges = catalog.scope_path(pub["tables"], pub["relations"], metric.table)
        for label in spec.groups:
            try:
                dimension = planner.dimension(pub, [metric.table, *(e["right"] for e in edges)], label)
            except ValueError as exc:
                raise HTTPException(422, "分组字段不存在或不唯一。") from exc
            if dimension and (dimension[1] == spec.person_key or pub["tables"][dimension[0]]["fields"][dimension[1]].get("sensitive")):
                raise HTTPException(422, "敏感字段和人员键不得用作分组标签。")
            if dimension and (dimension[1].lower() in {"psncode", "psnname", "email", "phone", "record_id", "employee_id", "deptname", "department_name"} or (system and metric.table == "payroll_records")):
                raise HTTPException(422, "不允许个人标识、部门重名标签或薪酬明细分组。请使用稳定组织编码。")
    return {"person_key": spec.person_key, "source_id": spec.source_id, "metric": spec.metric, "unit": graph.items[spec.metric].unit, "signature": federation.signature(pub), "revision": row["revision"]}


async def register(uid, app, spec, asset_id=None, expected=0):
    async with session().begin() as db:
        data = await mapping(db, app, spec)
        key = asset_id or str(uuid4())
        latest = await db.scalar(sa.select(sa.func.max(assets.c.version)).where(assets.c.app_id == app, assets.c.asset_id == key))
        if latest:
            prior = await db.scalar(sa.select(assets.c.mapping).where(assets.c.asset_id == key, assets.c.version == latest, assets.c.app_id == app))
            if prior["unit"] != data["unit"]:
                raise HTTPException(409, "单位变化请登记新资产，不能沿用旧编号。")
        if (latest or 0) != expected or (asset_id and not latest):
            stale()
        values = dict(asset_id=key, version=expected + 1, app_id=app, definition=spec.model_dump(exclude={"source_id", "joint_id", "metric", "person_key"}), mapping=data, signature=digest(data), author=uid)
        await db.execute(assets.insert().values(**values))
        await log(db, uid, app, "register", key, version=expected + 1)
        return public(values)


def public(row):
    return {**row["definition"], "id": row["asset_id"], "version": row["version"], "unit": row["mapping"]["unit"], "enabled": row.get("enabled", True)}


async def toggle(uid, app, key, version, enabled):
    async with session().begin() as db:
        r = await db.execute(assets.update().where(assets.c.app_id == app, assets.c.asset_id == key, assets.c.version == version).values(enabled=enabled))
        if not r.rowcount:
            stale()
        await log(db, uid, app, "enable" if enabled else "disable", key, version=version)


@dataclass
class Read:
    info: dict
    signature: str
    row: dict
    plan: object
    scope: dict
    step: Step
    joint: bool

    @property
    def sources(self):
        return [r for _, r, _ in self.plan.inputs] if self.joint else [self.row]


async def compile_step(db, uid, app, access, step, trial):
    row = (await db.execute(sa.select(assets).where(assets.c.app_id == app, assets.c.asset_id == step.asset_id, assets.c.version == step.version, assets.c.enabled.is_(True)))).mappings().first()
    if not row:
        deny()
    info = public(row)
    ref = row["mapping"]
    if step.group and step.group not in info["groups"]:
        deny()
    codes = set(trial.companies)
    scope = {u.id: u.code for u in access[1] if not codes or u.code in codes}
    if not scope or len(set(scope.values())) != len(scope) or (codes and codes != set(scope.values())):
        deny()
    period = periods.parse(trial.month.replace("-", ""))
    if "joint_id" in ref:
        rule = await joint(db, app, ref["joint_id"])
        if digest(rule["published"]) != ref["signature"]:
            stale()
        choice = await federation.resolve(db, uid, app, access, rule, period=period, group=step.group, codes=codes)
    else:
        source = next((s for s in access[2] if s["id"] == ref["source_id"]), None)
        if not source:
            deny()
        if ref["signature"] != federation.signature(source["published"]) or ref["revision"] != source["revision"]:
            stale()
        source = {**source, "target_codes": sorted(codes), "minimum_people": info["minimum_people"], "studio_person_key": ref.get("person_key")}
        choice = await planner.authorized(db, uid, source, (ref["metric"],), period, scope, group=step.group)
    if not isinstance(choice, tuple) or choice[2] != scope:
        deny()
    plan = Read(info, row["signature"], *choice, step, "joint_id" in ref)
    operands = plan.plan.inputs if plan.joint else [(None, plan.row, plan.plan)]
    for _, source, part in operands:
        check_source(source)
        graph = metrics.Graph(source["published"]["metrics"])
        for leaf in part.required:
            metric = graph.items[leaf]
            fields = source["published"]["tables"][metric.table]["fields"]
            person = source.get("studio_person_key")
            if person:
                if "aggregate" not in source["columns"].get((metric.table, person), set()):
                    deny()
            elif source["config"].get("connection") != "system-hr":
                used = [metric.field, metric.time_key, *(f.field for f in metric.filters)]
                if any(fields[k].get("minimum", 1) > 1 or fields[k].get("sensitive") for k in used if k):
                    deny()
    return plan


async def prepare(db, uid, app, steps, trial):
    access = await policy(db, uid, app)
    try:
        plans = [await compile_step(db, uid, app, access, s, trial) for s in steps]
    except PermissionError:
        deny()
    except (ValueError, KeyError):
        stale()
    # 禁止用同一物理指标的别名同时请求汇总和分组。
    seen = {}
    reads = 0
    for plan in plans:
        operands = plan.plan.inputs if plan.joint else [(None, plan.row, plan.plan)]
        for _, row, part in operands:
            reads += len(part.required)
            for ref in part.required:
                # 相同字段可发布成不同名称，按真实操作数核对粒度，禁止靠改名绕开。
                metric = metrics.Graph(row["published"]["metrics"]).items[ref]
                k = (row["id"], metric.table, metric.field, metric.operation)
                if seen.setdefault(k, part.group) != part.group:
                    deny()
    if reads > 96:
        raise HTTPException(422, "读取步骤过多，请拆分技能。")
    scope = digest([uid, await current(db, uid, app), [(p.signature, [(s["id"], s["revision"]) for s in p.sources]) for p in plans]])
    return plans, scope


async def listing(db, uid, app):
    access = await policy(db, uid, app)
    rows = (await db.execute(sa.select(assets).where(assets.c.app_id == app, assets.c.enabled.is_(True)).order_by(assets.c.version.desc()))).mappings().all()
    output = []
    for row in rows:
        item = public(row)
        groups = []
        for group in ["", *item["groups"]]:
            try:
                await compile_step(db, uid, app, access, Step(asset_id=item["id"], version=item["version"], group=group), Trial(month="2026-01"))
            except (HTTPException, PermissionError, ValueError, KeyError):
                if not group:
                    break
            else:
                if group:
                    groups.append(group)
        else:
            output.append({**item, "groups": groups})
    return output


async def extract(plan, month):
    if plan.info["closed_through"] and month > plan.info["closed_through"]:
        return [("", "pending", None)]
    if plan.joint:
        _, _, result = await federation.collect_joint(plan.plan, plan.scope, strict=True)
    else:
        async with session()() as db:
            live = await service.source_row(db, plan.row["app_id"], plan.row["id"])
            if live["revision"] != plan.row["revision"]:
                stale()
        result = await analysis.collect({**plan.row, "secret": live["secret"]}, plan.plan, plan.scope)
    values = next(iter(next(iter(result.values())).values()))
    rows = []
    for group, value in sorted(values.items(), key=lambda item: str(item[0])):
        if value is None:
            rows.append((group, "undefined" if plan.joint else "unavailable", None))
        else:
            # 不用浮点数中转金额。真实零和不可计算严格分离。
            number = format(Decimal(value), "f")
            rows.append((group, "value", number.rstrip("0").rstrip(".") if "." in number else number))
    return rows or [("", "unavailable", None)]


async def run(uid, app, body, trial, *, export=False):
    async with session()() as db:
        plans, stamp = await prepare(db, uid, app, body.steps, trial)
    synthetic = trial.mode == "synthetic"
    allowed = not synthetic and all(p.plan.export and p.info["allow_export"] for p in plans)
    if export and not allowed:
        deny()
    from .delivery import citations

    references = await citations(uid, app, body, trial, set(plans[0].scope.values()))
    cells = []
    try:
        async with asyncio.timeout(30) as deadline:
            with window.query(deadline):
                for idx, p in enumerate(plans, 1):
                    if synthetic:
                        count = 2 if p.step.group and trial.perspective == "group" else 1
                        rows = [] if trial.perspective == "denied" else [(f"示例组{i + 1}" if p.step.group else "", "sample", str(12 + idx + i)) for i in range(count)]
                    else:
                        rows = await extract(p, trial.month)
                    for n, (key, state, value) in enumerate(rows, 1):
                        cells.append(
                            dict(id=f"s{idx}.{n}", asset_id=p.info["id"], version=p.info["version"], label=p.info["name"], period=trial.month, dimension=p.step.group, group=str(key or ""), unit=p.info["unit"], state=state, value=value)
                        )
                    if len(cells) > 2000:
                        raise HTTPException(422, "结果超过两千个单元格，请缩小范围。")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "来源不完整、不可用或口径不一致，未交付部分结果。") from exc
    async with session()() as db:
        if not synthetic:
            from .delivery import check

            await check(db, app, body, trial.month)
        if (await prepare(db, uid, app, body.steps, trial))[1] != stamp:
            deny()
    proof = digest([stamp, body.model_dump(), trial.model_dump(), cells, references])
    return dict(cells=cells, citations=references, proof=proof, scope=stamp, export_allowed=allowed, mode=trial.mode, companies=sorted(plans[0].scope.values()) if not synthetic else [])
