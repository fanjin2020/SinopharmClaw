"""先校验应用及角色，再按当前智能体的发布目录选择来源。业务数据不能跨应用兜底。"""

import asyncio
import re

import sqlalchemy as sa

from app.gateway.applications import analysis, catalog, execute, experiences, federation, periods, planner
from app.gateway.data_sources import database
from app.gateway.data_sources.payroll import business_access
from deerflow.persistence.applications import app_sources, applications, member_apps
from deerflow.persistence.governance import fields as field_grants
from deerflow.persistence.organization.access import department_ids
from deerflow.persistence.organization.business import business_roles
from deerflow.persistence.organization.employment import employment_ok
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.organization.role_scope import assigned_roles, role_apps, role_resources

NO_APP = "当前账号或智能体没有该应用的使用权限。"
NO_ROLE = "当前账号没有该业务的角色权限。"
SALARY = re.compile(r"工资|薪资|年终奖|实发|应发|薪酬|公积金|五险二金")
GENERAL = re.compile(r"不查|无需查询|不要查|不用查|(?:什么是|如何|怎么|解释|模板|翻译|改写|原理|公式|口径|定义)")
LIMITED = re.compile(r"去年|今年|上月|上个|本月|本年|今年|昨天|昨日|今天|近\d|\d{4}年|\d+月|\d{6}|季度|同比|环比|高于|低于|大于|小于|等于|超过|只看|仅看|[<>=]")


async def _policy(db, uid, aid):
    if not aid or not await db.scalar(sa.select(employment_ok(uid))) or not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
        return None
    roles = set(await db.scalars(assigned_roles(uid, aid)))
    # 法人列表只用于解析用户指定的公司。精确部门集合随本次策略传入各取数入口，不能由请求覆盖。
    permitted = department_ids(uid).cte()
    selected = sa.select(Unit.company_id).where(Unit.id.in_(sa.select(permitted.c.id)))
    scope = list((await db.execute(sa.select(Unit.id, Unit.code, Unit.name).where(Unit.id.in_(selected)))).all())
    nodes = frozenset(await db.scalars(sa.select(permitted.c.id)))
    missing = sa.select(Unit.company_id).where(Unit.kind == "department", Unit.company_id.in_(selected), Unit.id.not_in(sa.select(permitted.c.id)))
    partial = frozenset(await db.scalars(missing.distinct()))
    department_map = {}
    for company_id, unit_id, code in await db.execute(sa.select(Unit.company_id, Unit.id, Unit.code).where(Unit.company_id.in_(partial), Unit.kind == "department")):
        department_map.setdefault(company_id, []).append((unit_id, code))
    sources = (await db.execute(sa.select(*(c for c in app_sources.c if c.name not in ("draft", "secret"))).where(app_sources.c.app_id == aid, app_sources.c.enabled.is_(True)))).mappings().all()
    # 权限独立存放，连接的配置和字典均不参与授权。所有多跳关联表逐一检查。
    r = role_resources.c
    permissions = {}
    for sid, key in await db.execute(sa.select(r.source_id, r.table_key).where(r.role_id.in_(roles))):
        permissions.setdefault(sid, set()).add(key)
    available = {}
    for sid, table, granted in await db.execute(sa.select(field_grants.c.source_id, field_grants.c.table_key, field_grants.c.permissions).where(field_grants.c.role_id.in_(roles))):
        for name, actions in granted.items():
            available.setdefault(sid, {}).setdefault((table, name), set()).update(actions)
    return roles, scope, [{**row, "_department_ids": nodes, "_department_map": department_map, "_partial_companies": partial, "permissions": permissions.get(row["id"], set()), "columns": available.get(row["id"], {})} for row in sources]


def _visible(row, roles):
    if not roles:
        return False
    if row["kind"] == "database" or (row["kind"] == "api" and (row["published"] or row["config"].get("require_dictionary"))):
        return bool(row["config"].get("builtin_hr") or row["permissions"])
    return "" in row["permissions"]


async def hr_sources(uid, aid):
    """模型即使选择工具也必须重新检查应用角色和当前可用连接。"""
    async with database.require_session_factory()() as db:
        policy = await _policy(db, uid, aid)
        if not policy:
            return []
        roles, scope, sources = policy
        if not scope:
            return []
        return list(dict.fromkeys(r["config"]["connection"] for r in sources if r["config"].get("builtin_hr") and _visible(r, roles)))


