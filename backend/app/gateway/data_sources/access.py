"""系统人力角色和工资数据性质由服务端核验。"""

import os

from sqlalchemy import select

from sinopharm.persistence.organization.business import business_roles, employee_accounts, user_business_roles
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.role_scope import assigned_roles
from sinopharm.persistence.user.model import UserRow


async def business_access(session, user_id: str, *, payroll: bool = False) -> bool:
    """人事查询按账号角色核验。薪酬还要求有效任职绑定，已获薪资角色的系统管理员可直接核验。"""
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


def dataset_name():
    """历史数据库默认为模拟库。部署时按整库声明，模型和客户端均无权修改。"""
    mode = os.getenv("SC_PAYROLL_DATASET", "simulated")
    if mode not in {"simulated", "official"}:
        raise ValueError("薪酬数据集配置无效")
    return "模拟薪酬" if mode == "simulated" else "正式薪酬"
