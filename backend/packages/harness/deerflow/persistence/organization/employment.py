"""按上海业务日期解析员工主职，旧任职不能继续代表新公司的员工。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from deerflow.persistence.organization.business import employee_accounts as bindings
from deerflow.persistence.organization.model import OrganizationUnitRow as Unit
from deerflow.persistence.organization.personnel import personnel_records as records


def current_job(p):
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    later = records.alias("newer_job")
    newer = sa.select(later.c.record_id).where(
        later.c.psncode == p.psncode, later.c.ismainjob == "主职", later.c.begindate <= today, sa.or_(later.c.begindate > p.begindate, sa.and_(later.c.begindate == p.begindate, later.c.record_id > p.record_id))
    )
    return sa.and_(p.ismainjob == "主职", p.effstatus == "有效", p.begindate <= today, sa.or_(p.enddate.is_(None), p.enddate > today), ~newer.exists())


def employment_ok(uid):
    # 仅保留历史待绑定兼容路径。已绑定账号不因离职或主职过期而退回待绑定状态。
    b = bindings.alias("login_binding")
    p = records.alias("login_job")
    u = Unit.__table__.alias("login_company")
    dept = Unit.__table__.alias("login_department")
    bound = sa.select(b.c.user_id).where(b.c.user_id == uid).exists()
    original = records.alias("original_job")
    live = (
        sa.select(b.c.user_id)
        .select_from(
            b.join(original, sa.and_(original.c.record_id == b.c.record_id, original.c.psncode == b.c.psncode))
            .join(p, sa.and_(p.c.psncode == b.c.psncode, p.c.company_unit_id == original.c.company_unit_id, p.c.department_unit_id == original.c.department_unit_id))
            .join(u, u.c.id == p.c.company_unit_id)
            .join(dept, sa.and_(dept.c.id == p.c.department_unit_id, dept.c.company_id == u.c.id, dept.c.kind == "department", dept.c.active.is_(True)))
        )
        .where(b.c.user_id == uid, u.c.active.is_(True), u.c.kind == "company", current_job(p.c))
        .exists()
    )
    return sa.or_(~bound, live)


async def verified_employee(db, uid):
    """单点登录须显式绑定，不能回落到仅供存量本地账号的待绑定路径。"""
    from deerflow.persistence.user.model import UserRow

    return bool(await db.scalar(sa.select(UserRow.id).join(bindings, bindings.c.user_id == UserRow.id).where(UserRow.id == uid, UserRow.disabled.is_(False), employment_ok(uid))))
