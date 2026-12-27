"""一个应用可发布多个联合指标。各来源独立校验、只读汇总，按平台公司编码和期间对齐。"""

from dataclasses import dataclass, replace
from uuid import uuid4

import sqlalchemy as sa
from pydantic import Field

from app.gateway.applications import analysis, disclosure, joint_department, lineage, metrics, planner, service
from app.gateway.applications.contracts import Name, Strict
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.applications import app_sources, applications
from sinopharm.persistence.intelligence import joint_rules as rules
from sinopharm.persistence.organization.business import business_roles
from sinopharm.persistence.organization.role_scope import role_apps


class Part(Strict):
    label: Name
    app_id: Name
    source_id: Name
    metric: Name


class Definition(Strict):
    name: Name
    unit: str = Field("", max_length=30)
    aliases: str = Field("", max_length=300)
    formula: str = Field(min_length=1, max_length=500)
    roles: list[Name] = Field(min_length=1, max_length=128)
    parts: list[Part] = Field(min_length=2, max_length=8)
    revision: int = Field(0, ge=0)
    department_alignment: joint_department.Alignment | None = None


def signature(pub):
    from .lineage import projection

    return digest(projection(pub))


def published_stamp(row, *, identity_only=False):
    """只跟踪实际来源及已发布规则。选表清单、问题关键词、扫描时间和草稿不参与口径判断。"""
    config = row["config"]
    identity = {k: config.get(k) for k in ("connection", "host", "port", "username", "database", "db_schema", "url", "client_id", "path", "company_field", "company_map", "method", "group_field", "record_keys", "snapshot_field")}
    return digest([row["id"], row["kind"], row["enabled"], identity, row["published"].get("origin_version") if identity_only else signature(row["published"])])


def dependency_stamp(row, names):
    """同一来源的多个输入共同签名，覆盖各层公式引用的物理列及组织路径。"""
    graph = metrics.Graph(row["published"]["metrics"])
    contracts = [(name, lineage.signature_for(row["published"], name, include_scope=True, graph=graph)) for name in sorted(set(names))]
    if not contracts:
        raise ValueError("联合指标缺少来源输入")
    return "joint-v2:" + digest([row["app_id"], published_stamp(row, identity_only=True), disclosure.POLICY_VERSION, contracts])


def source_matches(live, row):
    """老审批沿用整源投影，只有再次发布时才采用依赖签名。"""
    if not row or not row["published"] or not row["enabled"]:
        return False
    expected = live.get("snapshots", {}).get(row["id"])
    if not isinstance(expected, str):
        return False
    try:
        if not expected.startswith("joint-v2:"):
            return expected == signature(row["published"])
        names = [p["metric"] for p in live["rule"]["parts"] if p["app_id"] == row["app_id"] and p["source_id"] == row["id"]]
        return expected == dependency_stamp(row, names)
    except (KeyError, TypeError, ValueError):
        # 下线、路径失效或指标缺失均暂停，不能跳过该输入继续计算。
        return False


def graph_for(body):
    refs = [dict(name=p.label, field=p.metric, table=p.source_id) for p in body.parts]
    metric = dict(name=body.name, aliases=body.aliases, formula=body.formula, unit=body.unit)
    graph = metrics.Graph([*refs, metric])
    if len(graph.leaves(body.name)) != len(body.parts) or len({p.source_id for p in body.parts}) < 2:
        raise ValueError("公式须引用全部输入，且至少选择两个不同的来源")
    return graph


async def options(db, aid, *, indexed=None):
    output = []
    stmt = (
        sa.select(app_sources.c.id, app_sources.c.name, app_sources.c.app_id, app_sources.c.published, app_sources.c.kind, app_sources.c.enabled, app_sources.c.config, applications.c.name.label("app_name"))
        .join(applications, applications.c.id == app_sources.c.app_id)
        .where(applications.c.enabled.is_(True), app_sources.c.enabled.is_(True))
    )
    for row in (await db.execute(stmt)).mappings():
        pub = row["published"] or {}
        if pub.get("metrics"):
            if indexed is not None:
                # 内部核验需要连接身份。选项响应只暴露原有的摘要。
                indexed[row["id"]] = row
            output.append(
                dict(
                    source_id=row["id"],
                    app_id=row["app_id"],
                    app=row["app_name"],
                    name=row["name"],
                    metrics=[{"name": m["name"], "unit": m.get("unit", ""), "aliases": m.get("aliases", "")} for m in pub["metrics"]],
                    signature=signature(pub),
                )
            )
    roles = await db.execute(sa.select(business_roles.c.id, business_roles.c.name).join(role_apps).where(role_apps.c.app_id == aid))
    return output, [dict(id=k, name=v) for k, v in roles]