def _match(text, names):
    def contains(term):
        if term.isascii() and term.replace("_", "").isalnum():
            return re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text, re.I)
        return term.lower() in text.lower()

    return max((len(k) for k in names if k and contains(k)), default=0)


def _fields(row, text):
    results = []
    for name, table in (row["published"] or {}).get("tables", {}).items():
        if not table["enabled"]:
            continue
        hits = {}
        for col, field in table["fields"].items():
            if not field["enabled"]:
                continue
            terms = [field["label"], col, *re.split(r"[,，、;；\s]+", field["aliases"])]
            score = _match(text, terms)
            if score:
                hits[col] = score
        if not hits:
            continue
        op = execute.operation(text)
        if len(hits) > 1 and op not in {"计数", "分布"}:
            numbers = [k for k in hits if table["fields"][k]["numeric"]]
            if len(numbers) == 1 and len(hits) == 2:
                value = numbers[0]
                results.append((name, value, next(k for k in hits if k != value), sum(hits.values())))
                continue
        for key, score in hits.items():
            results.append((name, key, None, score))
    return results


async def resolve_companies(db, text, scope):
    """只按组织主数据中的完整名称、正式简称或编码匹配。重名、部分越权都不返回部分合计。"""
    from deerflow.persistence.organization.details import company_details

    if re.search(r"\d{5,}\s*(?:元|万|人|笔|单)|(?:工号|员工编码|单号)\s*\d+", text):
        return {"answer": "请指定公司和可用的筛选字段，不能将金额或单号作为公司编码。"}
    permitted = {uid: code for uid, code, _ in scope}
    names = {}
    query = (
        sa.select(Unit.id, Unit.code, Unit.name, company_details.c.descrshort, company_details.c.company, company_details.c.sp_ifc_field02)
        .outerjoin(company_details, company_details.c.unit_id == Unit.id)
        .where(Unit.kind == "company", Unit.active.is_(True))
    )
    for uid, code, name, alias, short, credit in await db.execute(query):
        for term in (code, name, alias, short, credit):
            if term and term in text and (len(term) > 1 or term == code):
                names.setdefault(term, set()).add(uid)
    remaining = text
    selected = set()
    for term in sorted(names, key=len, reverse=True):
        pattern = re.escape(term)
        if term.isascii():
            pattern = r"(?<![A-Za-z0-9])" + pattern + r"(?![A-Za-z0-9])"
        remaining, hits = re.subn(pattern, " ", remaining)
        if not hits:
            continue
        if len(names[term]) != 1:
            return {"answer": "公司名称或简称不唯一，请单独使用公司编码。"}
        selected.update(names[term])
    if selected - set(permitted) or re.search(r"(?<![A-Za-z0-9])\d{5,}(?![A-Za-z0-9])", remaining):
        return {"deny": "指定的公司不在授权范围内或无法确认。"}
    residual = re.sub(r"全部公司|所有公司|全集团|各公司|按公司|二级公司|公司编码|公司代码", "", remaining)
    if re.search(r"公司|分部|子企业|集团总部|分院|工厂", residual) or (not selected and re.search(r"公司编码|公司代码", text)):
        return {"answer": "未能唯一确定指定公司，请填写已授权的完整公司名称或编码。"}
    return ({uid: permitted[uid] for uid in sorted(selected)} if selected else permitted), remaining


