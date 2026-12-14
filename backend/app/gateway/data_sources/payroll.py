"""按已授权部门汇总薪酬。任何请求均不返回个人工资行。"""

import os
from decimal import Decimal

from sqlalchemy import and_, distinct, func, select

from deerflow.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from deerflow.persistence.organization.employment import employment_ok
from deerflow.persistence.organization.payroll import DEDUCTIONS, MONEY, payroll_records
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.persistence.organization.role_scope import assigned_roles
from deerflow.persistence.user.model import UserRow


async def business_access(session, user_id: str, *, payroll: bool = False) -> bool:
    """存量账号沿用已有人员访问权。薪酬还要求绑定员工，仅显式授权的管理员可在待绑定时访问。"""
    a, links, roles = employee_accounts.c, user_business_roles.c, business_roles.c
    valid = select(UserRow.id).where(UserRow.id == user_id, UserRow.disabled.is_(False), employment_ok(user_id))
    bound = select(a.user_id).where(a.user_id == user_id).exists()
    access = (
        select(links.user_id).join(business_roles, roles.id == links.role_id).where(links.user_id == user_id, links.role_id.in_(assigned_roles(user_id, "hr")), (roles.payroll_access if payroll else roles.people_access).is_(True)).exists()
    )
    condition = access
    if payroll:
        valid = valid.where(bound | (UserRow.system_role == "admin"))
    return bool(await session.scalar(valid.where(condition).exists().select()))


async def payroll_allowed(session, user_id: str) -> bool:
    return await business_access(session, user_id, payroll=True)


def _amount(cents: int) -> str:
    return format(Decimal(cents) / 100, ".2f")


def dataset_name():
    """历史数据库默认为模拟库。部署时按整库声明，模型和客户端均无权修改。"""
    mode = os.getenv("SC_PAYROLL_DATASET", "simulated")
    if mode not in {"simulated", "official"}:
        raise ValueError("薪酬数据集配置无效")
    return "模拟薪酬" if mode == "simulated" else "正式薪酬"


def _missing_months(start, end, present):
    """月份按日历递增，跨年时从十二月转至下一年一月。"""
    month = start
    while month <= end:
        if month not in present:
            yield month
        month = (month // 100 + 1) * 100 + 1 if month % 100 == 12 else month + 1


async def payroll_summary(connection, departments, request) -> dict:
    """一次扫描按月、公司、部门、职级或二级公司分组。总额和分组均按整分加总。"""
    salary = payroll_records.c
    staff = personnel_records.c
    dept = departments.c
    dimensions = {
        "period": [salary.pay_month, salary.pay_kind],
        "company": [dept.company_code, dept.company_name],
        "department": [dept.company_code, dept.company_name, dept.id.label("department_id"), dept.code, dept.name],
        "level": [staff.jobname],
        "secondary": [staff.un2name],
    }
    axes = dimensions[request.pay_group]
    start, end = request.pay_start, request.pay_end
    scoped = payroll_records.join(personnel_records, salary.record_id == staff.record_id).join(departments, and_(dept.id == staff.department_unit_id, dept.company_id == staff.company_unit_id))
    # 确定默认期间时同样执行公司、部门范围过滤，不能从全库最大月份推断其他公司发薪时间。
    source = dataset_name()
    periods = select(salary.pay_month, salary.pay_kind).select_from(scoped).distinct()
    if start is not None:
        periods = periods.where(salary.pay_month.between(start, end))
    if request.pay_kind != "all":
        periods = periods.where(salary.pay_kind == request.pay_kind)
    periods = (await connection.execute(periods)).all()
    if not periods:
        return {"error": "所选期间及授权范围内无对应薪酬记录，请核对月份和发放类别。", "pay_start": start, "pay_end": end, "dataset": source}
    if start is None:
        end = max(month for month, _ in periods)
        start = end // 100 * 100 + 1
    monthly = {month for month, kind in periods if kind == "regular"}
    missing = list(_missing_months(start, end, monthly)) if request.pay_kind != "bonus" else []
    condition = salary.pay_month.between(start, end)
    if request.pay_kind != "all":
        condition &= salary.pay_kind == request.pay_kind
    totals = {key: 0 for key in (*MONEY, "records", "regular_records", "bonus_records")}
    rows = []
    group_count = 0
    metrics = [func.count(distinct(staff.psncode)).label("employees"), func.count().label("records"), func.count(salary.bonus).filter(salary.pay_kind == "bonus").label("bonus_records"), *(func.sum(salary[key]).label(key) for key in MONEY)]
    groups = select(*axes, *metrics).select_from(scoped).where(condition).group_by(*axes).order_by(*axes)

    def present(values):
        amounts = {key: _amount(values[key]) for key in MONEY}
        amounts["personal_funds"] = _amount(sum(values[key] for key in DEDUCTIONS))
        return {**values, **amounts}

    for result in (await connection.execute(groups)).mappings():
        values = dict(result)
        values["regular_records"] = values["records"] - values["bonus_records"]
        for key in totals:
            totals[key] += values[key]
        if request.offset <= group_count < request.offset + request.limit:
            rows.append(present(values))
        group_count += 1
    # 通过人员表上的存在性判断去重，避免把 12 月份的两张工资单当作两个人。
    paid = select(salary.record_id).where(salary.record_id == staff.record_id, condition).correlate(personnel_records).exists()
    counts = select(func.count(distinct(staff.psncode))).select_from(personnel_records.join(departments, and_(dept.id == staff.department_unit_id, dept.company_id == staff.company_unit_id))).where(paid)
    totals["employees"] = int(await connection.scalar(counts) or 0)
    return {
        "dataset": source,
        "simulated": source == "模拟薪酬",
        "missing_months": missing,
        "period_defaulted": request.pay_start is None,
        "currency": "人民币元",
        "pay_start": start,
        "pay_end": end,
        "pay_kind": request.pay_kind,
        "pay_group": request.pay_group,
        "totals": present(totals),
        "total": group_count,
        "offset": request.offset,
        "rows": rows,
    }
