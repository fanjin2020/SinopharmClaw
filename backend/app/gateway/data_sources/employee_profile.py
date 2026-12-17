"""在公司和人员权限过滤后的有效主职中，按登录账号绑定的记录读取本人信息。"""

from datetime import date

from sqlalchemy import select

from deerflow.persistence.organization.business import employee_accounts
from deerflow.persistence.organization.payroll import payroll_records
from deerflow.tools.hr_database import PROFILE_FIELDS


def completed_years(start: date | None, today: date) -> int | None:
    """只计已经到达的周年，空日期和未来日期不能换算为零年。"""
    if not start or start > today:
        return None
    return today.year - start.year - ((today.month, today.day) < (start.month, start.day))


async def project_employee_fields(connection, records, uid, keys: list[str], today: date) -> dict:
    """只选择本轮需要的列，派生字段先计算再返回，源日期不进入结果。"""
    if not keys or len(set(keys)) != len(keys) or not set(keys) <= PROFILE_FIELDS:
        return {"error": "字段选择无效"}
    derived = {"age": "birthdate", "service_years": "joinworkdate"}
    columns = dict.fromkeys(derived.get(key, key) for key in keys)
    binding = employee_accounts.c
    scoped = records.join(employee_accounts, binding.psncode == records.c.psncode)
    stmt = select(*(records.c[key] for key in columns)).select_from(scoped).where(binding.user_id == uid)
    rows = (await connection.execute(stmt.limit(2))).mappings().all()
    if len(rows) != 1:
        return {"error": "无法唯一确认本人有效主职或没有查询权限"}
    row = rows[0]
    values = {key: completed_years(row[derived[key]], today) if key in derived else row[key] for key in keys}
    return {"fields": values, "as_of": today.isoformat()}


async def read_employee_month(connection, records, uid, month: int) -> dict:
    """现有的单月内部取数接口。只返回本任职原始金额分值，不格式化工资答复。"""
    binding = employee_accounts.c
    scoped = records.join(employee_accounts, binding.psncode == records.c.psncode)
    matches = (await connection.execute(select(records.c.record_id).select_from(scoped).where(binding.user_id == uid).limit(2))).scalars().all()
    if len(matches) != 1:
        return {"error": "无法唯一确认本人有效主职或没有查询权限"}
    salary = payroll_records.c
    stmt = select(salary.pay_kind, salary.gross, salary.net).where(salary.record_id == matches[0], salary.pay_month == month).order_by(salary.pay_kind.desc())
    items = [dict(row) for row in (await connection.execute(stmt)).mappings()]
    return {"month": month, "unit": "分", "items": items}