async def _choose(db, uid, aid, text, kind, personal, only=None):
    policy = await _policy(db, uid, aid)
    if not policy:
        return {"deny": NO_APP}
    roles, scope, sources = policy
    if not personal and not only:
        joint = await federation.choose(db, uid, aid, text, policy)
        if joint is not None:
            return joint
    # 未显式发布为联合指标的请求仍严格限定在本应用。
    domains = [(key, _match(text, [name, *words])) for key, name, words in await db.execute(sa.select(applications.c.id, applications.c.name, applications.c.keywords))]
    wanted = max((s for _, s in domains), default=0)
    if wanted and (aid, wanted) not in domains:
        permitted = set(await db.scalars(member_apps(uid)))
        if any(k in permitted and s == wanted for k, s in domains):
            return {"answer": "请切换到该应用下已授权的智能体查询，当前会话不会跨系统取数。"}
        return {"deny": NO_APP}
    if not scope and (wanted or personal or kind != "chat"):
        return {"deny": "当前账号没有部门数据权限。"}
    # 明确点名某业务角色时，在模型调用前校验。通用方法提问由上层处理。
    if kind != "chat":
        for role, name in await db.execute(sa.select(business_roles.c.id, business_roles.c.name).join(role_apps).where(role_apps.c.app_id == aid)):
            if role not in ("hr", "payroll") and name and name in text and not (name == "绩效" and "绩效工资" in text) and role not in roles:
                return {"deny": NO_ROLE}
    if not roles and (personal or kind != "chat" or wanted):
        return {"deny": NO_ROLE}
    allowed = [r for r in sources if _visible(r, roles)]
    hr = any(r["config"].get("builtin_hr") for r in allowed)
    pay = personal == "pay" or bool(SALARY.search(text))
    if aid == "hr" and pay and not await business_access(db, uid, payroll=True):
        return {"deny": "当前账号没有薪资查询权限。"}
    if personal:
        if not hr:
            return {"deny": "此应用未开放本人档案查询。"}
        if not pay and not await business_access(db, uid):
            return {"deny": NO_ROLE}
        return None
    learned = await experiences.expand(db, aid, text, sources, only)
    if learned:
        if "deny" in learned:
            return learned
        choice = await planner.choose(db, uid, learned["text"], sources, scope, resolve_companies, _match, learned["source"])
        return choice or {"answer": "已审核词条对应的指标不可用，请管理员复核。"}
    choice = await planner.choose(db, uid, text, sources, scope, resolve_companies, _match, only)
    if choice is not None:
        return choice
    if only:
        return {"answer": "未匹配本来源的已发布指标，请确认指标名称、别名和发布状态。"}
    candidates = []
    denied = 0
    for row in sources:
        # 企业业务问题仅走数据库及授权接口。保留已有网页配置，禁止将网页摘录当作经营数据。
        if row["kind"] == "web" or row["kind"] == "api" and (row["published"] or row["config"].get("require_dictionary")):
            continue
        cfg = row["config"]
        rank = _match(text, [row["name"], *cfg.get("keywords", [])])
        if not _visible(row, roles):
            denied = max(denied, rank, max((hit[-1] for hit in _fields(row, text)), default=0))
            continue
        if row["kind"] != "database":
            if rank:
                candidates.append((rank, row, None))
            continue
        if not catalog.fresh_enough(row):
            if rank or _fields(row, text):
                return {"answer": "该外库已超过 72 小时未核验结构，请管理员重新学习并核对关联。"}
            continue
        for table, field, group, score in _fields(row, text):
            pub = row["published"]
            tables = pub["tables"]
            _, path = catalog.scope_path(tables, pub["relations"], table)
            chain = [table, *[edge["right"] for edge in path]]
            score += rank + _match(text, [tables[table]["label"]])
            op = execute.metric_operation(text, tables[table]["fields"][field])
            required = "group" if op == "分布" else "aggregate"
            if required not in row["columns"].get((table, field), set()) or (group and "group" not in row["columns"].get((table, group), set())):
                denied = max(denied, score)
                continue
            if not set(chain) <= row["permissions"]:
                denied = max(denied, score)
                continue
            if cfg["connection"] == "system-hr":
                if "payroll_records" in chain and not await business_access(db, uid, payroll=True):
                    denied = max(denied, score)
                    continue
                if "personnel_records" in chain and not await business_access(db, uid):
                    denied = max(denied, score)
                    continue
            candidates.append((score, row, (table, field, group)))
    best = max((c[0] for c in candidates), default=0)
    if denied and denied >= best:
        return {"deny": NO_ROLE}
    if not best:
        if not hr and (kind != "chat" or wanted or re.search("查询|统计|多少|数据|报表|情况", text)):
            return {"deny": NO_ROLE} if sources and not allowed else {"answer": "该应用还没有可匹配的已发布指标。请说明具体指标，或请管理员核对数据源与字段字典。"}
        if hr and kind != "chat" and not pay and not await business_access(db, uid):
            return {"deny": NO_ROLE}
        # 已授权应用的通用任务可以使用技能说明，不能把这种许可扩展为数据读取权限。
        return None if hr else {"general": True, "allow_guidance": bool(roles) and kind == "chat"}
    options = [v for v in candidates if v[0] == best]
    if len(options) != 1:
        return {"answer": "匹配到多个已发布指标或来源，请补充数据源名称、业务表或字段别名。"}
    _, row, fields = options[0]
    if not scope:
        return {"deny": "当前账号没有部门数据权限。"}
    resolved = await resolve_companies(db, text, scope)
    if isinstance(resolved, dict):
        return resolved
    limited_scope, remaining = resolved
    row["target_codes"] = sorted(set(limited_scope.values())) if text != remaining else []
    if row["kind"] != "web" and LIMITED.search(remaining):
        return {"answer": "该指标暂不支持当前时间或筛选条件，请先选择已按该口径发布的视图。未使用全量数据代替。"}
    if row["kind"] == "api" or fields and any(t["enabled"] and t["mode"] == "code" for t in row["published"]["tables"].values()):
        # 外部系统只传公司编码时，一个编码必须唯一对应一家在用公司。
        ambiguous = sa.select(Unit.code).where(Unit.kind == "company", Unit.active.is_(True), Unit.code.in_(list(limited_scope.values()))).group_by(Unit.code).having(sa.func.count() > 1).limit(1)
        if await db.scalar(ambiguous) is not None:
            return {"answer": "公司编码存在重复，无法安全匹配外部数据。"}
    return row, fields, limited_scope


