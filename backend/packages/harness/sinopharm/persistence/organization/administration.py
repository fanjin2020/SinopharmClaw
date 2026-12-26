"""管理后台的运行策略与用量台账，不持久化问题、回答或会话凭证。"""

from contextvars import ContextVar
from datetime import datetime

import sqlalchemy as sa

from sinopharm.persistence.base import Base
from sinopharm.persistence.organization.business import employee_accounts
from sinopharm.persistence.organization.employment import current_job, employment_ok
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.organization.personnel import personnel_records
from sinopharm.persistence.user.model import UserRow

# 只从已验证的会话读取，后台任务、接口密钥和旧会话的缺失值保持为空。
login_origin: ContextVar[tuple[str, str | None, datetime | None] | None] = ContextVar("account_login_origin", default=None)
system_policy = sa.Table(
    "system_runtime_policy",
    Base.metadata,
    sa.Column("key", sa.String(40), primary_key=True),
    sa.Column("value", sa.Integer, nullable=False),
)
usage = sa.Table(
    "account_token_usage",
    Base.metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(64)),
    sa.Column("account", sa.String(320)),
    sa.Column("employee_name", sa.String(255)),
    sa.Column("employee_code", sa.String(255)),
    sa.Column("department_id", sa.String(36), index=True),
    sa.Column("company_id", sa.String(36)),
    sa.Column("company_name", sa.String(1000)),
    sa.Column("company_code", sa.String(255)),
    sa.Column("login_ip", sa.String(45)),
    sa.Column("login_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("model_name", sa.String(256)),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("meter_app", sa.String(36)),
    sa.Column("meter_kind", sa.String(40)),
    sa.Column("historical", sa.Boolean, nullable=False, default=False),
    sa.Column("total_input_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("total_output_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("total_tokens", sa.BigInteger, nullable=False, default=0),
    sa.Column("llm_call_count", sa.Integer, nullable=False, default=0),
    sa.Column("token_usage_by_model", sa.JSON, nullable=False, default=dict),
    sa.Index("ix_usage_company_time", "company_id", "created_at"),
    sa.Index("ix_usage_account_time", "user_id", "created_at"),
    sa.Index("ix_usage_time", "created_at", "run_id"),
)
COUNTERS = ("status", "total_input_tokens", "total_output_tokens", "total_tokens", "llm_call_count", "token_usage_by_model")


def account_profile(uid: str):
    """账号仅匹配本人的绑定记录，姓名取自员工表，公司名称取自组织主数据。"""
    u = UserRow.__table__
    b = employee_accounts
    p = personnel_records
    c = OrganizationUnitRow.__table__
    return (
        sa.select(
            u.c.email.label("account"),
            p.c.psnname.label("employee_name"),
            p.c.psncode.label("employee_code"),
            p.c.department_unit_id.label("department_id"),
            c.c.id.label("company_id"),
            c.c.name.label("company_name"),
            c.c.code.label("company_code"),
            p.c.deptname,
            p.c.ismainjob,
            p.c.effstatus,
            p.c.begindate,
            p.c.enddate,
            c.c.active,
            u.c.disabled,
        )
        .select_from(u.outerjoin(b, b.c.user_id == u.c.id).outerjoin(p, sa.and_(p.c.psncode == b.c.psncode, current_job(p.c), employment_ok(uid))).outerjoin(c, sa.and_(c.c.id == p.c.company_unit_id, c.c.kind == "company")))
        .where(u.c.id == uid)
    )


async def insert_snapshot(session, run_id, uid, created, values):
    # 账号改名、调动和会话删除不回写历史账目。重试同一运行时由运行仓库的主键判定去重。
    if values.get("operation_kind", "run") != "run":
        return
    profile = (await session.execute(account_profile(uid))).mappings().first() if uid else None
    fields = {k: v for k, v in (profile or {}).items() if k in usage.c}
    origin = login_origin.get()
    if origin and origin[0] == uid:
        fields.update(login_ip=origin[1], login_at=origin[2])
    await session.execute(usage.insert().values(run_id=run_id, user_id=uid, created_at=created, model_name=values.get("model_name"), status=values["status"], **fields))


async def record_usage(session, run_id, values):
    # 运行仓库存的是累计值。中间刷新与终态落账都覆盖本次运行，重复通知不会重复计费。
    data = {key: values[key] for key in (*COUNTERS, "model_name") if key in values}
    if data:
        await session.execute(usage.update().where(usage.c.run_id == run_id).values(**data))
