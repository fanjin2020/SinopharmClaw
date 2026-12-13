"""先校验应用及角色，再按当前智能体的发布目录选择来源。业务数据不能跨应用兜底。"""

import asyncio
import re

import sqlalchemy as sa

from app.gateway.applications import catalog, execute
from app.gateway.data_sources import database
from app.gateway.data_sources.payroll import business_access
from deerflow.persistence.applications import app_sources, applications, company_ids, member_apps
from deerflow.persistence.organization.business import business_roles
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.organization.role_scope import assigned_roles, role_apps, role_resources

NO_APP = "当前账号或智能体没有该应用的使用权限。"
NO_ROLE = "当前账号没有该业务的角色权限。"
SALARY = re.compile(r"工资|薪资|年终奖|实发|应发|薪酬|公积金|五险二金")
GENERAL = re.compile(r"不查|无需查询|不要查|不用查|(?:什么是|如何|怎么|解释|模板|翻译|改写|原理|公式|口径|定义)")
LIMITED = re.compile(r"去年|今年|上月|上个|本月|本年|今年|昨天|昨日|今天|近\d|\d{4}年|\d+月|\d{6}|季度|同比|环比|高于|低于|大于|小于|等于|超过|只看|仅看|[<>=]")


async def _policy(db, uid, aid):
    if not aid or not await db.scalar(member_apps(uid).where(applications.c.id == aid)):
        return None
    roles = set(await db.scalars(assigned_roles(uid, aid)))
    scope = list((await db.execute(sa.select(Unit.id, Unit.code, Unit.name).where(Unit.id.in_(company_ids(uid))))).all())
    sources = (await db.execute(sa.select(app_sources).where(app_sources.c.app_id == aid, app_sources.c.enabled.is_(True)))).mappings().all()
    # 权限独立存放，连接的配置和字典均不参与授权。所有多跳关联表逐一检查。
    r = role_resources.c
    permissions = {}
    for sid, key in await db.execute(sa.select(r.source_id, r.table_key).where(r.role_id.in_(roles))):
        permissions.setdefault(sid, set()).add(key)
    return roles, scope, [{**row, "permissions": permissions.get(row["id"], set())} for row in sources]


def _visible(row, roles):
    if not roles:
        return False
    if row["kind"] == "database":
        return bool(row["config"].get("builtin_hr") or row["permissions"])
    return "" in row["permissions"]


async def hr_sources(uid, aid):
    """模型即使选择工具也必须重新检查应用角色和当前可用连接。"""
    async with database._session_factory()() as db:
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


async def _choose(db, uid, aid, text, kind, personal):
    policy = await _policy(db, uid, aid)
    if not policy:
        return {"deny": NO_APP}
    roles, scope, sources = policy
    # 先识别用户明确要求的应用。跨应用只提示切换，不向模型提供其他应用的字段或数据。
    domains = [(key, _match(text, [name, *words])) for key, name, words in await db.execute(sa.select(applications.c.id, applications.c.name, applications.c.keywords))]
    wanted = max((s for _, s in domains), default=0)
    if wanted and (aid, wanted) not in domains:
        permitted = set(await db.scalars(member_apps(uid)))
        if any(k in permitted and s == wanted for k, s in domains):
            return {"answer": "请切换到该应用下已授权的智能体查询，当前会话不会跨系统取数。"}
        return {"deny": NO_APP}
    if not scope and (wanted or personal or kind != "chat"):
        return {"deny": "当前账号没有公司数据权限。"}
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
    candidates = []
    denied = 0
    for row in sources:
        cfg = row["config"]
        rank = _match(text, [row["name"], *cfg.get("keywords", [])])
        if not _visible(row, roles):
            denied = max(denied, rank, max((hit[-1] for hit in _fields(row, text)), default=0))
            continue
        if row["kind"] != "database":
            if rank:
                candidates.append((rank, row, None))
            continue
        for table, field, group, score in _fields(row, text):
            pub = row["published"]
            tables = pub["tables"]
            _, path = catalog.scope_path(tables, pub["relations"], table)
            chain = [table, *[edge["right"] for edge in path]]
            score += rank + _match(text, [tables[table]["label"]])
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
        return None if hr else {"general": True}
    options = [v for v in candidates if v[0] == best]
    if len(options) != 1:
        return {"answer": "匹配到多个已发布指标或来源，请补充数据源名称、业务表或字段别名。"}
    _, row, fields = options[0]
    if not scope:
        return {"deny": "当前账号没有公司数据权限。"}
    if row["kind"] != "web" and LIMITED.search(text):
        return {"answer": "该指标暂不支持当前时间或筛选条件，请先选择已按该口径发布的视图。未使用全量数据代替。"}
    # 识别明确指定的公司。无法确认的公司不能退化为全量统计。
    codes = set(re.findall(r"(?<!\d)\d{5,}(?!\d)", text))
    if codes and not codes.issubset({code for _, code, _ in scope}):
        return {"deny": "指定的公司不在授权范围内。"}
    subset = {k: code for k, code, name in scope if code in codes or name in text or (len(code) >= 3 and code in text)}
    if not subset and re.search(r"公司编码|公司代码|有限公司", text):
        return {"answer": "无法确定指定公司，请提供已授权的公司编码。"}
    limited_scope = subset or {k: code for k, code, _ in scope}
    if row["kind"] == "api" or fields and any(t["enabled"] and t["mode"] == "code" for t in row["published"]["tables"].values()):
        # 外部系统只传公司编码时，一个编码必须唯一对应一家在用公司。
        ambiguous = sa.select(Unit.code).where(Unit.kind == "company", Unit.active.is_(True), Unit.code.in_(list(limited_scope.values()))).group_by(Unit.code).having(sa.func.count() > 1).limit(1)
        if await db.scalar(ambiguous) is not None:
            return {"answer": "公司编码存在重复，无法安全匹配外部数据。"}
    return row, fields, limited_scope


async def dispatch(uid, aid, text, kind, personal=None):
    if kind in {"rewrite", "export"} or (not personal and GENERAL.search(text) and kind == "chat"):
        return None
    try:
        async with asyncio.timeout(15):
            async with database._session_factory()() as db:
                decision = await _choose(db, uid, aid, text, kind, personal)
            if not isinstance(decision, tuple):
                return decision
            row, fields, scope = decision
            if fields:
                summary = await execute.query((row, *fields), text, scope)
            else:
                summary = await execute.online(row, text, scope)
            # 慢查询完成后再次核对权限和发布版本，变更时丢弃在途结果。
            async with database._session_factory()() as db:
                current = await _choose(db, uid, aid, text, kind, personal)
            if not isinstance(current, tuple) or current[0]["id"] != row["id"] or current[0]["revision"] != row["revision"] or current[1:] != decision[1:]:
                return {"deny": "查询期间数据权限或来源已变更，请重新提问。"}
            return {"answer": summary}
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning("系统应用读取失败，类型=%s", type(exc).__name__)
        return {"answer": "应用数据源读取失败，请管理员检查连接、字段类型和公司映射。未使用其他来源代替。"}
