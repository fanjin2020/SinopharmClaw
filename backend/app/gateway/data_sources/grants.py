"""使用部门授权表维护账号的人力取数范围。"""

from datetime import date
from itertools import batched
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, insert, select

from app.gateway.data_sources.database import ORGANIZATION_UNITS, require_session_factory
from app.gateway.organization.controls import advance, audit, revision
from sinopharm.persistence.organization.access import active_department, organization_user_grants
from sinopharm.persistence.organization.details import department_details
from sinopharm.persistence.organization.sql import lock_organization_writes
from sinopharm.persistence.user.model import UserRow


class CompanyGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_unit_id: UUID
    include_descendants: bool = False
    valid_until: date | None = None


class AccountGrants(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grants: list[CompanyGrant]
    revision: int | None = None


class GrantCompany(BaseModel):
    parent_id: str | None = None
    id: str
    code: str
    name: str
    active: bool


async def list_grant_companies() -> list[GrantCompany]:
    org = ORGANIZATION_UNITS
    async with require_session_factory()() as session:
        result = await session.execute(
            select(org.c.id, org.c.code, org.c.name, org.c.active, org.c.parent_id).join(department_details, department_details.c.unit_id == org.c.id).where(org.c.kind == "department").order_by(org.c.code, org.c.name)
        )
        nodes = [GrantCompany(**row) for row in result.mappings()]
        visible = {node.id for node in nodes}
        for node in nodes:
            if node.parent_id not in visible:
                node.parent_id = None
        return nodes


async def load_account_grants(user_id: str) -> AccountGrants:
    grants = organization_user_grants
    async with require_session_factory()() as session:
        if await session.get(UserRow, user_id) is None:
            raise LookupError("账号不存在")
        rows = await session.execute(select(grants.c.department_unit_id, grants.c.include_descendants, grants.c.valid_until).where(grants.c.user_id == user_id).order_by(grants.c.department_unit_id))
        return AccountGrants(revision=await revision(session, "user/" + user_id), grants=[CompanyGrant(company_unit_id=key, include_descendants=include, valid_until=until) for key, include, until in rows])


async def save_account_grants(user_id: str, selection: AccountGrants) -> AccountGrants:
    grants = organization_user_grants
    by_company = {str(grant.company_unit_id): grant for grant in selection.grants}
    if len(by_company) != len(selection.grants):
        raise ValueError("同一部门的权限只需设置一次")
    async with require_session_factory()() as session, session.begin():
        # SQLite 不支持行级写锁，校验前就要取得写事务，防止授权与组织删除交错执行。
        if session.get_bind().dialect.name == "sqlite":
            await lock_organization_writes(session)
        owner = await session.scalar(select(UserRow.id).where(UserRow.id == user_id).with_for_update())
        if owner is None:
            raise LookupError("账号不存在")
        # 大集团可一次授权上千个部门。分批核对，全部通过后再替换原名单。
        for batch in batched(sorted(by_company), 500):
            known = select(ORGANIZATION_UNITS.c.id).where(ORGANIZATION_UNITS.c.id.in_(batch), active_department(ORGANIZATION_UNITS)).order_by(ORGANIZATION_UNITS.c.id).with_for_update(read=True)
            if set(await session.scalars(known)) != set(batch):
                raise ValueError("部门不存在或已停用，请刷新后重新授权")
        before = {c: [sub, until.isoformat() if until else None] for c, sub, until in await session.execute(select(grants.c.department_unit_id, grants.c.include_descendants, grants.c.valid_until).where(grants.c.user_id == user_id))}
        after = {k: [g.include_descendants, g.valid_until.isoformat() if g.valid_until else None] for k, g in by_company.items()}
        version = await revision(session, "user/" + user_id)
        if before != after or (selection.revision is not None and selection.revision != version):
            version = await advance(session, "user/" + user_id, selection.revision)
            await audit(session, "部门范围变更", user_id, 原部门=before, 现部门=after)
        await session.execute(delete(grants).where(grants.c.user_id == user_id))
        if by_company:
            await session.execute(
                insert(grants),
                [{"user_id": user_id, "department_unit_id": company_id, "include_descendants": grant.include_descendants, "valid_until": grant.valid_until} for company_id, grant in by_company.items()],
            )
    return selection.model_copy(update={"revision": version})
