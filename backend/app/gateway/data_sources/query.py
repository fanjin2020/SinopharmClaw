"""在数据返回模型之前，按当前账号的组织权限进行只读查询。"""

from __future__ import annotations

import asyncio
import logging
import operator
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, distinct, func, or_, select, tuple_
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
from app.gateway.data_sources.employee_profile import project_employee_fields, read_employee_month
from app.gateway.data_sources.payroll import business_access, payroll_summary
from app.gateway.data_sources.profile import personnel_profile
from deerflow.persistence.organization.access import active_department, department_ids
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.tools.hr_database import HRDatabaseQuery, HRFieldFilter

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

ORGANIZATION_FIELD_LABELS = {
    "company_code": "公司编码",
    "company_name": "公司名称",
    "department_code": "部门编码",
    "department_name": "部门名称",
}

FIELD_TYPES = {str: "string", int: "integer", date: "date"}
COMPARISONS = {"eq": operator.eq, "ne": operator.ne, "gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}


class DataScopeError(ValueError):
    """返回范围拒绝或查询条件不完整的业务提示。"""


def _published_personnel_fields(people) -> dict[str, str]:
    """使用已声明的字段，外部视图仅公开已发布的列。"""
    return {name: label for name, label in PERSONNEL_FIELD_LABELS.items() if name in people.c}


def _filter_operations(field_type: type) -> tuple[str, ...]:
    common = ("eq", "ne", "in", "is_null", "not_null")
    return (*common, "contains") if field_type is str else (*common, "gt", "gte", "lt", "lte")


def _personnel_schema(people) -> dict:
    fields = []
    published = _published_personnel_fields(people)
    labels = {**published, **ORGANIZATION_FIELD_LABELS}
    for name, label in labels.items():
        field_type = people.c[name].type.python_type if name in published else str
        fields.append({"name": name, "label": label, "type": FIELD_TYPES[field_type], "operators": _filter_operations(field_type)})
    return {"fields": fields, "metrics": ["headcount", "movement"], "max_group_fields": 3}


def _filter_value(name: str, field_type: type, value: str | int):
    if type(value) is field_type:
        return value
    if field_type is date and isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.isoformat() == value:
                return parsed
    raise DataScopeError(f"字段 {name} 的筛选值类型应为 {FIELD_TYPES[field_type]}")


def _personnel_column(records, published: set[str], name: str):
    if name not in published:
        raise DataScopeError(f"当前数据源未发布字段 {name}，请先用 schema 查询可用字段")
    return records.c[name]


def _personnel_filter(records, published: set[str], condition: HRFieldFilter):
    column = _personnel_column(records, published, condition.field)
    field_type = column.type.python_type
    if condition.op not in _filter_operations(field_type):
        raise DataScopeError(f"字段 {condition.field} 不支持筛选运算符 {condition.op}")

    if condition.op == "is_null":
        return column.is_(None)
    if condition.op == "not_null":
        return column.is_not(None)
    if condition.op == "in":
        return column.in_([_filter_value(condition.field, field_type, item) for item in condition.value])

    value = _filter_value(condition.field, field_type, condition.value)
    if condition.op == "contains":
        return column.icontains(value, autoescape=True)
    return COMPARISONS[condition.op](column, value)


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


def _effective_assignment(people, as_of: date):
    """先确定员工在统计日的最新主职，再判断有效性和组织归属。"""
    return (
        select(
            people,
            func.row_number().over(partition_by=people.c.psncode, order_by=(people.c.begindate.desc(), people.c.record_id.desc())).label("assignment_order"),
        )
        .where(people.c.begindate <= as_of, people.c.ismainjob == "主职")
        .cte("latest_assignments")
    )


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


def _allowed_people(people, departments, request: HRDatabaseQuery, as_of: date):
    if request.action == "movement":
        if request.as_of is not None or request.start_date is None or request.end_date is None or request.start_date > request.end_date:
            raise DataScopeError("请提供有效的统计开始日期和结束日期")
        source = people
        conditions = (
            source.c.begindate.between(request.start_date, request.end_date),
            source.c.trnsevent.in_(("1", "4")),
            source.c.ismainjob == "主职",
        )
    else:
        if people is personnel_records:
            source = people
            # 最新任职在完整人员历史中确定，调出或离职后不会回退到旧记录。
            current = source.c.record_id == _current_primary_record_id(source, as_of)
        else:
            source = _effective_assignment(people, as_of)
            current = source.c.assignment_order == 1
        conditions = (
            current,
            source.c.effstatus == "有效",
            or_(source.c.enddate.is_(None), source.c.enddate > as_of),
        )

    # 公司和部门的关联也在查询中校验，数据不一致的记录不返回。
    records = (
        select(
            *(source.c[name] for name in _published_personnel_fields(people)),
            departments.c.id.label("department_id"),
            departments.c.code.label("department_code"),
            departments.c.name.label("department_name"),
            departments.c.company_id,
            departments.c.company_code,
            departments.c.company_name,
        )
        .join(departments, and_(departments.c.id == source.c.department_unit_id, departments.c.company_id == source.c.company_unit_id))
        .where(*conditions)
        .cte("allowed_people")
    )
    if not request.filters:
        return records
    # 筛选在匹配统计日最新主职和组织权限之后应用。
    published = set(_published_personnel_fields(people)) | ORGANIZATION_FIELD_LABELS.keys()
    predicates = [_personnel_filter(records, published, condition) for condition in request.filters]
    return select(records).where(*predicates).cte("filtered_people")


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


def _metrics(people, request: HRDatabaseQuery):
    if request.action == "movement":
        return (
            func.count(distinct(case((people.c.trnsevent == "1", people.c.psncode)))).label("hires"),
            func.count(distinct(case((people.c.trnsevent == "4", people.c.psncode)))).label("departures"),
        )
    return (func.count(distinct(people.c.psncode)).label("headcount"),)


async def _query(connection, org, people, scope, request: HRDatabaseQuery, *, department_scope) -> dict:
    if request.action == "schema":
        return _personnel_schema(people)

    companies, departments = _directories(org, scope, request, department_scope=department_scope)
    if request.department_code or request.department_unit_id:
        matching = await connection.scalar(select(func.count()).select_from(departments))
        if matching == 0:
            raise DataScopeError("该部门无查询权限或标识无效")
        if matching > 1:
            raise DataScopeError("同一部门编码匹配多个组织，请先用 departments 查目录，再传入唯一的 department_unit_id")

    if request.action == "payroll":
        if people is not personnel_records:
            raise DataScopeError("薪酬报告仅支持已授权的系统人力数据库")
        return await payroll_summary(connection, departments, request)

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

    as_of = request.as_of or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    records = _allowed_people(people, departments, request, as_of)
    if request.action == "profile":
        if not set(PERSONNEL_FIELD_LABELS).issubset(records.c.keys()):
            raise DataScopeError("当前数据源未发布完整的 29 列人员字段，请用 schema 核对后按可用字段分组统计")
        return await personnel_profile(connection, records, as_of)
    if request.action == "people":
        if people is personnel_records:
            fields = PERSONNEL_FIELD_LABELS
        else:
            fields = ("psncode", "psnname", "company_code", "company_name", "department_code", "department_name", "postname", "jobname", "statename")
        statement = select(*(records.c[name] for name in fields))
        if request.search:
            statement = statement.where(or_(records.c.psnname.icontains(request.search, autoescape=True), records.c.psncode.icontains(request.search, autoescape=True)))
        return {**await _page(connection, statement.order_by(records.c.psncode), request), "as_of": as_of.isoformat()}

    group_fields = []
    if request.group_by and request.group_by not in ("company", "department"):
        names = [request.group_by] if isinstance(request.group_by, str) else request.group_by
        published = set(_published_personnel_fields(people)) | ORGANIZATION_FIELD_LABELS.keys()
        group_fields = [_personnel_column(records, published, name) for name in names]
    metrics = _metrics(records, request)
    totals = dict((await connection.execute(select(*metrics))).mappings().one())
    result = {"summary": totals}
    if request.action == "headcount":
        result["as_of"] = as_of.isoformat()
        result["population"] = "统计日生效的有效主职人员"
    else:
        result.update(start_date=request.start_date.isoformat(), end_date=request.end_date.isoformat())
    if request.group_by in ("company", "department"):
        groups = departments if request.group_by == "department" else companies
        related_id = records.c.department_id if request.group_by == "department" else records.c.company_id
        fields = [groups.c.code, groups.c.name]
        if request.group_by == "department":
            fields.extend((groups.c.company_code, groups.c.company_name))
        statement = select(*fields, *metrics).outerjoin(records, related_id == groups.c.id).group_by(groups.c.id, *fields).order_by(*fields, groups.c.id)
        result.update(await _page(connection, statement, request))
        if request.group_by == "department":
            result["group_labels"] = {"code": "部门编码", "name": "部门名称", **ORGANIZATION_FIELD_LABELS}
        else:
            result["group_labels"] = {"code": "公司编码", "name": "公司名称"}
    elif group_fields:
        statement = select(*group_fields, *metrics).group_by(*group_fields).order_by(*group_fields)
        result.update(await _page(connection, statement, request))
        result["group_by"] = [column.key for column in group_fields]
        labels = {**PERSONNEL_FIELD_LABELS, **ORGANIZATION_FIELD_LABELS}
        result["group_labels"] = {column.key: labels[column.key] for column in group_fields}
    return result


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
        logger.warning("人力数据查询超时，操作=%s，分组=%r，时限=%s 秒", request.action, request.group_by, HR_QUERY_TIMEOUT_SECONDS)
        return {"error": f"本次数据库查询超时（{HR_QUERY_TIMEOUT_SECONDS} 秒）", "error_code": "query_timeout"}
    except (OSError, SQLAlchemyError, ImportError) as exc:
        logger.warning("人力数据查询失败，操作=%s，类型=%s", request.action, type(exc).__name__)
        return {"error": "数据库查询失败，请稍后重试或联系管理员"}
    logger.info("人力数据读取：账号=%s，数据源=%s，操作=%s，返回行数=%s", user_id, result.get("source", {}).get("id"), request.action, len(result.get("rows", [])))
    return result


async def _read(user_id: str, source_ids: list[str], request: HRDatabaseQuery) -> dict:
    from deerflow.persistence.organization.employment import employment_ok
    from deerflow.persistence.organization.role_scope import assigned_roles

    # 内部调用方可能复制后修改参数。进入任何数据源前重新验证，避免忽略额外条件。
    try:
        request = HRDatabaseQuery.model_validate(request.model_dump())
    except ValueError as exc:
        raise DataScopeError("查询参数无效，请核对统计操作、快照日及起止日期。") from exc

    # 旧会话和导入的智能体可能还保留失效绑定，每次取数都以当前登记状态为准。
    sources = [source for source in await list_database_sources() if source.registered and source.id in source_ids]
    if not sources:
        raise DataScopeError("当前智能体没有可查询的数据库连接")
    if request.action == "sources":
        async with require_session_factory()() as session:
            if not await session.scalar(assigned_roles(user_id, "hr").limit(1)):
                raise DataScopeError("当前账号没有人力应用或业务角色查询权限")
        return {"sources": [{"id": source.id, "name": source.name} for source in sources]}
    if request.action == "my_profile":
        # 登录绑定只在系统人力库有意义，不能拿另一套系统的同名或同码员工代替。
        matches = [item for item in sources if item.id == SYSTEM_HR_SOURCE_ID]
        if not matches:
            raise DataScopeError("当前智能体未获授权使用系统人力库的本人档案。")
    elif request.source:
        matches = [source for source in sources if request.source in (source.id, source.name)]
    else:
        matches = sources
    if len(matches) != 1:
        raise DataScopeError("请从当前智能体绑定的数据源中指定一个数据源")
    source = matches[0]
    allowed = _authorized_departments(user_id, request).cte("authorized_departments")
    units = ORGANIZATION_UNITS
    limits = select(units.c.id, units.c.code).where(units.c.id.in_(select(allowed.c.company_id)))
    async with require_session_factory()() as session, session.begin():
        if not await session.scalar(select(employment_ok(user_id))) or not await session.scalar(assigned_roles(user_id, "hr").limit(1)):
            raise DataScopeError("当前账号没有人力应用或业务角色查询权限")
        salary = request.action == "payroll" or request.month is not None
        if request.action not in {"companies", "departments", "schema"} and not await business_access(session, user_id, payroll=salary):
            raise DataScopeError("当前账号没有薪资查询权限" if salary else "当前业务角色无人员查询权限")
        if source.id == SYSTEM_HR_SOURCE_ID:
            if not await session.scalar(select(limits.exists())):
                raise DataScopeError("当前账号没有该组织范围的人力数据查询权限")
            app_connection = await session.connection()
            scope = units.c.id.in_(select(allowed.c.company_id))
            department_scope = units.c.id.in_(select(allowed.c.id))
            if request.action == "my_profile":
                today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                _, departments = _directories(ORGANIZATION_UNITS, scope, request, department_scope=department_scope)
                records = _allowed_people(personnel_records, departments, request, today)
                if request.month is not None:
                    result = await read_employee_month(app_connection, records, user_id, request.month)
                else:
                    result = await project_employee_fields(app_connection, records, user_id, request.profile_fields, today)
            else:
                result = await _query(app_connection, ORGANIZATION_UNITS, personnel_records, scope, request, department_scope=department_scope)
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
    org, people = source_tables(profile)
    scope = org.c.code.in_(set(codes))
    async with external_read_connection(profile) as connection:
        await _check_company_mapping(connection, org, set(codes))
        ids = await _mapped_departments(connection, org, pairs)
        data = await _query(connection, org, people, scope, request, department_scope=org.c.id.in_(ids))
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
