"""在管理后台仅统计待复核对象，不读取员工档案内容或工资。"""

import sqlalchemy as sa
from fastapi import HTTPException

from sinopharm.persistence.organization.access import grant_active
from sinopharm.persistence.organization.access import organization_user_grants as grants
from sinopharm.persistence.organization.business import employee_accounts as bindings
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.organization.personnel import personnel_records as people


async def preview(db, uid, parent, active):
    """按调整前后的有效祖先链估算授权变化。并行授权可能抵消部分变化。"""
    rows = {row.id: row for row in await db.execute(sa.select(Unit.id, Unit.code, Unit.parent_id, Unit.active, Unit.set_id, Unit.company_id).where(Unit.kind == "department"))}
    if uid not in rows:
        raise HTTPException(404, "部门不存在")
    candidates = [u.id for u in rows.values() if u.code == parent and u.set_id == rows[uid].set_id] if parent else []
    local = [i for i in candidates if rows[i].company_id == rows[uid].company_id]
    candidates = local or candidates
    if parent and len(candidates) != 1:
        raise HTTPException(422, "上级部门编码不存在或不唯一")

    def ancestors(start):
        chain = set()
        while start in rows and rows[start].active:
            if start == uid or start in chain:
                raise HTTPException(422, "上级部门不能形成循环")
            chain.add(start)
            start = rows[start].parent_id
        return chain

    old = ancestors(rows[uid].parent_id) if rows[uid].active else set()
    new = ancestors(candidates[0]) if candidates and active else set()
    sub = {uid}
    while added := {v.id for v in rows.values() if v.parent_id in sub and v.active} - sub:
        sub.update(added)
    grant = grants.c

    async def affected(chain):
        if not chain:
            return 0
        return await db.scalar(sa.select(sa.func.count(sa.distinct(grant.user_id))).where(grant_active(), grant.department_unit_id.in_(chain), grant.include_descendants.is_(True)))

    bound = sa.select(sa.func.count()).select_from(bindings.join(people, people.c.record_id == bindings.c.record_id)).where(people.c.department_unit_id.in_(sub))
    direct = sa.select(sa.func.count(sa.distinct(grant.user_id))).where(grant_active(), grant.department_unit_id.in_(sub))
    return dict(companies=len(sub), accounts=await db.scalar(bound), direct=await db.scalar(direct), added=await affected(new - old), removed=await affected(old - new))
