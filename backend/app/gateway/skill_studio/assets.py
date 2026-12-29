"""将审核后的逻辑资产编译成只读计划，全部步骤授权完成后才可以访问业务源。"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import analysis, catalog, closing, federation, lineage, metrics, periods, planner, query_budget, service
from app.gateway.operations import window
from app.gateway.organization.result_scope import current, digest
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.studio import assets

from .access import deny, log, policy, session
from .contracts import Step, Trial

logger = logging.getLogger(__name__)


def metadata_month():
    """只为核验目录和未指定月份的草稿编译单月计划，不作为关账或统计期间证据。"""
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")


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
        return joint_mapping(await joint(db, app, spec.joint_id))
    return source_mapping(await service.source_row(db, app, spec.source_id), spec)


def joint_mapping(row):
    if not row or not row["published"]:
        stale()
    rule = row["published"]["rule"]
    return {"joint_id": row["id"], "unit": rule["unit"], "signature": digest(row["published"])}


def source_mapping(row, spec):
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
        _, edges = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
        for label in spec.groups:
            try:
                dimension = planner.dimension(pub, [metric.table, *(e["right"] for e in edges)], label)
            except ValueError as exc:
                raise HTTPException(422, "分组字段不存在或不唯一。") from exc
            if dimension and (dimension[1] == spec.person_key or pub["tables"][dimension[0]]["fields"][dimension[1]].get("sensitive")):
                raise HTTPException(422, "敏感字段和人员键不得用作分组标签。")
            if dimension and (dimension[1].lower() in {"psncode", "psnname", "email", "phone", "record_id", "employee_id", "deptname", "department_name"} or (system and metric.table == "payroll_records")):
                raise HTTPException(422, "不允许个人标识、部门重名标签或薪酬明细分组。请使用稳定组织编码。")
    return {
        "groups": spec.groups,
        "person_key": spec.person_key,
        "source_id": spec.source_id,
        "metric": spec.metric,
        "unit": graph.items[spec.metric].unit,
        "signature": lineage.signature_for(pub, spec.metric, spec.person_key, spec.groups),
        "contract": federation.published_stamp(row, identity_only=True),
    }


def matches_source(ref, row):
    """既有资产不改快照。来源重建会更换发布标识，无法证明来自同一来源时要求复核。"""
    published = row["published"] or {}
    if "groups" in ref:
        try:
            if ref["source_id"] != row["id"] or ref["signature"] != lineage.signature_for(published, ref["metric"], ref.get("person_key"), ref["groups"]):
                return False
            return ref.get("contract") == federation.published_stamp(row, identity_only=True) if "contract" in ref else bool(published.get("origin_version")) or ref.get("revision") == row["revision"]
        except (ValueError, KeyError):
            return False
    if ref["source_id"] != row["id"] or ref["signature"] != federation.signature(published):
        return False
    if "contract" in ref:
        return ref["contract"] == federation.published_stamp(row)
    return bool(published.get("origin_version")) or ref.get("revision") == row["revision"]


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


async def sync_published(uid, app, *, include_stale=True):
    """批量同步本应用已发布但未登记（或口径已变更失效）的指标为工坊资产。"""
    from app.gateway.dispatching.runtime import source_kind
    from sinopharm.persistence.applications import app_sources

    from .contracts import Asset

    created = []
    updated = []
    skipped = []
    async with session().begin() as db:
        columns = [c for c in app_sources.c if c.name not in ("secret", "draft")]
        sources = {}
        for row in (await db.execute(sa.select(*columns).where(app_sources.c.app_id == app, app_sources.c.enabled.is_(True)))).mappings():
            if row["published"] and source_kind(row) in ("database", "api") and catalog.fresh_enough(row):
                sources[row["id"]] = dict(row)
        joints = {}
        for row in (await db.execute(sa.select(joint_rules).where(joint_rules.c.app_id == app, joint_rules.c.published.is_not(None)))).mappings():
            joints[row["id"]] = dict(row)

        existing_rows = list((await db.execute(sa.select(assets).where(assets.c.app_id == app).order_by(assets.c.version.desc()))).mappings())
        latest_by_source_metric = {}
        latest_by_joint = {}
        for row in existing_rows:
            meta = row["mapping"]
            if "joint_id" in meta:
                latest_by_joint.setdefault(meta["joint_id"], row)
            elif meta.get("source_id") and meta.get("metric"):
                latest_by_source_metric.setdefault((meta["source_id"], meta["metric"]), row)

        # 1. 同步单源已发布指标
        for sid, row in sources.items():
            pub = row["published"]
            is_system_hr = (row.get("config") or {}).get("connection") == "system-hr"
            for item in pub.get("metrics", []):
                mname = item.get("name", "")
                if not mname:
                    continue
                prior = latest_by_source_metric.get((sid, mname))
                if prior:
                    if matches_source(prior["mapping"], row):
                        continue
                    if not include_stale:
                        continue
                    # 失效资产自动按原定义升版（单位不变时）
                    try:
                        spec = Asset.model_validate(
                            {
                                **prior["definition"],
                                "source_id": sid,
                                "metric": mname,
                                "person_key": prior["mapping"].get("person_key"),
                            }
                        )
                        data = source_mapping(row, spec)
                        if prior["mapping"]["unit"] != data["unit"]:
                            skipped.append({"name": mname, "reason": "单位变更需手工登记新资产"})
                            continue
                        next_ver = prior["version"] + 1
                        values = dict(
                            asset_id=prior["asset_id"],
                            version=next_ver,
                            app_id=app,
                            definition=spec.model_dump(exclude={"source_id", "joint_id", "metric", "person_key"}),
                            mapping=data,
                            signature=digest(data),
                            author=uid,
                        )
                        await db.execute(assets.insert().values(**values))
                        updated.append({"id": prior["asset_id"], "name": mname, "version": next_ver})
                    except Exception as exc:
                        skipped.append({"name": mname, "reason": getattr(exc, "detail", str(exc))[:120]})
                    continue

                # 未登记指标：自动推断安全默认配置
                meaning = (item.get("definition") or "").strip()
                if len(meaning) < 2:
                    meaning = f"{row['name']} · {mname}"[:400]
                is_payroll = is_system_hr and item.get("table") == "payroll_records"
                default_groups = [] if is_payroll else ["公司"]
                min_people = 5 if is_payroll else 1
                try:
                    spec = Asset.model_validate(
                        {
                            "name": mname[:80],
                            "meaning": meaning[:400],
                            "groups": default_groups,
                            "minimum_people": min_people,
                            "allow_export": False,
                            "source_id": sid,
                            "metric": mname,
                        }
                    )
                    try:
                        data = source_mapping(row, spec)
                    except HTTPException:
                        spec = spec.model_copy(update={"groups": []})
                        data = source_mapping(row, spec)
                    key = str(uuid4())
                    values = dict(
                        asset_id=key,
                        version=1,
                        app_id=app,
                        definition=spec.model_dump(exclude={"source_id", "joint_id", "metric", "person_key"}),
                        mapping=data,
                        signature=digest(data),
                        author=uid,
                    )
                    await db.execute(assets.insert().values(**values))
                    created.append({"id": key, "name": mname, "version": 1})
                except Exception as exc:
                    skipped.append({"name": mname, "reason": getattr(exc, "detail", str(exc))[:120]})

        # 2. 同步跨源联合指标
        for jid, row in joints.items():
            core = row["published"]["rule"]
            jname = core.get("name", "")
            if not jname:
                continue
            data = joint_mapping(row)
            prior = latest_by_joint.get(jid)
            if prior:
                if prior["mapping"] == data:
                    continue
                if not include_stale or prior["mapping"]["unit"] != data["unit"]:
                    skipped.append({"name": jname, "reason": "联合指标单位变化或未启用失效升级"})
                    continue
                next_ver = prior["version"] + 1
                values = dict(
                    asset_id=prior["asset_id"],
                    version=next_ver,
                    app_id=app,
                    definition=prior["definition"],
                    mapping=data,
                    signature=digest(data),
                    author=uid,
                )
                await db.execute(assets.insert().values(**values))
                updated.append({"id": prior["asset_id"], "name": jname, "version": next_ver})
                continue
            try:
                spec = Asset.model_validate(
                    {
                        "name": jname[:80],
                        "meaning": f"跨源联合指标 · {jname}"[:400],
                        "groups": ["公司"],
                        "minimum_people": 1,
                        "allow_export": False,
                        "joint_id": jid,
                    }
                )
                key = str(uuid4())
                values = dict(
                    asset_id=key,
                    version=1,
                    app_id=app,
                    definition=spec.model_dump(exclude={"source_id", "joint_id", "metric", "person_key"}),
                    mapping=data,
                    signature=digest(data),
                    author=uid,
                )
                await db.execute(assets.insert().values(**values))
                created.append({"id": key, "name": jname, "version": 1})
            except Exception as exc:
                skipped.append({"name": jname, "reason": getattr(exc, "detail", str(exc))[:120]})

        await log(db, uid, app, "sync_assets", app, created=len(created), updated=len(updated), skipped=len(skipped))
    return {"created": created, "updated": updated, "skipped": len(skipped), "skipped_reasons": skipped[:20]}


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
    return await _compile_row(db, uid, app, access, step, trial, row)


async def _compile_row(db, uid, app, access, step, trial, row):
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
        if not matches_source(ref, source):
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
    from .compute import additive, windows

    months, prior = windows(trial)
    for plan in plans:
        step = plan.step
        if step.diagnostics and (step.ranking or not additive(plan)):
            raise HTTPException(422, "统计偏离与净变化贡献仅支持未截断的公司分组合计。")
        if step.distribution and not additive(plan):
            raise HTTPException(422, "仅支持按公司分组、未受抑制的合计指标。")
        if step.ranking and not step.group:
            raise HTTPException(422, "需要先选择排名维度。")
        if step.factor_asset:
            factor = next((x for x in plans if x.step.asset_id == step.factor_asset), None)
            if not factor or factor is plan or factor.step.group != step.group or factor.scope != plan.scope or factor.joint or plan.joint or factor.row["id"] != plan.row["id"] or factor.step.ranking or step.ranking:
                raise HTTPException(422, "分解需要同来源、同分组的独立数量指标，不能与截断排名混用。")
    if reads * len(set(months) | set(prior.values())) > 96:
        raise HTTPException(422, "读取步骤过多，请拆分技能。")
    scope_inputs = [uid, await current(db, uid, app), [(p.signature, [federation.published_stamp(s) for s in p.sources]) for p in plans]]
    closing_epochs = await closing.studio_epochs(db, {source["id"] for plan in plans for source in plan.sources})
    if closing_epochs:
        scope_inputs.append(closing_epochs)
    return plans, digest(scope_inputs)


async def listing(db, uid, app):
    access = await policy(db, uid, app)
    rows = (await db.execute(sa.select(assets).where(assets.c.app_id == app, assets.c.enabled.is_(True)).order_by(assets.c.version.desc()))).mappings().all()
    trial = Trial(month=metadata_month())
    output = []
    for row in rows:
        item = public(row)
        groups = []
        for group in ["", *item["groups"]]:
            try:
                # 本次目录查询已限定应用和启用状态，复用该行；实际执行仍从指定版本重新编译。
                await _compile_row(db, uid, app, access, Step(asset_id=item["id"], version=item["version"], group=group), trial, row)
            except (HTTPException, PermissionError, ValueError, KeyError):
                if not group:
                    break
            else:
                if group:
                    groups.append(group)
        else:
            output.append({**item, "groups": groups})
    return output


def _rows(plan, result):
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


async def _live(db, row):
    live = await service.source_row(db, row["app_id"], row["id"])
    check_source(live)
    if live["revision"] != row["revision"] or federation.published_stamp(live) != federation.published_stamp(row):
        stale()
    return live


def _versions(plans):
    return sorted({(r["id"], r["revision"]) for p in plans for r in p.sources})


@dataclass
class _Operand:
    part: planner.Plan
    protection: tuple[int, str | None]
    inputs: dict
    label: str | None
    key: tuple[str, str]
    plan: Read


async def extract_all(snapshots):
    """只在本次已逐月授权的技能运行中合批。业务数据与凭据不跨调用复用。"""
    raw, batches = {}, {}
    async with session()() as db:
        for month, plans in snapshots.items():
            start = int(month.replace("-", ""))
            for plan in plans:
                key = month, plan.info["id"]
                closed = plan.info["closed_through"]
                if (closed and month > closed) or not await closing.studio_closed(db, plan.sources, plan.scope.values(), start):
                    raw[key] = [("", "pending", None)]
                    continue
                inputs = {}
                operands = plan.plan.inputs if plan.joint else [(None, plan.row, plan.plan)]
                for ref, source, part in operands:
                    if part.period.start != start:
                        stale()
                    identity = source["app_id"], source["id"]
                    row, scope, entries = batches.setdefault(identity, (source, plan.scope, []))
                    # 已发布摘要不含草稿版本。也要核对读取版本以及逐期计算出的表、列和部门权限。
                    fields = ("revision", "kind", "config", "published", "permissions", "columns", "_department_ids", "_department_map", "_partial_companies", "target_codes")
                    if scope != plan.scope or any(row.get(field) != source.get(field) for field in fields):
                        stale()
                    protection = source.get("minimum_people", 1), source.get("studio_person_key")
                    entries.append(_Operand(part, protection, inputs, ref.label if ref else None, key, plan))
    count = len(raw)
    for row, scope, entries in batches.values():
        async with session()() as db:
            live = await _live(db, row)
        results = await analysis.collect_batch({**row, "secret": live["secret"]}, [e.part for e in entries], scope, policies=[e.protection for e in entries])
        for entry, result in zip(entries, results, strict=True):
            plan, inputs = entry.plan, entry.inputs
            inputs[entry.label] = result
            if plan.joint:
                if len(inputs) < len(plan.plan.inputs):
                    continue
                result = federation.combine_joint(plan.plan, inputs, strict=True)[2]
            rows = _rows(plan, result)
            count += len(rows)
            if count > 2000:
                raise HTTPException(422, "读取结果超过两千格，请缩小范围。")
            raw[entry.key] = rows
            inputs.clear()
    # 在最后一个来源读完后复查全部版本，防止跨源期间首个来源已经变更。
    async with session()() as db:
        for row, _, _ in batches.values():
            await _live(db, row)
    return raw


async def extract(plan, month):
    raw = await extract_all({month: [plan]})
    return raw[month, plan.info["id"]]


async def check_report_periods(db, app, body, months, synthetic):
    if synthetic or not body.references:
        return
    from .delivery import check_references, directory

    approved = await directory(db, app)
    for month in months:
        check_references(approved, body, month)


async def run(uid, app, body, trial, *, export=False):
    async with session()() as db:
        plans, stamp = await prepare(db, uid, app, body.steps, trial)
    synthetic = trial.mode == "synthetic"
    allowed = not synthetic and all(p.plan.export and p.info["allow_export"] for p in plans)
    if export and not allowed:
        deny()
    from .charts import specs
    from .compute import build, windows
    from .delivery import citations

    months, prior = windows(trial)
    all_months = list(dict.fromkeys([*months, *prior.values()]))
    versions = _versions(plans)
    snapshots = {}
    raw = {}
    # 当期制度覆盖主报告的每个月。比较基期也需要逐月核对数据权限与指标口径。
    async with session()() as db:
        await check_report_periods(db, app, body, months, synthetic)
        for key in all_months:
            selected, version = await prepare(db, uid, app, body.steps, Trial(month=key, companies=trial.companies))
            if version != stamp:
                deny()
            if _versions(selected) != versions:
                stale()
            snapshots[key] = selected
    references = await citations(uid, app, body, trial, set(plans[0].scope.values()))
    try:
        async with asyncio.timeout(30) as deadline:
            with window.query(deadline), query_budget.measure_reads() as measured:
                if synthetic:
                    for key, selected in snapshots.items():
                        for idx, p in enumerate(selected, 1):
                            size = 2 if p.step.group and trial.perspective == "group" else 1
                            raw[key, p.info["id"]] = [] if trial.perspective == "denied" else [(f"示例组{i + 1}" if p.step.group else "", "sample", str(12 + idx + i)) for i in range(size)]
                else:
                    start = monotonic()
                    try:
                        if len(all_months) == len(plans) == 1:
                            plan = snapshots[trial.month][0]
                            raw[trial.month, plan.info["id"]] = await extract(plan, trial.month)
                        else:
                            raw = await extract_all(snapshots)
                    finally:
                        logger.info("技能取数 versions=%s requests=%d elapsed_ms=%d request_p95_ms=%.2f", versions, measured.requests, round((monotonic() - start) * 1000), measured.p95_ms)
                if sum(map(len, raw.values())) > 2000:
                    raise HTTPException(422, "读取结果超过两千格，请缩小范围。")
        cells = build(plans, trial, raw)
        from .delivery import signals

        signals(body, cells, references)
        charts = specs(body, cells)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "来源不完整、不可用或口径不一致，未交付部分结果。") from exc
    async with session()() as db:
        await check_report_periods(db, app, body, months, synthetic)
        final, version = await prepare(db, uid, app, body.steps, trial)
        if version != stamp:
            deny()
        if _versions(final) != versions:
            stale()
    proof = digest([stamp, body.model_dump(), trial.model_dump(), cells, references, charts])
    return dict(
        cells=cells,
        charts=charts,
        status="partial_available" if any(c["state"] == "value" for c in cells) and any(c["state"] != "value" for c in cells) else "complete" if cells and all(c["state"] == "value" for c in cells) else "no_values",
        citations=references,
        proof=proof,
        scope=stamp,
        export_allowed=allowed,
        mode=trial.mode,
        required_balance=[p.info["id"] for p in plans if p.info.get("require_balance")],
        companies=sorted(plans[0].scope.values()) if not synthetic else [],
    )
