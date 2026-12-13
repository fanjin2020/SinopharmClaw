"""按已授权部门汇总薪酬。任何请求均不返回个人工资行。"""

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
    condition = salary.pay_month.between(start, end)
    if request.pay_kind != "all":
        condition &= salary.pay_kind == request.pay_kind
    totals = {key: 0 for key in (*MONEY, "records", "regular_records", "bonus_records")}
    rows = []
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
        rows.append(present(values))
    # 通过人员表上的存在性判断去重，避免把 12 月份的两张工资单当作两个人。
    paid = select(salary.record_id).where(salary.record_id == staff.record_id, condition).correlate(personnel_records).exists()
    counts = select(func.count(distinct(staff.psncode))).select_from(personnel_records.join(departments, and_(dept.id == staff.department_unit_id, dept.company_id == staff.company_unit_id))).where(paid)
    totals["employees"] = int(await connection.scalar(counts) or 0)
    return {
        "dataset": "2026全年模拟薪酬",
        "currency": "人民币元",
        "pay_start": start,
        "pay_end": end,
        "pay_kind": request.pay_kind,
        "pay_group": request.pay_group,
        "totals": present(totals),
        "total": len(rows),
        "offset": request.offset,
        "rows": rows[request.offset : request.offset + request.limit],
    }