async def complete_followup(db, uid, aid, text, context):
    """仅补入上轮已确认的指标、操作与明确选定的公司。管理端重新发布后按新字典再匹配。"""
    if not context or context.get("app") != aid:
        return text
    policy = await _policy(db, uid, aid)
    if not policy:
        return None
    roles, scope, sources = policy
    source = next((s for s in sources if s["id"] == context.get("source") and _visible(s, roles)), None)
    if context.get("operation") == "联合指标":
        from deerflow.persistence.intelligence import joint_rules

        live = await db.scalar(sa.select(joint_rules.c.published).where(joint_rules.c.app_id == aid, joint_rules.c.id == context.get("source")))
        if not live or live["rule"]["name"] != context.get("metric"):
            return None
        source = {"published": {"metrics": [live["rule"]]}}
    if not source:
        return None
    if context.get("operation") in ("指标", "联合指标"):
        names, _, _ = planner.matches(text, (source["published"] or {}).get("metrics", []))
        if names or any(_fields(row, text) for row in sources):
            return text
        try:
            period = periods.parse(text.replace("同比", "").replace("环比", ""))
        except ValueError:
            return text
        selected = await resolve_companies(db, period.rest, scope)
        if isinstance(selected, dict):
            return text
        words = [text, context["metric"]]
        if not period.start:
            words.append(context.get("period", ""))
        if not re.search("按|各公司|每月|逐月|分月|合并|总计", text):
            words.extend([context.get("group", ""), context.get("monthly", "")])
        if period.rest == selected[1] and not re.search("全部公司|所有公司|全集团", text):
            codes = set(context.get("codes", []))
            if not codes <= {code for _, code, _ in scope}:
                return None
            words.extend(sorted(codes))
        return " ".join(words)
    words = [text]
    resolved = await resolve_companies(db, text, scope)
    if isinstance(resolved, dict):
        return text
    if text == resolved[1] and not re.search(r"全集团|全部公司|所有公司|各公司", text):
        codes = set(context.get("codes", []))
        if not codes <= {code for _, code, _ in scope}:
            return None
        words.extend(sorted(codes))
    if not any(_fields(row, text) for row in sources):
        words.append(source["name"])
        if source["kind"] == "database":
            field = context.get("metric")
            if not field:
                return None
            words.append(field)
    if execute.operation(text) == "分布" and not re.search("分布|分组|占比", text):
        words.append(context.get("operation", ""))
    return " ".join(words)


async def check_skill_access(uid, aid, text, kind):
    """聊天预检只解析权限和能力，不读取数据源凭据，也不触发后台指标试算。"""
    try:
        async with asyncio.timeout(15), database.require_session_factory()() as db:
            choice = await _choose(db, uid, aid, text, kind, None)
            if choice is None:
                return None
            if isinstance(choice, dict):
                if choice.get("deny"):
                    return {"deny": choice["deny"]}
                if choice.get("general"):
                    return {"general": True, "allow_guidance": bool(choice.get("allow_guidance"))}
            # 已发布的应用指标需由后续专用 Skill 按受控契约发起，不能把试算结果回填到聊天。
            return {"requires_skill": True}
    except (TimeoutError, sa.exc.SQLAlchemyError, ValueError):
        return {"deny": "未能确认应用权限，本次未查询数据。"}


async def trial(uid, aid, sid, body):
    result = await dispatch(uid, aid, body.question, "data", only=sid, revision=body.revision)
    return {"answer": (result or {}).get("answer") or (result or {}).get("deny") or "请输入已发布的指标名称。"}


