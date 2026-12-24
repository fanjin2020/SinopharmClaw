"""在数据返回模型之前，按当前账号的组织权限进行只读查询。"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.exc import SQLAlchemyError

from app.gateway.data_sources.database import (
    ORGANIZATION_UNITS,
    SYSTEM_HR_SOURCE,
    SYSTEM_HR_SOURCE_ID,
    DatabaseSourceError,
    external_read_connection,
    list_database_sources,
    load_external_source,
    require_session_factory,
    source_tables,
)
from sinopharm.persistence.organization.access import active_department, department_ids
from sinopharm.tools.hr_database import HRDatabaseQuery

logger = logging.getLogger(__name__)
HR_QUERY_TIMEOUT_SECONDS = 20

PERSONNEL_FIELD_LABELS = {
    "record_id": "记录编号",
    "psncode": "人员编码",
    "finorgname": "所属法人公司",
    "un2name": "二级公司名称",
    "psnname": "人员姓名",
    "begindate": "记录开始日期",
    "enddate": "记录结束日期",
    "deptname": "所属部门名称",
    "postname": "岗位名称",
    "ismainjob": "是否主职",
    "effstatus": "员工状态",
    "trnsevent": "变动事件大类",
    "reasonname": "变动原因",
    "statename": "在岗状态",
    "isjw": "是否境外员工",
    "jobname": "所属职级描述",
    "jobadress": "任职地点",
    "birthdate": "出生日期",
    "sex": "性别",
    "political": "政治面貌",
    "joinworkdate": "首次参加工作日期",
    "nationality": "国籍",
    "degree": "学位",
    "education": "最高学历",
    "school": "学校",
    "major": "专业",
    "origin": "籍贯",
    "company_unit_id": "公司标识",
    "department_unit_id": "部门标识",
}


class DataScopeError(ValueError):
    """范围校验失败，停止读取。"""


def _authorized_departments(user_id: str, request: HRDatabaseQuery):
    """先展开账号授权，再与业务筛选取交集。请求包含下级不能扩展授权。"""
    org = ORGANIZATION_UNITS
    allowed = select(org.c.id, org.c.company_id, org.c.code).where(org.c.id.in_(department_ids(user_id)))
    if not request.company_code:
        return allowed
    company = org.alias()
    target = select(company.c.id).where(company.c.kind == "company", company.c.code == request.company_code, company.c.active.is_(True))
    if not request.include_subcompanies:
        return allowed.where(org.c.company_id.in_(target))
    # 按所属法人找到起点，向下只走部门表中的父子边，不沿法人表展开。
    roots = select(org.c.id).where(active_department(org), org.c.company_id.in_(target)).cte(recursive=True)
    child = org.alias()
    tree = roots.union(select(child.c.id).join(roots, child.c.parent_id == roots.c.id).where(active_department(child)))
    return allowed.where(org.c.id.in_(select(tree.c.id)))


def _directories(org, company_scope, request: HRDatabaseQuery, *, department_scope):
    companies = select(org.c.id, org.c.code, org.c.name, org.c.parent_id).where(org.c.kind == "company", org.c.active.is_(True), company_scope).cte("allowed_companies")
    departments = (
        select(org.c.id, org.c.code, org.c.name, org.c.company_id, companies.c.code.label("company_code"), companies.c.name.label("company_name"))
        .join(companies, companies.c.id == org.c.company_id)
        .where(org.c.kind == "department", org.c.active.is_(True), department_scope)
    )
    if request.department_code:
        departments = departments.where(org.c.code == request.department_code)
    if request.department_unit_id:
        departments = departments.where(org.c.id == request.department_unit_id)
    return companies, departments.cte("allowed_departments")


def _current_primary_record_id(people, as_of: date):
    """用系统人员表的人员编码和开始日期索引定位当日最新的主职记录。"""
    assignment = people.alias("primary_assignment")
    return (
        select(assignment.c.record_id)
        .where(assignment.c.psncode == people.c.psncode, assignment.c.ismainjob == "主职", assignment.c.begindate <= as_of)
        .order_by(assignment.c.begindate.desc(), assignment.c.record_id.desc())
        .limit(1)
        .correlate(people)
        .scalar_subquery()
    )


def scoped_assignments(people, departments, *, as_of: date, historical: bool = False):
    """将任职记录限制到同一公司下的授权部门，保留历史口径所需的关联。"""
    records = select(people.c.record_id).join(departments, and_(departments.c.id == people.c.department_unit_id, departments.c.company_id == people.c.company_unit_id))
    if historical:
        return records
    return records.where(
        people.c.record_id == _current_primary_record_id(people, as_of),
        people.c.effstatus == "有效",
        or_(people.c.enddate.is_(None), people.c.enddate > as_of),
    )


async def _page(connection, statement, request: HRDatabaseQuery) -> dict:
    page = await connection.execute(statement.limit(request.limit).offset(request.offset))
    rows = [dict(row) for row in page.mappings()]
    # 首屏或末页不足一页时可直接推算总数。越界的空页仍须查总数，不能拿偏移量充当总数。
    if len(rows) < request.limit and (rows or request.offset == 0):
        total = request.offset + len(rows)
    else:
        counted = statement.order_by(None).subquery()
        total = await connection.scalar(select(func.count()).select_from(counted))
    return {"rows": rows, "total": total or 0, "limit": request.limit, "offset": request.offset}


async def _query_directory(connection, org, scope, request: HRDatabaseQuery, *, department_scope) -> dict:
    if request.action not in {"companies", "departments"}:
        raise DataScopeError("组织查询仅提供已授权的公司与部门目录")
    companies, departments = _directories(org, scope, request, department_scope=department_scope)
    if request.department_code or request.department_unit_id:
        matching = await connection.scalar(select(func.count()).select_from(departments))
        if matching == 0:
            raise DataScopeError("该部门无查询权限或标识无效")
        if matching > 1:
            raise DataScopeError("同一部门编码匹配多个组织，请先用 departments 查目录，再传入唯一的 department_unit_id")

    if request.action == "companies":
        statement = select(companies.c.code, companies.c.name)
        if request.department_code or request.department_unit_id:
            statement = statement.where(companies.c.id.in_(select(departments.c.company_id)))
        if request.search:
            statement = statement.where(or_(companies.c.name.icontains(request.search, autoescape=True), companies.c.code.icontains(request.search, autoescape=True)))
        return await _page(connection, statement.order_by(companies.c.code), request)

    if request.action == "departments":
        statement = select(departments.c.company_code, departments.c.company_name, departments.c.code, departments.c.name, departments.c.id.label("department_unit_id"))
        if request.search:
            statement = statement.where(or_(departments.c.name.icontains(request.search, autoescape=True), departments.c.code.icontains(request.search, autoescape=True)))
        return await _page(connection, statement.order_by(departments.c.company_code, departments.c.code, departments.c.id), request)


async def query_hr_database(user_id: str, source_ids: list[str], request: HRDatabaseQuery) -> dict:
    """仅允许访问智能体已绑定的数据源，每次查询重新解析账号授权。"""
    try:
        from app.gateway.operations import window

        with window.query(ignored=(DataScopeError,)):
            async with asyncio.timeout(HR_QUERY_TIMEOUT_SECONDS):
                result = await _read(user_id, source_ids, request)
    except (DatabaseSourceError, DataScopeError) as exc:
        return {"error": str(exc)}
    except TimeoutError:
        logger.warning("组织目录查询超时，操作=%s，时限=%s 秒", request.action, HR_QUERY_TIMEOUT_SECONDS)
        return {"error": f"本次数据库查询超时（{HR_QUERY_TIMEOUT_SECONDS} 秒）", "error_code": "query_timeout"}
    except (OSError, SQLAlchemyError, ImportError) as exc:
        logger.warning("人力数据查询失败，操作=%s，类型=%s", request.action, type(exc).__name__)
        return {"error": "数据库查询失败，请稍后重试或联系管理员"}
    logger.info("人力数据读取：账号=%s，数据源=%s，操作=%s，返回行数=%s", user_id, result.get("source", {}).get("id"), request.action, len(result.get("rows", [])))
    return result


async def _read(user_id: str, source_ids: list[str], request: HRDatabaseQuery) -> dict:
    from sinopharm.persistence.organization.employment import employment_ok
    from sinopharm.persistence.organization.role_scope import assigned_roles

    # 内部调用方可能复制后修改参数。进入任何数据源前重新验证，避免忽略额外条件。
    try:
        request = HRDatabaseQuery.model_validate(request.model_dump())
    except ValueError as exc:
        raise DataScopeError("查询参数无效，请核对统计操作、快照日及起止日期。") from exc

    if request.action not in {"companies", "departments"}:
        raise DataScopeError("业务查询必须使用已发布指标")
    sources = [source for source in await list_database_sources() if source.registered and source.id in source_ids and (not request.source or request.source in (source.id, source.name))]
    if len(sources) != 1:
        raise DataScopeError("请从当前智能体获准的组织来源指定一个")
    source = sources[0]
    allowed = _authorized_departments(user_id, request).cte("authorized_departments")
    units = ORGANIZATION_UNITS
    limits = select(units.c.id, units.c.code).where(units.c.id.in_(select(allowed.c.company_id)))
    async with require_session_factory()() as session, session.begin():
        if not await session.scalar(select(employment_ok(user_id))) or not await session.scalar(assigned_roles(user_id, "hr").limit(1)):
            raise DataScopeError("当前账号没有人力应用或业务角色查询权限")
        if source.id == SYSTEM_HR_SOURCE_ID:
            if not await session.scalar(select(limits.exists())):
                raise DataScopeError("当前账号没有该组织范围的人力数据查询权限")
            app_connection = await session.connection()
            scope = units.c.id.in_(select(allowed.c.company_id))
            department_scope = units.c.id.in_(select(allowed.c.id))
            result = await _query_directory(app_connection, units, scope, request, department_scope=department_scope)
            return {"source": {"id": source.id, "name": SYSTEM_HR_SOURCE.name}, **result}
        # 外部视图的 UUID 可以不同。只允许按双方均唯一的“公司编码 + 部门编码”复核，重码时停止。
        pairs = set((await session.execute(select(units.c.code, allowed.c.code).join(allowed, allowed.c.company_id == units.c.id))).tuples())
        codes = {company for company, _ in pairs}
        await _check_company_mapping(session, units, codes)
        await _mapped_departments(session, units, pairs)
    if not codes:
        raise DataScopeError("当前账号没有该组织范围的人力数据查询权限")
    from app.gateway.data_sources.database import check_hr_target

    _, profile = await load_external_source(source.id)
    check_hr_target(profile)
    org, _ = source_tables(profile)
    scope = org.c.code.in_(set(codes))
    async with external_read_connection(profile) as connection:
        await _check_company_mapping(connection, org, set(codes))
        ids = await _mapped_departments(connection, org, pairs)
        data = await _query_directory(connection, org, scope, request, department_scope=org.c.id.in_(ids))
    return {"source": {"id": source.id, "name": source.name}, **data}


async def _check_company_mapping(connection, org, authorized_codes: set[str]) -> None:
    """外部库每家获授权公司必须恰有一条有效映射，禁止将缺失的公司误报为零人。"""
    statement = select(org.c.code, func.count()).where(org.c.code.in_(authorized_codes), org.c.kind == "company", org.c.active.is_(True)).group_by(org.c.code)
    counts = dict((await connection.execute(statement)).tuples().all())
    if any(count != 1 for count in counts.values()):
        raise DatabaseSourceError("外部组织视图存在重复的公司编码，请联系管理员核对")
    if counts.keys() != authorized_codes:
        raise DatabaseSourceError("外部组织视图缺少授权公司的有效映射，本次无法提供完整统计，请联系管理员核对")


async def _mapped_departments(connection, org, pairs):
    """只在授权公司内匹配部门。不允许把集合重码或未匹配节点降级成整公司授权。"""
    from itertools import batched

    legal = org.alias()
    ids = set()
    for batch in batched(sorted(pairs), 400):
        stmt = (
            select(legal.c.code, org.c.code, org.c.id)
            .join(legal, legal.c.id == org.c.company_id)
            .where(legal.c.kind == "company", legal.c.active.is_(True), org.c.kind == "department", org.c.active.is_(True), tuple_(legal.c.code, org.c.code).in_(batch))
        )
        rows = (await connection.execute(stmt)).all()
        if len(rows) != len(batch) or {(c, d) for c, d, _ in rows} != set(batch):
            raise DataScopeError("公司与部门编码映射缺失或不唯一，已停止查询")
        ids.update(key for _, _, key in rows)
    if len(ids) != len(pairs):
        raise DataScopeError("部门标识重复，已停止查询")
    return ids