async def listing(aid):
    from app.gateway.skill_studio.parallel import proposals

    async with database.require_session_factory()() as db:
        indexed = {}
        sources, roles = await options(db, aid, indexed=indexed)
        entries = []
        snapshots = {s["source_id"]: s["signature"] for s in sources}
        for r in (await db.execute(sa.select(rules).where(rules.c.app_id == aid).order_by(rules.c.name))).mappings():
            live = r["published"] or {}
            dependencies = {p["source_id"] for p in live.get("rule", {}).get("parts", [])}
            stale = dependencies != live.get("snapshots", {}).keys() or any(not source_matches(live, indexed.get(sid)) for sid in dependencies)
            entries.append(dict(id=r["id"], revision=r["revision"], draft=r["draft"], active=bool(live), changed=live.get("rule") != r["draft"], stale=stale))
        return dict(sources=sources, roles=roles, rules=entries, proposals=await proposals(db, aid, snapshots))


async def validate(db, aid, body, *, publishing=False):
    graph_for(body)
    indexed = {}
    sources, roles = await options(db, aid, indexed=indexed)
    if not set(body.roles) <= {r["id"] for r in roles}:
        raise ValueError("请选择所属应用的业务角色")
    snapshots = {}
    for part in body.parts:
        src = next((s for s in sources if s["app_id"] == part.app_id and s["source_id"] == part.source_id), None)
        if not src or not any(m["name"] == part.metric for m in src["metrics"]):
            raise ValueError("某个输入未发布或已停用，请核实来源与指标")
        snapshots[part.source_id] = src["signature"]
    if publishing:
        # 保存草稿和接收提案维持原证据，正式发布时才签署依赖版本。
        for sid in snapshots:
            snapshots[sid] = dependency_stamp(indexed[sid], [p.metric for p in body.parts if p.source_id == sid])
    return snapshots


async def save(aid, body, key=None, *, proposal=None):
    async with database.require_session_factory().begin() as db:
        snapshots = await validate(db, aid, body)
        if proposal:
            from app.gateway.skill_studio.parallel import consume

            # 关闭提案和建立待发草稿在同一事务内完成。
            await consume(db, aid, proposal, [item.model_dump() for item in body.parts], snapshots)
        values = dict(draft=body.model_dump(exclude={"revision"}, exclude_none=True), name=body.name)
        if key:
            update = rules.update().where(rules.c.id == key, rules.c.app_id == aid, rules.c.revision == body.revision)
            if not (await db.execute(update.values(**values, revision=body.revision + 1))).rowcount:
                service.conflict()
            version = body.revision + 1
        else:
            key = str(uuid4())
            await db.execute(rules.insert().values(id=key, app_id=aid, **values))
            version = 1
        await audit(db, "保存联合指标草稿", key, 应用=aid)
    return dict(id=key, revision=version)