async def dispatch(uid, aid, text, kind, personal=None, context=None, *, only=None, revision=None, measurement=None, run_id=None):
    import time

    started = time.monotonic()
    result = await _dispatch(uid, aid, text, kind, personal, context, only, revision, measurement, run_id)
    if aid and not personal and not only and measurement is None and result and ("answer" in result or "deny" in result):
        await experiences.observe(uid, aid, result, int((time.monotonic() - started) * 1000), run_id=run_id)
    return result


async def _dispatch(uid, aid, text, kind, personal, context, only, revision, measurement, run_id):
    if kind in {"rewrite", "export"} or (not personal and GENERAL.search(text) and kind == "chat"):
        return None
    try:
        async with asyncio.timeout(15) as deadline:
            async with database.require_session_factory()() as db:
                text = await complete_followup(db, uid, aid, text, context)
                if not text:
                    return {"deny": "上轮查询条件已失效，请按当前权限重新提问。"}
                decision = await _choose(db, uid, aid, text, kind, personal, only)
                if isinstance(decision, tuple):
                    if only and decision[0]["revision"] != revision:
                        return {"deny": "版本已更新，请刷新后试问。"}
                    if not isinstance(decision[1], federation.JointPlan):
                        decision[0]["secret"] = await db.scalar(sa.select(app_sources.c.secret).where(app_sources.c.id == decision[0]["id"]))
            if not isinstance(decision, tuple):
                return decision
            row, fields, scope = decision
            joint = isinstance(fields, federation.JointPlan)
            from app.gateway.operations import window

            with window.query(deadline):
                if joint:
                    summary = await federation.run(fields, scope, measurement)
                elif isinstance(fields, planner.Plan):
                    summary = await analysis.run(row, fields, scope, measurement)
                elif fields:
                    summary = await execute.query((row, *fields), text, scope)
                else:
                    summary = await execute.online(row, text, scope)
            # 慢查询完成后再次核对权限和发布版本，变更时丢弃在途结果。
            async with database.require_session_factory()() as db:
                current = await _choose(db, uid, aid, text, kind, personal, only)
            if not isinstance(current, tuple) or current[0]["id"] != row["id"] or current[0]["revision"] != row["revision"] or current[1:] != decision[1:] or current[0]["columns"] != row["columns"]:
                return {"deny": "查询期间数据权限或来源已变更，请重新提问。"}
            # 只登记本次已成功执行、且通过二次核验的来源。联合指标主记录本身没有物理数据。
            sources_used = {(part.app_id, part.source_id) for part, _, _ in fields.inputs} if joint else {(aid, row["id"])}
            if joint or isinstance(fields, planner.Plan):
                export_allowed = fields.export
                operation = "联合指标" if joint else "指标"
                if joint:
                    fields = fields.template
                context = dict(
                    app=aid,
                    source=row["id"],
                    codes=row["target_codes"],
                    metric=row["name"] if joint else "、".join(fields.names),
                    operation=operation,
                    period=fields.period.token,
                    group=("按" + fields.group if fields.group else ""),
                    monthly="按月" if fields.monthly else "",
                )
            else:
                export_allowed = not fields or all("export" in row["columns"].get((fields[0], name), set()) for name in fields[1:] if name)
                metric = row["published"]["tables"][fields[0]]["fields"][fields[1]] if fields else None
                operation = execute.metric_operation(text, metric) if metric else execute.operation(text)
                context = dict(app=aid, source=row["id"], codes=row["target_codes"], metric=metric["label"] if metric else None, operation=operation)
            from app.gateway.organization.controls import audit

            async with database.require_session_factory().begin() as db:
                await audit(
                    db, "应用查询完成", row["id"], actor_id=uid, account=uid, app_id=aid, revision=row["revision"], metric=context["metric"], operation=operation, company_count=len(scope), export_allowed=export_allowed, run_id=run_id
                )
                if run_id:
                    from app.gateway.organization.result_scope import record_sources

                    await record_sources(db, run_id, uid, aid, sources_used)
            return {"answer": summary, "category": "aggregate", "export_allowed": export_allowed, "query_context": context}
    except TimeoutError:
        return {"answer": "业务查询超时，未使用部分结果。请缩短期间或检查来源响应时间。"}
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning("系统应用读取失败，类型=%s", type(exc).__name__)
        return {"answer": "应用数据源读取失败，请管理员检查连接、字段类型和公司映射。未使用其他来源代替。"}
