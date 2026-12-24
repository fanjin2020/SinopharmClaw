"""一个业务角色只属于一个应用。表、网页和接口的读取许可由角色管理统一维护。"""

import sqlalchemy as sa

from sinopharm.persistence.applications import applications, member_apps
from sinopharm.persistence.base import Base
from sinopharm.persistence.organization.business import business_roles, user_business_roles

role_apps = sa.Table(
    "business_role_apps",
    Base.metadata,
    sa.Column("role_id", sa.String(36), sa.ForeignKey("business_roles.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("app_id", sa.String(36), sa.ForeignKey("system_applications.id", ondelete="RESTRICT"), nullable=False, index=True),
)
role_resources = sa.Table(
    "business_role_resources",
    Base.metadata,
    sa.Column("role_id", sa.String(36), sa.ForeignKey("business_role_apps.role_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("source_id", sa.String(36), sa.ForeignKey("application_sources.id", ondelete="CASCADE"), primary_key=True, index=True),
    sa.Column("table_key", sa.String(255), primary_key=True, default=""),
)


@sa.event.listens_for(role_apps, "after_create")
def attach_existing_roles(table, db, **kwargs):
    """原有业务角色是人力角色。新装环境和升级环境都初始化归属，不为任何账号新增访问权。"""
    if not db.scalar(sa.select(applications.c.id).where(applications.c.id == "hr")):
        db.execute(applications.insert().values(id="hr", name="人力资源系统", keywords=["人力", "人事", "薪酬", "员工", "人员", "薪资", "部门"]))
    db.execute(table.insert().from_select(["role_id", "app_id"], sa.select(business_roles.c.id, sa.literal("hr"))))


def assigned_roles(uid, aid):
    """成员、应用启用状态和角色归属必须同时满足。所有工具按当前账号重新校验。"""
    r = role_apps.c
    return sa.select(r.role_id).join(user_business_roles, user_business_roles.c.role_id == r.role_id).where(user_business_roles.c.user_id == uid, r.app_id == aid, r.app_id.in_(member_apps(uid)))