async def publish(aid, key, revision, *, disable=False, remove=False):
    async with database.require_session_factory().begin() as db:
        await db.scalar(sa.select(applications.c.id).where(applications.c.id == aid).with_for_update())
        where = (rules.c.id == key) & (rules.c.app_id == aid) & (rules.c.revision == revision)
        r = (await db.execute(sa.select(rules).where(where))).mappings().first()
        if not r:
            service.conflict()
        if remove and r["published"]:
            raise ValueError("删除前请先停用联合指标")
        value = None
        if not disable and not remove:
            body = Definition.model_validate(r["draft"])
            snapshots = await validate(db, aid, body, publishing=True)
            existing = await db.scalars(sa.select(rules.c.published).where(rules.c.app_id == aid, rules.c.id != key))
            other = [item["rule"] for item in existing if item]
            for src in await db.scalars(sa.select(app_sources.c.published).where(app_sources.c.app_id == aid)):
                other.extend((src or {}).get("metrics", []))
            existing_terms = {term.casefold() for m in other for term in metrics.terms(metrics.Metric(name=m["name"], aliases=m.get("aliases", "")))}
            if existing_terms.intersection(term.casefold() for term in metrics.terms(body)):
                raise ValueError("联合指标名称或别名与已发布指标冲突")
            value = dict(rule=r["draft"], snapshots=snapshots, revision=revision + 1)
            if body.department_alignment:
                value["department_approval"] = await joint_department.approval(db, body, snapshots)
        op = rules.delete().where(where) if remove else rules.update().where(where).values(published=value, revision=revision + 1)
        if not (await db.execute(op)).rowcount:
            service.conflict()
        await audit(db, "删除联合指标" if remove else "停用联合指标" if disable else "发布联合指标", key, 应用=aid)
    return {"revision": revision + 1}


@dataclass
class JointPlan:
    rule: Definition
    inputs: list
    revision: int
    key: str

    @property
    def template(self):
        return self.inputs[0][2]

    @property
    def export(self):
        return all(p.export for _, _, p in self.inputs)


async def choose(db, uid, aid, text, policy):
    roles, scope, _ = policy
    candidates = []
    for item in (await db.execute(sa.select(rules).where(rules.c.app_id == aid, rules.c.published.is_not(None)))).mappings():
        live = item["published"]
        names, rest, score = planner.matches(text, [live["rule"]])
        if names:
            candidates.append((score, item, rest))
    if not candidates:
        return None
    best = max(s for s, _, _ in candidates)
    winners = [x for x in candidates if x[0] == best]
    if len(winners) != 1:
        return {"answer": "请一次指定一个明确的联合指标。"}
    _, item, rest = winners[0]
    return await resolve(db, uid, aid, policy, item, rest)


async def resolve(db, uid, aid, policy, item, rest="", *, period=None, group="", monthly=False, codes=None, department=None):
    from app.gateway.applications import runtime

    roles, scope, _ = policy
    definition = Definition.model_validate(item["published"]["rule"])
    denied = {"deny": "当前账号缺少联合分析角色、来源应用或底层数据权限。"}
    if not roles.intersection(definition.roles) or not scope:
        return denied
    policies = {aid: policy}
    checked = set()
    inputs = []
    common = None
    total = 0
    for part in definition.parts:
        if part.app_id not in policies:
            policies[part.app_id] = await runtime._policy(db, uid, part.app_id)
        access = policies[part.app_id]
        if not access or not access[0]:
            return denied
        row = next((s for s in access[2] if s["id"] == part.source_id), None)
        if not row or not row["permissions"] or not row["published"]:
            return denied
        if part.source_id not in checked:
            if not source_matches(item["published"], row):
                return {"answer": "来源口径已变化，联合指标暂停使用。请管理员复核后重新发布。"}
            checked.add(part.source_id)
        organization_export = True
        if period is not None:
            # 结构化调用固定指标与期间，按各应用当前授权解析同一公司范围。
            limited = {unit.id: unit.code for unit in access[1] if not codes or unit.code in codes}
            if codes and set(limited.values()) != set(codes):
                return denied
            row = {**row, "target_codes": sorted(codes or ())}
            if department:
                selected, code, roster = department
                if limited != {selected[0]: code}:
                    return denied
                row, organization_export = joint_department.authorized_scope(
                    row,
                    part,
                    selected,
                    code,
                    roster,
                    item["published"]["department_approval"]["sources"],
                    comparison=bool(period.comparison),
                    snapshot=item["published"]["snapshots"][part.source_id],
                )
            choice = await planner.authorized(
                db,
                uid,
                row,
                (part.metric,),
                period,
                limited,
                group=group,
                monthly=monthly,
                check_completeness=not department,
            )
        else:
            choice = await planner.choose(db, uid, rest + " " + part.metric, [row], access[1], runtime.resolve_companies, runtime._match)
        if not isinstance(choice, tuple):
            if choice and "answer" in choice:
                return choice
            return denied
        source, plan, limited = choice
        if not organization_export:
            plan = replace(plan, export=False)
        if plan.names != (part.metric,) or plan.group not in ("", "公司") or plan.threshold:
            return {"answer": "联合指标可按公司、月份及同比环比分析，请移除其他维度或条件。"}
        if common is not None and common != limited:
            return {"deny": "各来源可查询的公司范围不一致，未提供部分汇总。"}
        if inputs and (plan.period, plan.monthly, plan.group) != (inputs[0][2].period, inputs[0][2].monthly, inputs[0][2].group):
            return {"answer": "来源的统计期间或分组不一致。"}
        common = limited
        total += planner.read_count(plan, source)
        inputs.append((part, source, plan))
    if total > 96:
        return {"answer": "联合分析的读取次数超过上限，请减少期间或指标。"}
    head = dict(
        id=item["id"],
        name=definition.name,
        revision=item["revision"],
        published_revision=item["published"].get("revision"),
        target_codes=inputs[0][1]["target_codes"],
        columns={},
    )
    return head, JointPlan(definition, inputs, item["revision"], item["id"]), common


async def collect_joint(joint, scope, *, strict=False):
    graph = graph_for(joint.rule)
    inputs = {}
    # 同一来源的已授权指标合并到一个计划，共用只读连接或同一批接口响应。
    batches = {}
    for entry in joint.inputs:
        batches.setdefault(entry[0].source_id, []).append(entry)
    for batch in batches.values():
        part, row, first = batch[0]
        plan = replace(
            first,
            names=tuple(dict.fromkeys(p.metric for p, _, _ in batch)),
            dimensions={k: d for _, _, q in batch for k, d in q.dimensions.items()},
            required=tuple(dict.fromkeys(k for _, _, q in batch for k in q.required)),
        )
        async with database.require_session_factory()() as db:
            live = await service.source_row(db, part.app_id, part.source_id)
            if live["revision"] != row["revision"]:
                raise ValueError("来源发生变化")
        result = await analysis.collect({**row, "secret": live["secret"]}, plan, scope)
        for ref, _, _ in batch:
            inputs[ref.label] = result
    return combine_joint(joint, inputs, strict=strict, graph=graph)


def combine_joint(joint, inputs, *, strict=False, graph=None):
    """按已确认的输入标签对齐汇总值，工坊合读和常规联合分析使用相同的完整性校验。"""
    if graph is None:
        graph = graph_for(joint.rule)
    by_period = {}
    names = []
    for ref, row, _ in joint.inputs:
        names.append(row["name"])
        result = inputs[ref.label]
        for period, metrics_by_name in result.items():
            for key, value in metrics_by_name[ref.metric].items():
                by_period.setdefault(period, {}).setdefault(key, {})[ref.label] = value if value is not None and value.is_finite() else None
    name = joint.rule.name
    if strict and (not by_period or any(len(values) != len(joint.inputs) or None in values.values() for groups in by_period.values() for values in groups.values())):
        raise ValueError("联合来源缺少分组或对应期间的数据")
    merged = {period: {name: {key: graph.value(name, values) for key, values in groups.items()}} for period, groups in by_period.items()}
    source = dict(name="联合分析 · " + "、".join(dict.fromkeys(names)), published={"metrics": [m.model_dump() for m in graph.items.values()]})
    evidence = [p.period_evidence for _, _, p in joint.inputs if p.period_evidence]
    combined = []
    for part in zip(*evidence, strict=True):
        complete = all(item.complete for item in part)
        through = min((item.closed_through for item in part if item.closed_through), default=None) if complete else None
        combined.append(planner.Completeness("已关账" if complete else "部分来源完整性未确认", complete, through))
    return source, replace(joint.template, names=(name,), period_evidence=tuple(combined)), merged


async def run(joint, scope, measurement):
    source, plan, merged = await collect_joint(joint, scope)
    return analysis.render(source, plan, scope, merged, measurement)
